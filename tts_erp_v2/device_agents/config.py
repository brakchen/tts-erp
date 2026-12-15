"""Project one signed-in node's immutable delivery; acknowledge separately."""

from __future__ import annotations

import hashlib
from typing import Literal, Self

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator

from tts_erp_v2.api.deps import SessionDep
from tts_erp_v2.db.models.device_routes import DeviceAgentAck, DeviceAgentRevision
from tts_erp_v2.device_agents.boots import Command, Node, request_record
from tts_erp_v2.device_agents.policy import materialize
from tts_erp_v2.publishing.daily.repository import database_now
from tts_erp_v2.runtime_config.validation import DEVICE_KEY
from tts_erp_v2.runtime_config.workflow import canonical_json

router = APIRouter()


@router.get("/me/config")
def config(request: Request, node: Node, session: SessionDep) -> Response:
    policy = materialize(session, node)
    if not policy or not policy.is_available:
        session.commit()
        raise HTTPException(404, {"code": "POLICY_UNAVAILABLE"})
    version = policy.target_version
    revision = session.get(DeviceAgentRevision, (node.id, version))
    if not revision:
        raise HTTPException(503, {"code": "TEMPORARILY_UNAVAILABLE"})
    projection = {
        "items": {DEVICE_KEY: {"version": version, "payload": revision.payload}}
    }
    digest = hashlib.sha256(
        node.id.bytes + canonical_json(projection).encode()
    ).hexdigest()
    tag = f'"{digest}"'
    headers = {
        "ETag": tag,
        "Cache-Control": "private, no-cache",
        "Vary": "Authorization",
    }
    session.commit()
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers=headers)
    return JSONResponse(projection, headers=headers)


class Ack(Command):
    target_version: int = Field(alias="targetVersion", strict=True, ge=1, le=2**63 - 1)
    applied_version: int = Field(
        alias="appliedVersion", strict=True, ge=0, le=2**63 - 1
    )
    result: Literal["applied", "rejected"]
    reason_code: str | None = Field(
        alias="reasonCode", default=None, pattern=r"^[A-Z][A-Z0-9_]{0,63}$"
    )

    @model_validator(mode="after")
    def outcome(self) -> Self:
        if self.result == "applied":
            if (
                self.target_version != self.applied_version
                or "reason_code" in self.model_fields_set
            ):
                raise ValueError("inconsistent success")
        elif not self.reason_code or self.applied_version >= self.target_version:
            raise ValueError("invalid rejection")
        return self


@router.post("/me/config-acks")
def acknowledge(body: Ack, node: Node, session: SessionDep) -> dict:
    record = request_record(session, node, "ack", body)
    if record.reply_json is not None:
        return record.reply_json
    policy = materialize(session, node)
    if (
        not policy
        or body.target_version > policy.target_version
        or not session.get(DeviceAgentRevision, (node.id, body.target_version))
    ):
        raise HTTPException(409, {"code": "VERSION_CONFLICT"})
    now = database_now(session)
    record.reply_json = {
        "receivedAt": now.isoformat().replace("+00:00", "Z"),
        "targetVersion": body.target_version,
    }
    session.add(record)
    current = body.target_version == policy.target_version and policy.is_available
    settled = policy.applied_version >= body.target_version
    if body.result == "rejected" or not settled or not current:
        session.add(
            DeviceAgentAck(agent_id=node.id, received_at=now, **body.model_dump())
        )
    if current and not settled:
        policy.last_ack_at = now
        policy.last_result = body.result
        policy.reason_code = body.reason_code
        if body.result == "applied":
            policy.applied_version = body.target_version
    session.commit()
    return record.reply_json
