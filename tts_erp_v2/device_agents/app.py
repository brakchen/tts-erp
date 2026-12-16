"""Single worker entry point. Mount separately from the ERP application."""

from __future__ import annotations

import os
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tts_erp_v2.device_agents.auth import Budget
from tts_erp_v2.device_agents.boots import router as lifecycle
from tts_erp_v2.device_agents.config import router as configuration
from tts_erp_v2.device_agents.enroll import router
from tts_erp_v2.device_agents.gateway import Hub, run_db
from tts_erp_v2.device_agents.gateway import router as channels
from tts_erp_v2.device_agents.heartbeat import router as reports
from tts_erp_v2.device_agents.relay import router as streams
from tts_erp_v2.device_agents.updates import router as updates

PREFIX = "/v2/device-agents"
LIMIT = 256 * 1024


def error(status: int, code: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"detail": {"code": code}}, status_code=status, headers=headers)


class Guard:
    def __init__(self, app: ASGIApp):
        self.app = app
        self.peers = Budget(30)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def respond(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["x-request-id"] = str(uuid4())
                headers.setdefault("cache-control", "no-store")
            await send(message)

        request = Request(scope)
        if "cookie" in request.headers or any(
            k.lower() in {"token", "access_token", "authorization", "api_key", "code"}
            for k in request.query_params
        ):
            await error(401, "INVALID_CREDENTIAL")(scope, receive, respond)
            return
        if scope["path"].endswith("/enroll"):
            try:
                self.peers.check(request.client.host if request.client else "unknown")
            except HTTPException as exc:
                await error(429, "RATE_LIMITED", dict(exc.headers or {}))(
                    scope, receive, respond
                )
                return
        data = bytearray()
        while True:
            chunk = await receive()
            if chunk["type"] == "http.disconnect":
                return
            part = chunk.get("body", b"")
            if len(data) + len(part) > LIMIT:
                await error(413, "PAYLOAD_TOO_LARGE")(scope, receive, respond)
                return
            data.extend(part)
            if not chunk.get("more_body"):
                break
        sent = False

        async def buffered() -> Message:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": bytes(data), "more_body": False}

        await self.app(scope, buffered, respond)


def create_app(*, enabled: bool) -> FastAPI:
    service = FastAPI(
        openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False
    )
    if not enabled:
        return service
    service.add_middleware(Guard)
    service.state.hub = Hub()
    service.include_router(channels, prefix=PREFIX)
    service.include_router(streams, prefix=PREFIX)
    service.state.codes = Budget(10)
    service.state.nodes = Budget(180)
    service.include_router(router, prefix=PREFIX)
    service.include_router(lifecycle, prefix=PREFIX)
    service.include_router(reports, prefix=PREFIX)
    service.include_router(updates, prefix=PREFIX)
    service.include_router(configuration, prefix=PREFIX)

    @service.get(PREFIX + "/health")
    async def health(request: Request):
        await run_db(
            request,
            lambda db: db.execute(
                text("SELECT generation FROM publishing.device_routes LIMIT 0")
            ),
        )
        hub = service.state.hub
        return {
            "ready": True,
            "channels": len(hub.nodes),
            "streams": len(hub.streams),
            "gaps": len(hub.gaps),
        }

    @service.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        return error(422, "INVALID_PAYLOAD")

    @service.exception_handler(SQLAlchemyError)
    async def unavailable(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        return error(503, "TEMPORARILY_UNAVAILABLE")

    return service


app = create_app(enabled=os.getenv("TTS_ERP_DEVICE_AGENTS_ENABLED") == "1")
