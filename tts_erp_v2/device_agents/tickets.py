"""One-use viewer grants bound to a specific control lease and node connection."""

from __future__ import annotations

import hashlib
import os
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import select

from tts_erp_v2.commerce.shop_access import require_authorized_shop
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import (
    DeviceAgentCredential,
    DeviceAgentEvent,
    DeviceAgentTicket,
    DeviceRoute,
)
from tts_erp_v2.db.models.publishing_daily import (
    DailyDeviceBinding,
    DailyDeviceControlLease,
)
from tts_erp_v2.device_agents.readiness import binding_status
from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.daily.repository import database_now
from tts_erp_v2.publishing.device_lock import _lock_device_slot


def gateway_url():
    value = os.getenv("TTS_ERP_DEVICE_AGENT_GATEWAY_URL", "")
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme == "wss"
            and parsed.hostname
            and parsed.username is None
            and not parsed.query
            and not parsed.fragment
            and parsed.path.endswith("/v2/device-agents/viewer")
            and parsed.port != 0
            and not any(c.isspace() or c in "?#\\" for c in value)
        )
    except ValueError:
        valid = False
    if not valid:
        raise DailyError("AGENT_GATEWAY_NOT_CONFIGURED", 503)
    return value


def resolve(db, serial, now, *, ongoing=False):
    binding = db.get(DailyDeviceBinding, serial, populate_existing=True)
    if not binding or binding.deleted_at or not binding.enabled:
        raise DailyError("DEVICE_NOT_BOUND", 409)
    require_authorized_shop(db, shop_pk=binding.shop_pk)
    route = db.get(DeviceRoute, serial, populate_existing=True)
    if not route or route.state == "legacy":
        raise DailyError("ROUTE_PENDING", 409)
    state = binding_status(db, [binding], now, True, ongoing=ongoing)[serial]
    if not state["canControl"] and not state["canForce"]:
        raise DailyError(state["controlReason"], 409)
    node = db.get(DeviceAgent, route.agent_id, populate_existing=True)
    if (
        not node
        or not node.channel_id
        or not db.scalar(
            select(DeviceAgentCredential.id).where(
                DeviceAgentCredential.agent_id == node.id,
                DeviceAgentCredential.revoked_at.is_(None),
                DeviceAgentCredential.expires_at > now,
            )
        )
    ):
        raise DailyError("CHANNEL_OFFLINE", 409)
    return node.id, node.epoch, route.generation, node.channel_id


def validate(db, lease, now, *, ongoing=False):
    if lease.expires_at <= now:
        raise DailyError("DEVICE_CONTROL_EXPIRED", 409)
    if lease.agent_id is not None:
        if resolve(db, lease.device_serial, now, ongoing=ongoing) != (
            lease.agent_id,
            lease.agent_epoch,
            lease.route_generation,
            lease.channel_id,
        ):
            raise DailyError("DEVICE_CONTROL_PREEMPTED", 409)
    else:
        route = db.get(DeviceRoute, lease.device_serial, populate_existing=True)
        if route and route.state != "legacy":
            raise DailyError("DEVICE_CONTROL_PREEMPTED", 409)


def digest(token):
    return hashlib.sha256(("device-viewer:v1:" + token).encode()).hexdigest()


def issue(db, lease, now, mode, busy):
    url = gateway_url()
    token = secrets.token_urlsafe(32)
    expiry = min(lease.expires_at, now + timedelta(seconds=30))
    db.add(
        DeviceAgentTicket(
            ticket_hash=digest(token),
            sid=lease.session_id,
            generation=lease.generation,
            agent_id=lease.agent_id,
            route_generation=lease.route_generation,
            channel_id=lease.channel_id,
            actor=lease.holder_actor,
            expires_at=expiry,
        )
    )
    return {
        "transport": "agent-stream-v1",
        "gatewayUrl": url,
        "ticket": token,
        "ticketExpiresAt": expiry.isoformat(),
        "expiresAt": lease.expires_at.isoformat(),
        "deviceSerial": lease.device_serial,
        "sessionId": str(lease.session_id),
        "generation": lease.generation,
        "mode": mode,
        "automationBusy": busy,
    }


def consume(db, token):
    denied = DailyError("TICKET_INVALID", 403)
    if not isinstance(token, str) or len(token) != 43:
        raise denied
    key = digest(token)
    serial = db.scalar(
        select(DailyDeviceControlLease.device_serial)
        .join(
            DeviceAgentTicket,
            DeviceAgentTicket.sid == DailyDeviceControlLease.session_id,
        )
        .where(DeviceAgentTicket.ticket_hash == key)
    )
    if not serial:
        raise denied
    _lock_device_slot(db, serial)
    ticket = db.get(
        DeviceAgentTicket, key, with_for_update=True, populate_existing=True
    )
    lease = db.get(DailyDeviceControlLease, serial, populate_existing=True)
    now = database_now(db)
    if (
        not ticket
        or ticket.consumed_at
        or ticket.expires_at <= now
        or not lease
        or (
            ticket.sid,
            ticket.generation,
            ticket.actor,
            ticket.agent_id,
            ticket.route_generation,
            ticket.channel_id,
        )
        != (
            lease.session_id,
            lease.generation,
            lease.holder_actor,
            lease.agent_id,
            lease.route_generation,
            lease.channel_id,
        )
    ):
        raise denied
    validate(db, lease, now)
    ticket.consumed_at = now
    db.flush()
    return lease


def close_event(db, lease, reason, actor):
    db.add(
        DeviceAgentEvent(
            event_type="close",
            actor=actor,
            target=str(lease.agent_id),
            reason_code=reason,
            sid=lease.session_id,
        )
    )
