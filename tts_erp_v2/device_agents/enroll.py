from __future__ import annotations

import hashlib
import json
import secrets
from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from tts_erp_v2.api.deps import SessionDep
from tts_erp_v2.commerce.shop_access import require_authorized_shop
from tts_erp_v2.db.models.device_agents import (
    DeviceAgent,
    DeviceAgentEnrollment,
    DeviceAgentShop,
)
from tts_erp_v2.db.models.device_routes import DeviceAgentCredential
from tts_erp_v2.device_agents.auth import invalid
from tts_erp_v2.device_agents.policy import materialize
from tts_erp_v2.publishing.daily.repository import database_now

router = APIRouter()


class Pair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID = Field(alias="requestId")
    installation_id: UUID = Field(alias="installationId")
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{32}$")
    os: Literal["windows", "linux"]
    agent_version: str = Field(
        alias="agentVersion", min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9.+_-]+$"
    )
    token_hash: str = Field(alias="tokenHash", pattern=r"^[0-9a-f]{64}$")

    @field_validator("request_id", "installation_id", mode="before")
    @classmethod
    def canonical(cls, value: str) -> str:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError("UUID")
        return value


@router.post("/enroll", status_code=201)
def enroll(body: Pair, request: Request, session: SessionDep) -> dict:
    if "authorization" in request.headers:
        raise invalid()
    digest = hashlib.sha256(("device-enrollment:v1:" + body.code).encode()).hexdigest()
    request.app.state.codes.check(digest)
    row = session.scalar(
        select(DeviceAgentEnrollment)
        .where(DeviceAgentEnrollment.code_hash == digest)
        .with_for_update()
    )
    now = database_now(session)
    if (
        not row
        or not secrets.compare_digest(row.code_hash, digest)
        or row.expires_at <= now
    ):
        raise invalid()
    canonical = json.dumps(
        body.model_dump(mode="json", by_alias=True),
        sort_keys=True,
        separators=(",", ":"),
    )
    fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
    if row.consumed_at:
        if not row.redeem_hash or not secrets.compare_digest(
            row.redeem_hash, fingerprint
        ):
            raise invalid()
        agent = session.get(DeviceAgent, row.agent_id, with_for_update=True)
        credential = session.scalar(
            select(DeviceAgentCredential).where(
                DeviceAgentCredential.agent_id == row.agent_id,
                DeviceAgentCredential.token_hash == body.token_hash,
                DeviceAgentCredential.revoked_at.is_(None),
            )
        )
        if (
            not agent
            or agent.status != "active"
            or not credential
            or credential.expires_at <= now
        ):
            raise invalid()
        expires = credential.expires_at
    else:
        if not row.shop_pks:
            raise invalid()
        for shop in row.shop_pks:
            try:
                require_authorized_shop(session, shop_pk=shop)
            except HTTPException:
                raise invalid() from None
        agent = DeviceAgent(
            id=uuid4(),
            installation_id=body.installation_id,
            display_name=row.display_name,
            os=body.os,
            agent_version=body.agent_version,
        )
        expires = now + timedelta(days=90)
        try:
            session.add(agent)
            session.flush()
            materialize(session, agent)
            session.add_all(
                DeviceAgentShop(agent_id=agent.id, shop_pk=shop)
                for shop in row.shop_pks
            )
            session.add(
                DeviceAgentCredential(
                    agent_id=agent.id, token_hash=body.token_hash, expires_at=expires
                )
            )
            row.agent_id = agent.id
            row.consumed_at = now
            row.installation_id = body.installation_id
            row.redeem_request_id = body.request_id
            row.redeem_hash = fingerprint
            session.commit()
        except IntegrityError:
            session.rollback()
            raise invalid() from None
    return {
        "agentId": agent.id,
        "displayName": agent.display_name,
        "credentialExpiresAt": expires,
    }
