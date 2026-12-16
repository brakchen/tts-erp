"""Read current device ownership separately from the last reporting host."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from tts_erp_v2.commerce.shop_access import require_authorized_shop
from tts_erp_v2.db.models.config import RuntimeConfigItem
from tts_erp_v2.db.models.device_agents import DeviceAgent as Agent
from tts_erp_v2.db.models.device_agents import DeviceAgentObservation as Observation
from tts_erp_v2.db.models.device_agents import DeviceAgentShop as Scope
from tts_erp_v2.db.models.device_routes import (
    DeviceAdminRequest,
    DeviceAgentAck,
    DeviceAgentEvent,
)
from tts_erp_v2.db.models.device_routes import DeviceAgentPolicy as Policy
from tts_erp_v2.db.models.device_routes import DeviceAgentRevision as Revision
from tts_erp_v2.db.models.device_routes import DeviceRoute as Route
from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding as Binding
from tts_erp_v2.db.models.publishing_daily import (
    DailyHold,
    DailyResourceLease,
)
from tts_erp_v2.device_agents.boots import Command
from tts_erp_v2.publishing.daily.device_presence import PRESENCE_TTL, presence_for
from tts_erp_v2.publishing.daily.repository import (
    advisory_lock,
    database_now,
    manual_device_busy,
)
from tts_erp_v2.publishing.device_lock import _lock_device_slot


def fresh(now: datetime, seen: datetime | None, ttl: int) -> bool:
    return seen is not None and 0 <= (now - seen).total_seconds() < ttl


def online(node: Agent, now: datetime) -> bool:
    return (
        node.status == "active"
        and node.epoch > 0
        and fresh(now, node.last_heartbeat_at, 90)
    )


def gateway(node: Agent, now: datetime) -> bool:
    return (
        node.status == "active"
        and node.channel_id is not None
        and node.channel_epoch == node.epoch
        and fresh(now, node.channel_seen_at, 30)
    )


def visible():
    return (
        select(Observation, Binding)
        .join(Binding, Binding.device_serial == Observation.device_serial)
        .join(
            Scope,
            and_(
                Scope.agent_id == Observation.agent_id, Scope.shop_pk == Binding.shop_pk
            ),
        )
        .where(Binding.deleted_at.is_(None))
    )


def reporters(
    session: Session, serials: list[str], now: datetime
) -> dict[str, set[UUID]]:
    result = defaultdict(set)
    if not serials:
        return result
    cutoff = now - timedelta(seconds=90)
    rows = session.execute(
        visible()
        .join(Agent, Agent.id == Observation.agent_id)
        .where(
            Observation.device_serial.in_(serials),
            Observation.present.is_(True),
            Observation.epoch == Agent.epoch,
            Agent.status == "active",
            Agent.scan_state == "ok",
            Agent.epoch > 0,
            Agent.last_heartbeat_at > cutoff,
            Agent.last_heartbeat_at <= now,
            Observation.observed_at > cutoff,
            Observation.observed_at <= now,
        )
    )
    for phone, _ in rows:
        result[phone.device_serial].add(phone.agent_id)
    return result


def summary(node: Agent, policy: Policy | None, count: int, now: datetime) -> dict:
    active = online(node, now)
    state = "unavailable"
    if not active and node.last_heartbeat_at:
        state = "stale"
    elif policy and policy.is_available:
        state = "pending"
        if policy.last_result == "rejected":
            state = "rejected"
        elif policy.target_version and policy.applied_version == policy.target_version:
            state = "applied"
    return {
        "agentId": node.id,
        "displayName": node.display_name,
        "os": node.os,
        "agentVersion": node.agent_version,
        "hostOnline": active,
        "gatewayOnline": gateway(node, now),
        "scan": node.scan_state,
        "lastHeartbeatAt": node.last_heartbeat_at,
        "onlineCount": count if active and node.scan_state == "ok" else 0,
        "targetVersion": policy.target_version if policy else 0,
        "appliedVersion": policy.applied_version if policy else 0,
        "configState": state,
        "reasonCode": (node.last_reply_json or {}).get("reasonCode")
        or (policy.reason_code if policy else None),
        "lastAckAt": policy.last_ack_at if policy else None,
        "sourceKey": policy.source_key if policy else None,
        "assignmentVersion": policy.assignment_version if policy else 0,
        "status": node.status,
    }


def read_hosts(
    session: Session, limit: int, offset: int, agent_id: UUID | None = None
) -> dict:
    now = database_now(session)
    query = select(Agent, Policy).outerjoin(Policy, Policy.agent_id == Agent.id)
    if agent_id:
        query = query.where(Agent.id == agent_id)
    rows = session.execute(
        query.order_by(Agent.display_name, Agent.id).limit(limit).offset(offset)
    ).all()
    nodes = {node.id: node for node, _ in rows}
    counts = defaultdict(int)
    devices = []
    phones = session.execute(
        visible()
        .outerjoin(Route, Route.device_serial == Observation.device_serial)
        .add_columns(Route)
        .where(Observation.agent_id.in_(nodes.keys()))
        .order_by(Observation.device_serial)
    ).all()
    sources = (
        reporters(session, [p.device_serial for p, _, _ in phones], now)
        if agent_id
        else {}
    )
    for phone, binding, route in phones:
        node = nodes[phone.agent_id]
        if (
            phone.present
            and phone.epoch == node.epoch
            and phone.adb_state == "device"
            and fresh(now, phone.observed_at, 90)
        ):
            counts[node.id] += 1
        if not agent_id:
            continue
        state = "pending"
        if len(sources[phone.device_serial]) > 1:
            state = "conflict"
        elif route and route.agent_id == agent_id:
            state = (
                route.state
                if binding.enabled
                and route.binding_version == binding.version
                and route.shop_pk == binding.shop_pk
                else "blocked"
            )
        devices.append(
            {
                "deviceSerial": phone.device_serial,
                "adbState": phone.adb_state,
                "remoteAllowed": phone.remote_allowed,
                "present": phone.present,
                "observedAt": phone.observed_at,
                "shopPk": binding.shop_pk,
                "bindingVersion": binding.version,
                "routeState": state,
                "canReapprove": state == "conflict"
                and sources[phone.device_serial] == {agent_id}
                and phone.adb_state == "device",
                "routeGeneration": route.generation if route else 0,
            }
        )
    items = [summary(node, p, counts[node.id], now) for node, p in rows]
    successes = dict(
        session.execute(
            select(DeviceAgentAck.agent_id, func.min(DeviceAgentAck.received_at))
            .join(
                Policy,
                and_(
                    Policy.agent_id == DeviceAgentAck.agent_id,
                    Policy.applied_version == DeviceAgentAck.target_version,
                ),
            )
            .where(
                DeviceAgentAck.agent_id.in_(nodes.keys()),
                DeviceAgentAck.result == "applied",
            )
            .group_by(DeviceAgentAck.agent_id)
        ).all()
    )
    for entry in items:
        entry["lastAppliedAt"] = successes.get(entry["agentId"])
    if not agent_id:
        return {
            "items": items,
            "total": session.scalar(select(func.count()).select_from(Agent)),
        }
    if not items:
        raise HTTPException(404, {"code": "NOT_FOUND"})
    templates = session.scalars(
        select(RuntimeConfigItem)
        .where(
            RuntimeConfigItem.retired_at.is_(None),
            RuntimeConfigItem.published_version > 0,
            RuntimeConfigItem.config_key.op("~")(
                r"^device[.]agent[.]v1([.][a-z0-9_]{1,32})?$"
            ),
        )
        .order_by(RuntimeConfigItem.config_key)
    )
    return items[0] | {
        "shopPks": session.scalars(
            select(Scope.shop_pk)
            .where(Scope.agent_id == agent_id)
            .order_by(Scope.shop_pk)
        ).all(),
        "devices": devices,
        "templates": [
            {"sourceKey": t.config_key, "sourceVersion": t.published_version}
            for t in templates
        ],
    }


class Approval(Command):
    expected_generation: int = Field(alias="expectedGeneration", strict=True, ge=0)
    expected_binding_version: int = Field(
        alias="expectedBindingVersion", strict=True, gt=0
    )
    reason: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")


def approve(
    session: Session, actor: str, agent_id: UUID, serial: str, body: Approval
) -> dict:
    advisory_lock(session, f"agent:approve:{actor}:{body.request_id}")
    prior = session.get(DeviceAdminRequest, (actor, "approve", body.request_id))
    if prior:
        if (
            prior.body_hash != body.digest()
            or prior.reply_json["agentId"] != str(agent_id)
            or prior.reply_json["deviceSerial"] != serial
        ):
            raise HTTPException(409, {"code": "IDEMPOTENCY_CONFLICT"})
        return prior.reply_json
    result = _assign_route(session, actor, agent_id, serial, body)
    session.add(
        DeviceAdminRequest(
            actor=actor,
            operation="approve",
            request_id=body.request_id,
            body_hash=body.digest(),
            reply_json=result,
        )
    )
    session.commit()
    return result


def _policy_ready(session: Session, agent_id: UUID) -> bool:
    policy = session.get(Policy, agent_id)
    if (
        not policy
        or not policy.is_available
        or not policy.target_version
        or policy.applied_version != policy.target_version
    ):
        return False
    revision = session.get(Revision, (agent_id, policy.target_version))
    source = (
        session.get(RuntimeConfigItem, policy.source_key) if policy.source_key else None
    )
    return bool(
        revision
        and source
        and not source.retired_at
        and revision.assignment_version == policy.assignment_version
        and revision.source_key == policy.source_key
        and revision.source_version == source.published_version
        and revision.payload.get("remoteAllowed") is True
    )


def _assign_route(
    session: Session, actor: str, agent_id: UUID, serial: str, body: Approval | None
) -> dict:
    _lock_device_slot(session, serial)
    advisory_lock(session, f"device-binding:{serial}")
    binding = session.get(Binding, serial)
    if (
        not binding
        or binding.deleted_at
        or not binding.enabled
        or not session.get(Scope, (agent_id, binding.shop_pk))
    ):
        raise HTTPException(403, {"code": "FORBIDDEN"})
    require_authorized_shop(session, shop_pk=binding.shop_pk)
    # All hosts with a matching observation are locked in the same order.
    ids = select(Observation.agent_id).where(Observation.device_serial == serial)
    session.scalars(
        select(Agent).where(Agent.id.in_(ids)).order_by(Agent.id).with_for_update()
    ).all()
    route = session.get(Route, serial, with_for_update=True)
    if body and (
        body.expected_generation != (route.generation if route else 0)
        or binding.version != body.expected_binding_version
    ):
        raise HTTPException(409, {"code": "VERSION_CONFLICT"})
    now = database_now(session)
    owners = reporters(session, [serial], now)[serial]
    phone = session.get(Observation, (agent_id, serial))
    if owners != {agent_id} or not phone or phone.adb_state != "device":
        raise HTTPException(409, {"code": "ROUTE_CONFLICT"})
    if body is None:
        # A new reporter cannot move an existing route, override a block,
        # or replace a live legacy bridge. Recheck after the device locks.
        if route and (
            route.agent_id != agent_id
            or route.shop_pk != binding.shop_pk
            or route.state not in {"active", "conflict"}
            or (route.state == "active" and route.binding_version == binding.version)
        ):
            raise HTTPException(409, {"code": "ROUTE_RESERVED"})
        legacy = presence_for(session, [serial]).get(serial) if not route else None
        if legacy and legacy.reported_at > now - PRESENCE_TTL:
            raise HTTPException(409, {"code": "LEGACY_ONLINE"})
        node = session.get(Agent, agent_id)
        if (
            not gateway(node, now)
            or not phone.remote_allowed
            or not node.local_remote_allowed
            or not _policy_ready(session, agent_id)
        ):
            raise HTTPException(409, {"code": "CONTROL_DISABLED"})
    if route and route.agent_id != agent_id:
        old = session.get(Agent, route.agent_id)
        if online(old, now) and old.scan_state != "ok":
            raise HTTPException(409, {"code": "ROUTE_CONFLICT"})
    lease = session.get(DailyResourceLease, f"device:{serial}")
    hold = session.scalar(
        select(DailyHold).where(
            DailyHold.scope_type == "device",
            DailyHold.scope_key.in_([serial, f"device:{serial}"]),
            DailyHold.status != "resolved",
        )
    )
    if manual_device_busy(session, serial) or (lease and lease.state != "idle") or hold:
        raise HTTPException(409, {"code": "DEVICE_BUSY"})
    if not route:
        route = Route(device_serial=serial)
        session.add(route)
    route.agent_id = agent_id
    route.shop_pk = binding.shop_pk
    route.binding_version = binding.version
    route.generation = (route.generation or 0) + 1
    route.state = "active"
    route.changed_by = actor
    route.updated_at = now
    result = {
        "deviceSerial": serial,
        "agentId": str(agent_id),
        "routeGeneration": route.generation,
        "state": "active",
    }
    session.add(
        DeviceAgentEvent(
            event_type="route_approved" if body else "route_auto_assigned",
            target=serial,
            actor=actor,
            request_id=body.request_id if body else None,
            reason_code=body.reason if body else "AUTO_CONNECT",
        )
    )
    return result


def mark_conflicts(session: Session, serials: list[str]) -> None:
    """Persist a live, in-scope collision. Only the original owner may recover automatically."""
    candidates = reporters(session, serials, database_now(session))
    for serial in sorted(
        serial for serial, agents in candidates.items() if len(agents) > 1
    ):
        _lock_device_slot(session, serial)
        advisory_lock(session, f"device-binding:{serial}")
        route = session.get(Route, serial, with_for_update=True)
        if not route or route.state != "active":
            continue
        now = database_now(session)
        if len(reporters(session, [serial], now)[serial]) < 2:
            continue
        route.state = "conflict"
        route.updated_at = now
        route.changed_by = "system:device-agents"
        session.add(
            DeviceAgentEvent(
                event_type="route_conflict",
                target=serial,
                actor=route.changed_by,
                reason_code="ROUTE_CONFLICT",
            )
        )


def auto_candidates(session: Session, agent_id: UUID, serials: list[str]) -> list[str]:
    # Filter in one query. Only transitions need per-phone transaction locks.
    return list(
        session.scalars(
            visible()
            .outerjoin(Route, Route.device_serial == Observation.device_serial)
            .where(
                Observation.agent_id == agent_id,
                Observation.device_serial.in_(serials),
                Observation.present.is_(True),
                Observation.remote_allowed.is_(True),
                Observation.adb_state == "device",
                Binding.enabled.is_(True),
                (Route.device_serial.is_(None))
                | (
                    (Route.agent_id == agent_id)
                    & (Route.shop_pk == Binding.shop_pk)
                    & (
                        (Route.state == "conflict")
                        | (
                            (Route.state == "active")
                            & (Route.binding_version != Binding.version)
                        )
                    )
                ),
            )
            .with_only_columns(Observation.device_serial, maintain_column_froms=True)
        )
    )


def reconcile(agent_id: UUID, serials: list[str]) -> None:
    from tts_erp_v2.db.base import get_session_factory

    factory = get_session_factory()
    with factory.begin() as session:
        mark_conflicts(session, serials)
        candidates = auto_candidates(session, agent_id, serials)
    for serial in candidates:
        try:
            with factory.begin() as session:
                _assign_route(
                    session, f"system:agent:{agent_id}", agent_id, serial, None
                )
        except HTTPException as exc:
            if exc.status_code not in (403, 404, 409):
                raise
            # Busy, out of scope or conflicting. Retry on the next heartbeat.
