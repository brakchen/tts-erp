"""Replace one node's observations only after the whole snapshot validates."""

from __future__ import annotations

from typing import Literal, Self
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy import and_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import SessionDep
from tts_erp_v2.db.models.device_agents import DeviceAgentObservation as Observation
from tts_erp_v2.db.models.device_agents import DeviceAgentShop as Scope
from tts_erp_v2.db.models.device_routes import DeviceRoute as Route
from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding as Binding
from tts_erp_v2.device_agents.auth import current_agent
from tts_erp_v2.device_agents.boots import Command
from tts_erp_v2.device_agents.policy import materialize
from tts_erp_v2.device_agents.routes import reconcile
from tts_erp_v2.publishing.daily.repository import database_now

router = APIRouter()


class Phone(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_serial: str = Field(alias="deviceSerial", pattern=r"^[A-Za-z0-9]{4,64}$")
    adb_state: Literal["device", "offline", "unauthorized", "unknown"] = Field(
        alias="adbState"
    )
    remote_allowed: StrictBool = Field(alias="remoteAllowed")


class Heartbeat(Command):
    epoch: int = Field(strict=True, ge=1, le=2**63 - 1)
    seq: int = Field(strict=True, ge=1, le=2**63 - 1)
    agent_version: str = Field(
        alias="agentVersion", min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9.+_-]+$"
    )
    os: Literal["windows", "linux"]
    local_remote_allowed: StrictBool = Field(alias="localRemoteAllowed")
    scan: Literal["ok", "error"]
    applied_version: int = Field(
        alias="appliedVersion", strict=True, ge=0, le=2**63 - 1
    )
    devices: list[Phone] | None = Field(default=None, max_length=200)
    reason_code: str | None = Field(
        default=None, alias="reasonCode", pattern=r"^[A-Z][A-Z0-9_]{0,63}$"
    )

    @model_validator(mode="after")
    def validate_snapshot(self) -> Self:
        if self.scan == "error":
            if "devices" in self.model_fields_set or not self.reason_code:
                raise ValueError("error requires reason only")
        elif (
            self.devices is None
            or "reason_code" in self.model_fields_set
            or len({p.device_serial for p in self.devices}) != len(self.devices)
        ):
            raise ValueError("unique devices required")
        return self


def _device_routes(
    session: Session, agent_id: UUID, serials: list[str]
) -> dict[str, str]:
    # Missing bindings and bindings outside this node's scope are indistinguishable.
    # Never join an old route for a serial that has since changed shops or slots.
    result = dict.fromkeys(serials, "unconfirmed")
    if not serials:
        return result
    rows = session.execute(
        select(
            Binding.device_serial,
            Binding.enabled,
            Route.state,
            Route.agent_id == agent_id,
        )
        .select_from(Binding)
        .join(Scope, and_(Scope.shop_pk == Binding.shop_pk, Scope.agent_id == agent_id))
        .outerjoin(
            Route,
            and_(
                Route.device_serial == Binding.device_serial,
                Route.shop_pk == Binding.shop_pk,
                Route.binding_version == Binding.version,
            ),
        )
        .where(Binding.device_serial.in_(serials), Binding.deleted_at.is_(None))
    )
    for serial, enabled, state, owned in rows:
        if not enabled or state == "blocked":
            result[serial] = "disabled"
        elif state in {"legacy", "conflict"}:
            result[serial] = state
        elif state == "active":
            result[serial] = "active" if owned else "other_host"
        else:
            result[serial] = "pending"
    return result


@router.post("/me/heartbeat")
def heartbeat(
    body: Heartbeat, request: Request, session: SessionDep, background: BackgroundTasks
) -> dict:
    # Defer the authenticated row lock until after validation of every phone.
    node = current_agent(request, session)
    if body.epoch != node.epoch:
        raise HTTPException(409, {"code": "STALE_EPOCH"})
    if body.seq < node.last_seq:
        raise HTTPException(409, {"code": "STALE_SEQ"})
    digest = body.digest()
    if body.seq == node.last_seq:
        if digest != node.last_body_hash:
            raise HTTPException(409, {"code": "SEQ_CONFLICT"})
        return node.last_reply_json["response"]

    now = database_now(session)
    serials = [phone.device_serial for phone in body.devices or ()]
    if body.devices is not None:
        records = [
            {
                "agent_id": node.id,
                **phone.model_dump(),
                "observed_at": now,
                "present": True,
                "epoch": node.epoch,
                "seq": body.seq,
            }
            for phone in body.devices
        ]
        session.execute(
            update(Observation)
            .where(
                Observation.agent_id == node.id,
                Observation.present.is_(True),
                Observation.device_serial.not_in(serials),
            )
            .values(
                present=False,
                remote_allowed=False,
                observed_at=now,
                epoch=node.epoch,
                seq=body.seq,
            )
        )
        if records:
            statement = insert(Observation).values(records)
            session.execute(
                statement.on_conflict_do_update(
                    index_elements=["agent_id", "device_serial"],
                    set_={
                        key: statement.excluded[key]
                        for key in (
                            "adb_state",
                            "remote_allowed",
                            "present",
                            "observed_at",
                            "epoch",
                            "seq",
                        )
                    },
                )
            )
        node.last_success_at = now
    node.agent_version = body.agent_version
    node.os = body.os
    node.last_seq = body.seq
    node.last_body_hash = digest
    node.scan_state = body.scan
    node.last_heartbeat_at = now
    node.local_remote_allowed = body.local_remote_allowed
    policy = materialize(session, node)
    target = policy.target_version if policy else 0
    reply = {
        "epoch": node.epoch,
        "acceptedSeq": body.seq,
        "serverTime": now.isoformat().replace("+00:00", "Z"),
        "targetVersion": target,
        "syncRequired": target != body.applied_version
        or not policy
        or not policy.is_available,
    }
    if body.devices is not None:
        # Ownership reflects this transaction. First assignment runs after commit.
        reply["deviceRoutes"] = _device_routes(session, node.id, serials)
    node.last_reply_json = {"response": reply, "reasonCode": body.reason_code}
    agent_id = node.id
    session.commit()
    if serials:
        background.add_task(reconcile, agent_id, serials)
    return reply
