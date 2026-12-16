"""Node lifecycle operations run under the node row lock acquired in current_agent."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import SessionDep
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import (
    DeviceAgentCredential,
    DeviceAgentEvent,
    DeviceAgentRequest,
)
from tts_erp_v2.device_agents.auth import current_agent
from tts_erp_v2.publishing.daily.repository import database_now

router = APIRouter()
Node = Annotated[DeviceAgent, Depends(current_agent)]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID = Field(alias="requestId")

    @field_validator("request_id", "installation_id", mode="before", check_fields=False)
    @classmethod
    def canonical(cls, value: str) -> str:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError("UUID")
        return value

    def digest(self) -> str:
        data = json.dumps(
            self.model_dump(mode="json", by_alias=True),
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(data.encode()).hexdigest()


class Boot(Command):
    installation_id: UUID = Field(alias="installationId")


class Rotate(Command):
    new_token_hash: str = Field(alias="newTokenHash", pattern=r"^[0-9a-f]{64}$")


def request_record(
    session: Session, node: DeviceAgent, operation: str, body: Command
) -> DeviceAgentRequest:
    record = session.get(DeviceAgentRequest, (node.id, operation, body.request_id))
    if record:
        if record.body_hash != body.digest():
            raise HTTPException(409, {"code": "IDEMPOTENCY_CONFLICT"})
        return record
    return DeviceAgentRequest(
        agent_id=node.id,
        operation=operation,
        request_id=body.request_id,
        body_hash=body.digest(),
    )


def clear_channel(node: DeviceAgent) -> None:
    node.channel_id = None
    node.channel_epoch = None
    node.channel_seen_at = None


@router.post("/me/boots")
def boot(body: Boot, node: Node, session: SessionDep) -> dict:
    record = request_record(session, node, "boots", body)
    if record.reply_json is not None:
        return record.reply_json
    if body.installation_id != node.installation_id:
        raise HTTPException(403, {"code": "FORBIDDEN"})
    node.epoch += 1
    node.last_seq = 0
    node.last_body_hash = None
    node.last_reply_json = None
    node.last_heartbeat_at = None
    node.scan_state = None
    node.local_remote_allowed = False
    clear_channel(node)
    record.reply_json = {
        "epoch": node.epoch,
        "serverTime": database_now(session).isoformat().replace("+00:00", "Z"),
    }
    session.add(record)
    session.commit()
    return record.reply_json


@router.post("/me/credentials/rotate")
def rotate(body: Rotate, node: Node, session: SessionDep) -> dict:
    record = request_record(session, node, "rotate", body)
    if record.reply_json is not None:
        return record.reply_json
    now = database_now(session)
    old = session.scalars(
        select(DeviceAgentCredential).where(
            DeviceAgentCredential.agent_id == node.id,
            DeviceAgentCredential.revoked_at.is_(None),
        )
    ).one()
    old.revoked_at = now
    clear_channel(node)
    session.flush()
    expires = now + timedelta(days=90)
    record.reply_json = {
        "credentialExpiresAt": expires.isoformat().replace("+00:00", "Z")
    }
    session.add_all(
        [
            record,
            DeviceAgentCredential(
                agent_id=node.id,
                token_hash=body.new_token_hash,
                rotation_request_id=body.request_id,
                expires_at=expires,
            ),
            DeviceAgentEvent(
                target=str(node.id),
                event_type="credential_rotated",
                actor=f"agent:{node.id}",
                request_id=body.request_id,
            ),
        ]
    )
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if getattr(exc.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, {"code": "TOKEN_REUSE"}) from None
    return record.reply_json
