"""Explicit, additive shop access for an already enrolled host."""

from datetime import datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tts_erp_v2.commerce.shop_access import (
    authorized_shop_clause,
    require_authorized_shop,
)
from tts_erp_v2.db.models.commerce import ChannelAccount
from tts_erp_v2.db.models.device_agents import DeviceAgent as Agent
from tts_erp_v2.db.models.device_agents import DeviceAgentObservation as Observation
from tts_erp_v2.db.models.device_agents import DeviceAgentShop as Scope
from tts_erp_v2.db.models.device_routes import DeviceAdminRequest, DeviceAgentEvent
from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding as Binding
from tts_erp_v2.device_agents.boots import Command
from tts_erp_v2.publishing.daily.repository import advisory_lock, database_now


class ShopGrant(Command):
    expected_shop_pk: int = Field(
        alias="expectedShopPk", strict=True, gt=0, le=2**63 - 1
    )
    expected_binding_version: int = Field(
        alias="expectedBindingVersion", strict=True, gt=0
    )


def _connected(agent_id: UUID, now: datetime):
    """Only the most recent successful full snapshot can justify a grant."""
    cutoff = now - timedelta(seconds=90)
    return (
        select(Observation.device_serial)
        .join(Agent, Agent.id == Observation.agent_id)
        .where(
            Agent.id == agent_id,
            Agent.status == "active",
            Agent.epoch > 0,
            Agent.scan_state == "ok",
            Agent.last_heartbeat_at > cutoff,
            Agent.last_heartbeat_at <= now,
            Observation.present.is_(True),
            Observation.adb_state == "device",
            Observation.epoch == Agent.epoch,
            Observation.seq == Agent.last_seq,
            Observation.observed_at > cutoff,
            Observation.observed_at <= now,
        )
    )


def grant_candidates(session: Session, agent_id: UUID) -> list[dict]:
    # Only the ERP admin detail view sees these. Do not broaden visible()
    # or disclose other shops or agents to the host via its heartbeat.
    granted = select(Scope.shop_pk).where(Scope.agent_id == agent_id)
    rows = session.execute(
        select(Binding.device_serial, Binding.shop_pk, Binding.version)
        .join(ChannelAccount, ChannelAccount.id == Binding.shop_pk)
        .where(
            Binding.device_serial.in_(_connected(agent_id, database_now(session))),
            Binding.enabled.is_(True),
            Binding.deleted_at.is_(None),
            Binding.shop_pk.not_in(granted),
            text(authorized_shop_clause()),
        )
        .order_by(Binding.device_serial)
    )
    return [
        {"deviceSerial": serial, "shopPk": shop, "bindingVersion": version}
        for serial, shop, version in rows
    ]


def grant_shop(
    session: Session, actor: str, agent_id: UUID, serial: str, body: ShopGrant
) -> dict:
    advisory_lock(session, f"agent:grant-shop:{actor}:{body.request_id}")
    prior = session.get(DeviceAdminRequest, (actor, "grant-shop", body.request_id))
    if prior:
        if (
            prior.body_hash != body.digest()
            or prior.reply_json["agentId"] != str(agent_id)
            or prior.reply_json["deviceSerial"] != serial
        ):
            raise HTTPException(409, {"code": "IDEMPOTENCY_CONFLICT"})
        return prior.reply_json

    # Same binding -> host lock order as route approval. Holding the host
    # serializes grants for different phones belonging to the same shop,
    # and prevents a heartbeat or revocation from replacing the evidence.
    advisory_lock(session, f"device-binding:{serial}")
    binding = session.get(Binding, serial, with_for_update=True)
    if not binding or binding.deleted_at or not binding.enabled:
        raise HTTPException(403, {"code": "FORBIDDEN"})
    if (
        binding.shop_pk != body.expected_shop_pk
        or binding.version != body.expected_binding_version
    ):
        raise HTTPException(409, {"code": "VERSION_CONFLICT"})
    if not session.get(Agent, agent_id, with_for_update=True):
        raise HTTPException(404, {"code": "NOT_FOUND"})
    connected = _connected(agent_id, database_now(session))
    if not session.scalar(connected.where(Observation.device_serial == serial)):
        raise HTTPException(409, {"code": "DEVICE_OFFLINE"})
    try:
        require_authorized_shop(session, shop_pk=binding.shop_pk)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        raise HTTPException(403, {"code": "FORBIDDEN"}) from None

    added = session.get(Scope, (agent_id, binding.shop_pk)) is None
    if added:
        session.add(Scope(agent_id=agent_id, shop_pk=binding.shop_pk))
        session.add(
            DeviceAgentEvent(
                event_type="shop_granted",
                target=str(agent_id),
                actor=actor,
                request_id=body.request_id,
                reason_code="ADMIN_GRANT_BOUND_SHOP",
            )
        )
    reply = {
        "agentId": str(agent_id),
        "deviceSerial": serial,
        "shopPk": binding.shop_pk,
        "bindingVersion": binding.version,
        "added": added,
    }
    session.add(
        DeviceAdminRequest(
            actor=actor,
            operation="grant-shop",
            request_id=body.request_id,
            body_hash=body.digest(),
            reply_json=reply,
        )
    )
    # Route ownership is deliberately left to normal post-heartbeat arbitration.
    session.commit()
    return reply
