"""RunningHub 路由公共运行时：会话依赖、请求校验路由类、角色门、router 构造、对象存储与客户端工厂。"""


from __future__ import annotations

import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session, require_cookie_csrf, require_role_at_least
from tts_erp_v2.db.models.runninghub import (
    GenerationProfile,
)
from tts_erp_v2.proxy.errors import DecryptionError, SigningError
from tts_erp_v2.proxy.token_service import load_runninghub_api_key
from tts_erp_v2.runninghub.client import RunningHubClient
from tts_erp_v2.runninghub.media import ObjectStore

SessionDep = Annotated[Session, Depends(get_session)]


class SafeInputRoute(APIRoute):
    """Pydantic input/ctx may echo credentials accidentally posted by a client."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe_handler(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as error:
                return JSONResponse(
                    status_code=422,
                    content={
                        "detail": [
                            {
                                "loc": item["loc"],
                                "type": item["type"],
                                "msg": "Invalid request field",
                            }
                            for item in error.errors()
                        ]
                    },
                )

        return safe_handler


def gate(request: Request) -> None:
    role = "readonly" if request.method == "GET" else "readwrite"
    require_role_at_least(request, role)
    if request.method != "GET":
        require_cookie_csrf(request)


router = APIRouter(
    prefix="/v2/runninghub",
    tags=["runninghub"],
    dependencies=[Depends(gate)],
    route_class=SafeInputRoute,
)


def get_store() -> ObjectStore:
    return ObjectStore()


def _profile(session: Session) -> GenerationProfile:
    row = session.get(GenerationProfile, "default")
    if not row:
        raise HTTPException(503, "RUNNINGHUB_MIGRATION_REQUIRED")
    return row


def _client(session: Session, profile: GenerationProfile) -> RunningHubClient:
    try:
        key = load_runninghub_api_key(session, profile.credential_ref)
        return RunningHubClient(
            key, os.environ.get("RUNNINGHUB_BASE_URL", "https://www.runninghub.cn")
        )
    except (SigningError, DecryptionError, ValueError):
        raise HTTPException(503, "CREDENTIAL_UNAVAILABLE") from None


def _actor(request: Request) -> str:
    return (
        "user:" + str(request.scope.get("user_id"))
        if request.scope.get("user_id")
        else "key:" + str(request.scope.get("api_key_id", "operator"))
    )
