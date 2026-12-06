"""Short-lived browser control sessions for bound Android devices.

The ERP authorizes one device and signs a short-lived token. The host-side
ADB bridge verifies that token; ADB and scrcpy traffic never pass through the
ERP server. See ``tools/device_bridge/README.md``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyDeviceBinding,
    DailyHold,
    DailyResourceLease,
)
from tts_erp_v2.publishing.daily.domain import DailyError

_SERIAL = re.compile(r"[A-Za-z0-9]{4,64}")
_TOKEN_TTL = timedelta(seconds=120)
_AUDIENCE = "tts-erp-device-bridge"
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
    row = session.get(DailyDeviceBinding, serial)
    if row is None:
        raise DailyError("DEVICE_NOT_BOUND", 404)
    if not row.enabled:
        raise DailyError("DEVICE_DISABLED", 409)
    return row


def _from_incident(session: Session, incident_id: str) -> str:
    try:
        identifier = UUID(str(incident_id))
    except (TypeError, ValueError):
        raise DailyError("INCIDENT_NOT_FOUND", 404) from None
    hold = session.get(DailyHold, identifier)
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
            if lease.state != "idle":
                raise DailyError("DEVICE_BUSY", 409)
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


def _guard(session: Session, serial: str, source: str) -> str | None:
    """Return the active captcha hold id when it is the reason we allow control."""
    hold = session.scalar(select(DailyHold).where(
        DailyHold.kind == "captcha",
        DailyHold.scope_type == "device",
        DailyHold.scope_key == f"device:{serial}",
        DailyHold.status != "resolved",
    ))
    lease = session.get(DailyResourceLease, f"device:{serial}")
    if lease is not None and lease.state != "idle" and hold is None:
        raise DailyError("DEVICE_BUSY", 409)
    if source == "resource" and (lease is None or lease.state != "idle"):
        raise DailyError("DEVICE_BUSY", 409)
    return str(hold.id) if hold is not None else None


def _sign(secret: str, payload: dict) -> str:
    body = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    signature = base64.urlsafe_b64encode(
        hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    ).rstrip(b"=").decode("ascii")
    return f"{body}.{signature}"


def issue_session(session: Session, actor: str, params: dict) -> dict:
    base, secret = _config()
    serial, source = _target(session, params)
    _binding(session, serial)
    hold_id = _guard(session, serial, source)
    now = datetime.now(UTC)
    expires_at = now + _TOKEN_TTL
    token = _sign(secret, {
        "v": 1,
        "aud": _AUDIENCE,
        "sub": actor,
        "serial": serial,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    })
    return {
        "bridgeUrl": base,
        "token": token,
        "expiresAt": expires_at.isoformat(),
        "deviceSerial": serial,
        "mode": "hold" if hold_id or source == "incident" else "idle",
    }
