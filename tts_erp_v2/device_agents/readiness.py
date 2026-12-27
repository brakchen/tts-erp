"""Physical remote-control readiness, independent of the publishing workflow."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem as Source
from tts_erp_v2.db.models.device_agents import DeviceAgent as Agent
from tts_erp_v2.db.models.device_agents import DeviceAgentObservation as Phone
from tts_erp_v2.db.models.device_routes import DeviceAgentPolicy as Policy
from tts_erp_v2.db.models.device_routes import DeviceAgentRevision as Revision
from tts_erp_v2.db.models.device_routes import DeviceRoute as Route
from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding as Binding
from tts_erp_v2.db.models.publishing_daily import DailyDeviceControlLease as Control
from tts_erp_v2.db.models.publishing_daily import DailyHold as Hold
from tts_erp_v2.db.models.publishing_daily import DailyResourceLease as Resource
from tts_erp_v2.device_agents.policy import interval_only
from tts_erp_v2.device_agents.routes import fresh, gateway, online, reporters
from tts_erp_v2.publishing.daily.device_presence import presence_for, presence_wire
from tts_erp_v2.publishing.daily.repository import manual_busy_serials


def occupancy(session: Session, serials: list[str], now: datetime) -> dict[str, str]:
    busy = manual_busy_serials(session, serials)
    keys = [f"device:{s}" for s in serials]
    busy.update(
        k.removeprefix("device:")
        for k in session.scalars(
            select(Resource.resource_key).where(
                Resource.resource_key.in_(keys), Resource.state != "idle"
            )
        )
    )
    held = session.scalars(
        select(Hold.scope_key).where(
            Hold.kind == "captcha",
            Hold.status != "resolved",
            Hold.scope_type == "device",
            Hold.scope_key.in_(keys + serials),
        )
    )
    busy.difference_update(k.removeprefix("device:") for k in held)
    reasons = {s: "DEVICE_BUSY" for s in busy}
    reasons.update(
        {
            s: "DEVICE_CONTROL_OCCUPIED"
            for s in session.scalars(
                select(Control.device_serial).where(
                    Control.device_serial.in_(serials), Control.expires_at > now
                )
            )
        }
    )
    return reasons


def binding_status(
    session: Session,
    rows: list[Binding],
    now: datetime,
    allowed: bool,
    *,
    ongoing: bool = False,
) -> dict[str, dict]:
    return control_status(
        session, [b.device_serial for b in rows], now, allowed, ongoing=ongoing
    )


def control_status(
    session: Session,
    serials: list[str],
    now: datetime,
    allowed: bool,
    *,
    ongoing: bool = False,
) -> dict[str, dict]:
    """Use the host's physical route. Only the legacy bridge requires a binding."""
    if not serials:
        return {}
    joined = session.execute(
        select(Route, Agent, Phone, Policy, Revision, Source.published_version)
        .join(Agent, Agent.id == Route.agent_id)
        .outerjoin(
            Phone,
            and_(
                Phone.agent_id == Agent.id, Phone.device_serial == Route.device_serial
            ),
        )
        .outerjoin(Policy, Policy.agent_id == Agent.id)
        .outerjoin(
            Revision,
            and_(
                Revision.agent_id == Agent.id, Revision.version == Policy.target_version
            ),
        )
        .outerjoin(
            Source,
            and_(Source.config_key == Policy.source_key, Source.retired_at.is_(None)),
        )
        .where(Route.device_serial.in_(serials))
    )
    routes = {row[0].device_serial: row for row in joined}
    sources = reporters(session, serials, now)
    old = [s for s in serials if s not in routes or routes[s][0].state == "legacy"]
    legacy = presence_for(session, old)
    bindings = {}
    if old:
        bindings = dict(
            session.execute(
                select(Binding.device_serial, Binding.enabled).where(
                    Binding.device_serial.in_(old), Binding.deleted_at.is_(None)
                )
            ).all()
        )
    busy = occupancy(session, serials, now)
    results = {}
    for serial in serials:
        reason = None if allowed else "NO_PERMISSION"
        data = routes.get(serial)
        if not data or data[0].state == "legacy":
            item = presence_wire(legacy.get(serial), now=now)
            # A fresh host may be waiting for post-heartbeat arbitration. Don't
            # present stale legacy presence as its live state or grant a lease.
            if not data and (
                serial not in bindings or (sources[serial] and not item["online"])
            ):
                conflict = len(sources[serial]) > 1
                item = {
                    "transport": "agent-stream-v1",
                    "routeState": "conflict" if conflict else "pending",
                    "online": False,
                    "adbState": None,
                    "lastSeenAt": None,
                }
                reason = reason or ("ROUTE_CONFLICT" if conflict else "ROUTE_PENDING")
            else:
                item.update(transport="legacy", routeState="legacy")
                if serial not in bindings:
                    reason = reason or "DEVICE_NOT_BOUND"
                elif not bindings[serial]:
                    reason = reason or "BINDING_DISABLED"
        else:
            route, node, phone, policy, revision, published = data
            host = online(node, now)
            channel = gateway(node, now)
            connected = bool(
                host
                and node.scan_state == "ok"
                and phone
                and phone.present
                and phone.epoch == node.epoch
                and fresh(now, phone.observed_at, 90)
            )
            conflict = len(sources[serial]) > 1 or route.state == "conflict"
            item = {
                "transport": "agent-stream-v1",
                "online": False,
                "adbState": None,
                "lastSeenAt": None,
            }
            if allowed:
                item.update(
                    agentId=str(node.id),
                    agentName=node.display_name,
                    hostOnline=host,
                    gatewayOnline=channel,
                    routeState="conflict" if conflict else route.state,
                    online=connected and phone.adb_state == "device",
                    adbState=phone.adb_state
                    if phone and phone.present and node.scan_state == "ok"
                    else "unknown",
                    lastSeenAt=phone.observed_at.isoformat() if phone else None,
                )
                if conflict:
                    reason = reason or "ROUTE_CONFLICT"
                elif route.state != "active":
                    reason = reason or "ROUTE_PENDING"
                elif not host:
                    reason = reason or "HOST_OFFLINE"
                elif node.scan_state != "ok":
                    reason = reason or "SCAN_FAILED"
                elif connected and phone.adb_state == "unauthorized":
                    reason = reason or "DEVICE_UNAUTHORIZED"
                elif not item["online"]:
                    reason = reason or "DEVICE_OFFLINE"
                elif (
                    not policy
                    or not policy.is_available
                    or not policy.target_version
                    or policy.applied_version != policy.target_version
                    or not revision
                    or revision.source_key != policy.source_key
                    or revision.source_version != published
                    or revision.assignment_version != policy.assignment_version
                ) and not (ongoing and interval_only(session, policy, published)):
                    reason = reason or "POLICY_PENDING"
                elif revision.payload.get("remoteAllowed") is not True:
                    reason = reason or "POLICY_DISABLED"
                elif not node.local_remote_allowed or not phone.remote_allowed:
                    reason = reason or "LOCAL_PAUSED"
                elif not channel:
                    reason = reason or "CHANNEL_OFFLINE"
        reason = reason or busy.get(serial)
        item.update(
            canControl=reason is None,
            controlReason=reason,
            canForce=reason in {"DEVICE_BUSY", "DEVICE_CONTROL_OCCUPIED"},
        )
        results[serial] = item
    return results
