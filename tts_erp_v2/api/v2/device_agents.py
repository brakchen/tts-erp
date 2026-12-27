"""ERP administration only. Device credentials are not ERP credentials."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from tts_erp_v2.api.deps import SessionDep, require_cookie_csrf, require_role_at_least
from tts_erp_v2.commerce.shop_access import (
    authorized_shop_clause,
    require_authorized_shop,
)
from tts_erp_v2.db.models.commerce import ChannelAccount
from tts_erp_v2.db.models.device_agents import DeviceAgent, DeviceAgentShop
from tts_erp_v2.db.models.device_agents import DeviceAgentEnrollment as Enrollment
from tts_erp_v2.db.models.device_routes import (
    DeviceAdminRequest,
    DeviceAgentCredential,
    DeviceAgentEvent,
)
from tts_erp_v2.db.models.security import ApiKey
from tts_erp_v2.device_agents.boots import Command, clear_channel
from tts_erp_v2.device_agents.policy import Assignment, assign, materialize
from tts_erp_v2.device_agents.routes import Approval, approve, read_hosts
from tts_erp_v2.device_agents.shop_grants import ShopGrant, grant_candidates, grant_shop
from tts_erp_v2.device_agents.updates import Rollout
from tts_erp_v2.publishing.daily.repository import advisory_lock, database_now


class AdminRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def authorized(request: Request) -> Response:
            scope = request.scope
            if (
                scope.get("auth_method") != "cookie"
                or not scope.get("user_id")
                or "page:daily-video-devices" not in (scope.get("user_pages") or ())
            ):
                raise HTTPException(403, {"code": "FORBIDDEN"})
            try:
                require_role_at_least(request, "admin")
                if request.method != "GET":
                    require_cookie_csrf(request)
            except HTTPException:
                raise HTTPException(403, {"code": "FORBIDDEN"}) from None
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, {"code": "INVALID_PAYLOAD"}) from None

        return authorized


router = APIRouter(prefix="/v2/device-agents", route_class=AdminRoute)


class EnrollmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID = Field(alias="requestId")
    display_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
    ] = Field(alias="displayName")
    shop_pks: list[Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]] = Field(
        alias="shopPks", min_length=1
    )

    @field_validator("request_id", mode="before")
    @classmethod
    def canonical(cls, value: str) -> str:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError("canonical UUID required")
        return value

    @field_validator("shop_pks")
    @classmethod
    def normalize(cls, values: list[int]) -> list[int]:
        return sorted(set(values))


# The existing cookie-only administration surface remains isolated from API keys.
registration = APIRouter(prefix="/v2/device-agents/register")


_REGISTRATION_ROLES = {"readwrite", "admin"}


def _registration_actor(request: Request, session: SessionDep) -> str:
    scope = request.scope
    digest = scope.get("api_key_hash")
    if (
        scope.get("auth_method") != "bearer"
        or scope.get("api_key_role") not in _REGISTRATION_ROLES
        or not digest
    ):
        raise HTTPException(403, {"code": "READWRITE_TOKEN_REQUIRED"})
    api_key = session.scalar(
        select(ApiKey).where(ApiKey.key_hash == digest).with_for_update(read=True)
    )
    if (
        not api_key
        or api_key.status != "active"
        or api_key.role not in _REGISTRATION_ROLES
        or (api_key.last_used_at and api_key.last_used_at.year < 1970)
    ):
        raise HTTPException(403, {"code": "READWRITE_TOKEN_REQUIRED"})
    return f"key:{digest}"


def _registration_shops(request: Request, session: SessionDep) -> dict:
    scopes = request.scope.get("api_key_scopes") or ()
    shops = session.execute(
        select(ChannelAccount.id, ChannelAccount.shop_id, ChannelAccount.account_name)
        .where(text(authorized_shop_clause()))
        .order_by(ChannelAccount.id)
    )
    return {
        pk: (f"{name} ({external})" if name else external)
        for pk, external, name in shops
        if not scopes or "*" in scopes or f"seller:{external}" in scopes
    }


@registration.get("/shops")
def registration_shops(
    request: Request, response: Response, session: SessionDep
) -> dict:
    _registration_actor(request, session)
    response.headers["Cache-Control"] = "no-store"
    return {
        "items": [
            {"id": pk, "name": name}
            for pk, name in _registration_shops(request, session).items()
        ]
    }


class TokenRegistration(EnrollmentCreate):
    # Only legacy clients send a subset. Explicit empty lists remain invalid.
    shop_pks: list[Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]] = Field(
        alias="shopPks", default_factory=list, min_length=1
    )
    installation_id: UUID = Field(alias="installationId")
    os: Literal["windows", "linux"]
    agent_version: str = Field(alias="agentVersion", pattern=r"^[a-zA-Z0-9.+_-]{1,64}$")
    token_hash: str = Field(alias="tokenHash", pattern=r"^[0-9a-f]{64}$")


@registration.post("", status_code=201)
def register_by_token(
    body: TokenRegistration, request: Request, response: Response, session: SessionDep
) -> dict:
    actor = _registration_actor(request, session)
    response.headers["Cache-Control"] = "no-store"
    allowed = _registration_shops(request, session)
    if not allowed or not set(body.shop_pks).issubset(allowed):
        raise HTTPException(403, {"code": "SHOP_DENIED"})
    fingerprint = hashlib.sha256(
        json.dumps(body.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()
    advisory_lock(session, f"agent:register:{body.installation_id}")
    advisory_lock(session, f"agent:register-request:{actor}:{body.request_id}")
    now = database_now(session)
    conflict = HTTPException(409, {"code": "REGISTRATION_CONFLICT"})
    prior = session.get(DeviceAdminRequest, (actor, "register", body.request_id))
    if prior:
        if not secrets.compare_digest(prior.body_hash, fingerprint):
            raise conflict
        node = session.get(
            DeviceAgent, UUID(prior.reply_json["agentId"]), with_for_update=True
        )
        if (
            not node
            or node.status != "active"
            or not session.scalar(
                select(DeviceAgentCredential.id).where(
                    DeviceAgentCredential.agent_id == node.id,
                    DeviceAgentCredential.token_hash == body.token_hash,
                    DeviceAgentCredential.revoked_at.is_(None),
                    DeviceAgentCredential.expires_at > now,
                )
            )
        ):
            raise conflict
        # A retry must neither expand the original grant nor bypass a scope reduction.
        existing = session.scalars(
            select(DeviceAgentShop.shop_pk).where(DeviceAgentShop.agent_id == node.id)
        )
        if not set(existing).issubset(allowed):
            raise HTTPException(403, {"code": "SHOP_DENIED"})
        return prior.reply_json
    agent_id = uuid4()
    expires = now + timedelta(days=90)
    reply = {
        "agentId": str(agent_id),
        "displayName": body.display_name,
        "credentialExpiresAt": expires.isoformat(),
    }
    try:
        node = DeviceAgent(
            id=agent_id,
            installation_id=body.installation_id,
            display_name=body.display_name,
            os=body.os,
            agent_version=body.agent_version,
        )
        session.add(node)
        session.flush()
        materialize(session, node)
        session.add_all(
            DeviceAgentShop(agent_id=agent_id, shop_pk=pk)
            for pk in (body.shop_pks or allowed)
        )
        session.add(
            DeviceAgentCredential(
                agent_id=agent_id, token_hash=body.token_hash, expires_at=expires
            )
        )
        session.add(
            DeviceAdminRequest(
                actor=actor,
                operation="register",
                request_id=body.request_id,
                body_hash=fingerprint,
                reply_json=reply,
            )
        )
        session.add(
            DeviceAgentEvent(
                actor=actor,
                event_type="agent_registered",
                target=str(agent_id),
                request_id=body.request_id,
            )
        )
        session.commit()
    except IntegrityError:
        session.rollback()
        raise conflict from None
    return reply


class EnrollmentIssued(BaseModel):
    enrollment_id: UUID = Field(serialization_alias="enrollmentId")
    code: str
    expires_at: datetime = Field(serialization_alias="expiresAt")


@router.post("/enrollments", status_code=201)
def create_enrollment(
    body: EnrollmentCreate, request: Request, response: Response, session: SessionDep
) -> EnrollmentIssued:
    actor = f"user:{request.scope['user_id']}"
    try:
        for shop in body.shop_pks:
            require_authorized_shop(session, shop_pk=shop)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        raise HTTPException(403, {"code": "FORBIDDEN"}) from None

    canonical = json.dumps(
        body.model_dump(mode="json", by_alias=True),
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    advisory_lock(session, f"agent:issue:{body.request_id}")
    prior = session.get(DeviceAdminRequest, (actor, "issue", body.request_id))
    if prior is not None and secrets.compare_digest(prior.body_hash, digest):
        raise HTTPException(409, {"code": "CODE_ALREADY_ISSUED", **prior.reply_json})
    if prior is not None or session.scalar(
        select(Enrollment.id).where(Enrollment.request_id == body.request_id)
    ):
        raise HTTPException(409, {"code": "IDEMPOTENCY_CONFLICT"})

    # Same named installation and exact scope form one outstanding invitation.
    advisory_lock(session, f"agent:scope:{body.display_name}:{body.shop_pks}")
    now = database_now(session)
    session.execute(
        update(Enrollment)
        .where(
            Enrollment.display_name == body.display_name,
            Enrollment.shop_pks == body.shop_pks,
            Enrollment.consumed_at.is_(None),
            Enrollment.expires_at > now,
        )
        .values(expires_at=now)
    )
    code = secrets.token_urlsafe(24)
    issued = EnrollmentIssued(
        enrollment_id=uuid4(), code=code, expires_at=now + timedelta(minutes=10)
    )
    session.add(
        Enrollment(
            id=issued.enrollment_id,
            request_id=body.request_id,
            display_name=body.display_name,
            shop_pks=body.shop_pks,
            created_by=actor,
            expires_at=issued.expires_at,
            code_hash=hashlib.sha256(
                ("device-enrollment:v1:" + code).encode()
            ).hexdigest(),
        )
    )
    session.add(
        DeviceAdminRequest(
            actor=actor,
            operation="issue",
            request_id=body.request_id,
            body_hash=digest,
            reply_json={"enrollmentId": str(issued.enrollment_id)},
        )
    )
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return issued


class Revoke(Command):
    reason: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")


@router.post("/{agentId}/revoke")
def revoke(agentId: UUID, body: Revoke, request: Request, session: SessionDep) -> dict:
    actor = f"user:{request.scope['user_id']}"
    advisory_lock(session, f"agent:revoke:{actor}:{body.request_id}")
    prior = session.get(DeviceAdminRequest, (actor, "revoke", body.request_id))
    target = str(agentId)
    if prior:
        if prior.body_hash != body.digest() or prior.reply_json["agentId"] != target:
            raise HTTPException(409, {"code": "IDEMPOTENCY_CONFLICT"})
        return prior.reply_json
    node = session.get(DeviceAgent, agentId, with_for_update=True)
    if not node:
        raise HTTPException(404, {"code": "NOT_FOUND"})
    if node.status != "revoked":
        node.status = "revoked"
        node.revoked_at = database_now(session)
        node.epoch += 1
        node.local_remote_allowed = False
        clear_channel(node)
        session.execute(
            update(DeviceAgentCredential)
            .where(
                DeviceAgentCredential.agent_id == node.id,
                DeviceAgentCredential.revoked_at.is_(None),
            )
            .values(revoked_at=node.revoked_at)
        )
        session.add(
            DeviceAgentEvent(
                event_type="revoked",
                target=target,
                actor=actor,
                reason_code=body.reason,
                request_id=body.request_id,
            )
        )
    reply = {"agentId": target, "status": "revoked"}
    session.add(
        DeviceAdminRequest(
            actor=actor,
            operation="revoke",
            request_id=body.request_id,
            body_hash=body.digest(),
            reply_json=reply,
        )
    )
    session.commit()
    return reply


@router.get("")
def hosts(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    return read_hosts(session, limit, offset)


@router.get("/updates")
def release_status(session: SessionDep) -> dict:
    from tts_erp_v2.device_agents.updates import console
    return console(session)


@router.post("/updates")
def release_control(body: Rollout, request: Request, session: SessionDep) -> dict:
    from tts_erp_v2.device_agents.updates import publish
    return publish(session, body, str(request.scope["user_id"]))


@router.get("/{agentId}")
def detail(agentId: UUID, session: SessionDep) -> dict:
    host = read_hosts(session, 1, 0, agentId)
    return host | {"shopGrantCandidates": grant_candidates(session, agentId)}


@router.put("/{agentId}/shop-grants/{serial}")
def grant_bound_shop(
    agentId: UUID,
    serial: Annotated[str, Path(pattern=r"^[A-Za-z0-9]{4,64}$")],
    body: ShopGrant,
    request: Request,
    session: SessionDep,
) -> dict:
    return grant_shop(session, f"user:{request.scope['user_id']}", agentId, serial, body)


@router.put("/{agentId}/routes/{serial}")
def assign_route(
    agentId: UUID,
    serial: Annotated[str, Path(pattern=r"^[A-Za-z0-9]{4,64}$")],
    body: Approval,
    request: Request,
    session: SessionDep,
) -> dict:
    return approve(session, f"user:{request.scope['user_id']}", agentId, serial, body)


@router.put("/{agentId}/policy")
def assign_policy(
    agentId: UUID, body: Assignment, request: Request, session: SessionDep
) -> dict:
    return assign(session, f"user:{request.scope['user_id']}", agentId, body)
