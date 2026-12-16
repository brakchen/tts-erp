"""Short-lived browser control sessions for bound Android devices.

The ERP authorizes one device, records a TTL-bound human control lease, and
signs a short-lived token. The host-side ADB bridge verifies that token and
closes superseded sessions on force takeover. ADB and scrcpy traffic never
pass through the ERP server. See ``tools/device_bridge/README.md``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyDeviceBinding,
    DailyDeviceControlLease,
    DailyHold,
    DailyResourceLease,
)
from tts_erp_v2.device_agents import tickets
from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.daily.repository import (
    database_now,
    maintenance,
    manual_task_busy,
    queue_event,
)
from tts_erp_v2.publishing.device_lock import _lock_device_slot

logger = logging.getLogger(__name__)

_SERIAL = re.compile(r"[A-Za-z0-9]{4,64}")
_TOKEN_TTL = timedelta(seconds=120)
_CONTROL_TTL = timedelta(seconds=90)
_KICK_TTL = timedelta(seconds=30)
_AUDIENCE = "tts-erp-device-bridge"
_ADMIN_AUDIENCE = "tts-erp-device-bridge-admin"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _config() -> tuple[str, str]:
    base = os.environ.get("TTS_ERP_DEVICE_BRIDGE_URL", "").strip().rstrip("/")
    secret = os.environ.get("TTS_ERP_DEVICE_BRIDGE_SECRET", "")
    if not base or len(secret) < 32:
        raise DailyError("DEVICE_BRIDGE_NOT_CONFIGURED", 503)
    parsed = urlparse(base)
    if not parsed.hostname or (
        parsed.scheme != "https"
        and not (parsed.scheme == "http" and parsed.hostname in _LOCAL_HOSTS)
    ):
        raise DailyError("DEVICE_BRIDGE_NOT_CONFIGURED", 503)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise DailyError("DEVICE_BRIDGE_NOT_CONFIGURED", 503)
    return base, secret


def _binding(session: Session, serial: str) -> DailyDeviceBinding:
    if not _SERIAL.fullmatch(serial):
        raise DailyError("DEVICE_SERIAL_INVALID", 422)
    row = session.get(DailyDeviceBinding, serial, populate_existing=True)
    if row is None or row.deleted_at is not None:
        raise DailyError("DEVICE_NOT_BOUND", 404)
    if not row.enabled:
        raise DailyError("DEVICE_DISABLED", 409)
    return row


def _from_incident(session: Session, incident_id: str) -> str:
    try:
        identifier = UUID(str(incident_id))
    except (TypeError, ValueError):
        raise DailyError("INCIDENT_NOT_FOUND", 404) from None
    hold = session.get(DailyHold, identifier, populate_existing=True)
    if hold is None:
        raise DailyError("INCIDENT_NOT_FOUND", 404)
    if hold.kind != "captcha" or hold.status == "resolved" or hold.scope_type != "device":
        raise DailyError("DEVICE_CONTROL_NOT_AVAILABLE", 409)
    return hold.scope_key.removeprefix("device:")


def _from_resource(session: Session, resource_id: str) -> str:
    if not isinstance(resource_id, str) or not resource_id:
        raise DailyError("DEVICE_CONTROL_TARGET_REQUIRED", 422)
    for lease in session.scalars(
        select(DailyResourceLease).where(DailyResourceLease.resource_key.like("device:%"))
    ):
        if hashlib.sha256(lease.resource_key.encode()).hexdigest()[:24] == resource_id:
            return lease.resource_key.removeprefix("device:")
    raise DailyError("DEVICE_NOT_FOUND", 404)


def _target(session: Session, params: dict) -> tuple[str, str]:
    serial = params.get("deviceSerial")
    incident = params.get("incidentId")
    resource = params.get("resourceId")
    provided = [value for value in (serial, incident, resource) if value]
    if len(provided) != 1:
        raise DailyError("DEVICE_CONTROL_TARGET_REQUIRED", 422)
    if serial:
        if not isinstance(serial, str):
            raise DailyError("DEVICE_SERIAL_INVALID", 422)
        return serial, "device"
    if incident:
        return _from_incident(session, incident if isinstance(incident, str) else ""), "incident"
    return _from_resource(session, resource if isinstance(resource, str) else ""), "resource"


def _active_hold(session: Session, serial: str) -> DailyHold | None:
    return session.scalar(select(DailyHold).where(
        DailyHold.kind == "captcha",
        DailyHold.scope_type == "device",
        DailyHold.scope_key.in_([serial, f"device:{serial}"]),
        DailyHold.status != "resolved",
    ))


def _automation_busy(session: Session, serial: str, hold: DailyHold | None) -> bool:
    """Automated/manual publishing still owns the phone; a captcha hold is the human path."""
    if manual_task_busy(session, serial):
        return True
    lease = session.get(DailyResourceLease, f"device:{serial}")
    return bool(lease is not None and lease.state != "idle" and hold is None)


def _sign(secret: str, payload: dict) -> str:
    body = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    signature = base64.urlsafe_b64encode(
        hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    ).rstrip(b"=").decode("ascii")
    return f"{body}.{signature}"


def _issue_token(secret: str, *, actor: str, serial: str, sid: UUID,
                 generation: int, now) -> str:
    return _sign(secret, {
        "v": 1,
        "aud": _AUDIENCE,
        "sub": actor,
        "serial": serial,
        "sid": str(sid),
        "generation": generation,
        "iat": int(now.timestamp()),
        "exp": int((now + _TOKEN_TTL).timestamp()),
    })


def issue_session(session: Session, actor: str, params: dict) -> dict:
    serial, source = _target(session, params)
    if not _SERIAL.fullmatch(serial):
        raise DailyError("DEVICE_SERIAL_INVALID", 422)
    force = params.get("force", False)
    if type(force) is not bool:
        raise DailyError("INVALID_FORCE", 422)

    # Same per-device advisory slot as automated claim/cleanup. It serializes
    # this short transaction; the persisted control row then blocks later claims.
    _lock_device_slot(session, serial)
    from tts_erp_v2.db.models.device_routes import DeviceRoute

    if maintenance(session, serial):
        raise DailyError("AGENT_UPDATING", 409)
    if _target(session, params) != (serial, source):
        raise DailyError("DEVICE_CONTROL_PREEMPTED", 409)
    route = session.get(DeviceRoute, serial, populate_existing=True)
    agent = route is not None and route.state != "legacy"
    if not agent:
        base, secret = _config()
    _binding(session, serial)
    now = database_now(session)
    connection = tickets.resolve(session, serial, now) if agent else (None, None, None, None)
    if agent:
        # Fail before acquiring or preempting a lease when the gateway is disabled.
        tickets.gateway_url()
    hold = _active_hold(session, serial)
    from tts_erp_v2.db.models.publishing_daily import DailyAction
    lease = session.get(DailyResourceLease, f"device:{serial}")
    if lease and lease.state != "idle" and lease.action_id:
        active = session.get(DailyAction, lease.action_id)
        if active and active.input.get("executionMode") == "inventory_v2":
            raise DailyError("DEVICE_BUSY")
    automation_busy = _automation_busy(session, serial, hold)
    existing = session.get(DailyDeviceControlLease, serial, populate_existing=True)
    active_existing = existing is not None and existing.expires_at > now
    previous_sid = existing.session_id if existing is not None else None

    if active_existing and not force:
        raise DailyError("DEVICE_CONTROL_OCCUPIED", 409)
    # A captcha hold is already the human path; an in-flight automated action
    # may coexist with it, so it does not require force.
    if automation_busy and not force and hold is None:
        raise DailyError("DEVICE_BUSY", 409)

    if existing and existing.agent_id and active_existing:
        tickets.close_event(session, existing, "PREEMPTED", actor)
    sid = uuid4()
    generation = existing.generation + 1 if existing is not None else 1
    expires_at = now + _CONTROL_TTL
    if existing is None:
        existing = DailyDeviceControlLease(
            device_serial=serial, session_id=sid, holder_actor=actor,
            generation=generation, acquired_at=now, heartbeat_at=now,
            expires_at=expires_at,
        )
        session.add(existing)
    else:
        existing.session_id = sid
        existing.holder_actor = actor
        existing.generation = generation
        existing.acquired_at = now
        existing.heartbeat_at = now
        existing.expires_at = expires_at
        if force and active_existing and previous_sid is not None:
            existing.forced_from_session_id = previous_sid
            existing.forced_at = now
        else:
            existing.forced_from_session_id = None
            existing.forced_at = None
    existing.agent_id, existing.agent_epoch, existing.route_generation, existing.channel_id = connection
    session.flush()

    queue_event(
        session, actor=actor,
        kind="device.control_forced" if force and active_existing else "device.control_acquired",
        payload={
            "deviceSerial": serial,
            "sessionId": str(sid),
            "generation": generation,
            "forcedFrom": str(previous_sid) if force and active_existing and previous_sid else None,
            "automationBusy": bool(automation_busy and hold is None),
            "mode": "hold" if hold is not None or source == "incident" else "idle",
        },
    )

    if agent:
        return tickets.issue(session, existing, now, "hold" if hold or source == "incident" else "idle",
                             bool(automation_busy and hold is None))
    token = _issue_token(secret, actor=actor, serial=serial, sid=sid,
                         generation=generation, now=now)
    return {
        "bridgeUrl": base,
        "token": token,
        "expiresAt": expires_at.isoformat(),
        "deviceSerial": serial,
        "sessionId": str(sid),
        "generation": generation,
        "mode": "hold" if hold is not None or source == "incident" else "idle",
        "automationBusy": bool(automation_busy and hold is None),
        # Internal: the HTTP route pops this and asks the bridge to close old
        # sockets after the transaction commits.
        "_kick": {"serial": serial, "exceptSid": str(sid)} if previous_sid is not None else None,
    }


def heartbeat(session: Session, actor: str, params: dict) -> dict:
    serial = params.get("deviceSerial")
    session_id = params.get("sessionId")
    generation = params.get("generation")
    if not isinstance(serial, str) or not _SERIAL.fullmatch(serial):
        raise DailyError("DEVICE_SERIAL_INVALID", 422)
    if not isinstance(session_id, str) or type(generation) is not int:
        raise DailyError("DEVICE_CONTROL_PREEMPTED", 409)
    _lock_device_slot(session, serial)
    lease = session.get(DailyDeviceControlLease, serial, populate_existing=True)
    if (
        lease is None
        or str(lease.session_id) != session_id
        or lease.generation != generation
        or lease.holder_actor != actor
    ):
        raise DailyError("DEVICE_CONTROL_PREEMPTED", 409)
    now = database_now(session)
    tickets.validate(session, lease, now, ongoing=True)
    lease.heartbeat_at = now
    lease.expires_at = now + _CONTROL_TTL
    return {
        "sessionId": str(lease.session_id),
        "generation": lease.generation,
        "deviceSerial": serial,
        "expiresAt": lease.expires_at.isoformat(),
    }


def release(session: Session, actor: str, params: dict) -> dict:
    serial = params.get("deviceSerial")
    session_id = params.get("sessionId")
    if not isinstance(serial, str) or not _SERIAL.fullmatch(serial):
        raise DailyError("DEVICE_SERIAL_INVALID", 422)
    if not isinstance(session_id, str):
        return {"released": False}
    _lock_device_slot(session, serial)
    lease = session.get(DailyDeviceControlLease, serial, populate_existing=True)
    if lease is None or str(lease.session_id) != session_id or lease.holder_actor != actor:
        return {"released": False}
    if lease.agent_id:
        generation = params.get("generation")
        if type(generation) is not int or generation != lease.generation or lease.expires_at <= database_now(session):
            return {"released": False}
        tickets.close_event(session, lease, "RELEASED", actor)
    session.delete(lease)
    queue_event(
        session, actor=actor, kind="device.control_released",
        payload={"deviceSerial": serial, "sessionId": str(lease.session_id)},
    )
    return {"released": True}


def refresh_token(session: Session, actor: str, params: dict) -> dict:
    """Mint a new token for the same control session after the old one expired.

    Long streaming sessions outlive the 120-second handshake token. A reconnect
    may ask for a fresh token as long as it still presents the current
    session id and generation; the lease itself is renewed by the heartbeat.
    """
    serial = params.get("deviceSerial")
    session_id = params.get("sessionId")
    generation = params.get("generation")
    if not isinstance(serial, str) or not _SERIAL.fullmatch(serial):
        raise DailyError("DEVICE_SERIAL_INVALID", 422)
    if not isinstance(session_id, str) or type(generation) is not int:
        raise DailyError("DEVICE_CONTROL_PREEMPTED", 409)
    try:
        sid = UUID(session_id)
    except ValueError:
        raise DailyError("DEVICE_CONTROL_PREEMPTED", 409) from None

    _lock_device_slot(session, serial)
    lease = session.get(DailyDeviceControlLease, serial, populate_existing=True)
    if (
        lease is None
        or lease.session_id != sid
        or lease.generation != generation
        or lease.holder_actor != actor
    ):
        raise DailyError("DEVICE_CONTROL_PREEMPTED", 409)

    now = database_now(session)
    tickets.validate(session, lease, now)
    if lease.agent_id:
        hold = _active_hold(session, serial)
        return tickets.issue(session, lease, now, "hold" if hold else "idle",
                             bool(_automation_busy(session, serial, hold)))
    base, secret = _config()
    token = _issue_token(secret, actor=actor, serial=serial, sid=sid,
                         generation=generation, now=now)
    hold = _active_hold(session, serial)
    return {
        "bridgeUrl": base,
        "token": token,
        "expiresAt": (now + _TOKEN_TTL).isoformat(),
        "deviceSerial": serial,
        "sessionId": str(sid),
        "generation": generation,
        "mode": "hold" if hold is not None else "idle",
        "automationBusy": bool(_automation_busy(session, serial, hold)),
    }


def kick_previous_sessions(serial: str, except_sid: str) -> bool:
    """Best-effort bridge call; heartbeat still invalidates the old session."""
    try:
        base, secret = _config()
        now = datetime.now(UTC)
        token = _sign(secret, {
            "v": 1,
            "aud": _ADMIN_AUDIENCE,
            "scope": "close-session",
            "serial": serial,
            "exceptSid": except_sid,
            "exp": int((now + _KICK_TTL).timestamp()),
        })
        request = Request(
            f"{base}/sessions/close",
            data=json.dumps({"serial": serial, "exceptSid": except_sid}).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(request, timeout=3) as response:
            response.read()
        return True
    except Exception as error:  # noqa: BLE001 - kick is best-effort; heartbeat is the fallback
        logger.warning("device control bridge kick failed: %s", type(error).__name__)
        return False
