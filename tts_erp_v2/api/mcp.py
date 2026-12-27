"""Stateless Streamable HTTP inside the ERP application."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from tts_erp_v2.access import AccessGrant

if TYPE_CHECKING:
    from mcp.server.transport_security import TransportSecuritySettings

_caller: ContextVar[AccessGrant] = ContextVar("mcp_caller")


def _transport_security() -> TransportSecuritySettings:
    from mcp.server.transport_security import TransportSecuritySettings

    origin = os.environ.get(
        "TTS_ERP_MCP_ORIGIN", "https://chen.daqiangplatform.com"
    ).rstrip("/")
    public = urlsplit(origin)
    if (
        public.scheme != "https"
        or not public.hostname
        or public.username is not None
        or public.path
        or public.query
        or public.fragment
        or "*" in public.netloc
    ):
        raise ValueError("TTS_ERP_MCP_ORIGIN must be an HTTPS origin without a path")
    local = ["127.0.0.1", "localhost", "[::1]"]
    loopback = local + [f"{host}:*" for host in local]
    return TransportSecuritySettings(
        allowed_hosts=[public.netloc, *loopback],
        allowed_origins=[origin, *(f"http://{host}" for host in loopback)],
    )


class _LocalReader:
    """Execute one GET against this ERP instance, with no outbound credentials."""

    def __init__(self, app: FastAPI) -> None:
        self.app = app

    async def get(self, path: str, params: Mapping[str, Any] | None = None) -> str:
        from tts_erp_v2.mcp_server.client import get_text

        grant = _caller.get()

        async def dispatch(scope: Scope, receive: Receive, send: Send) -> None:
            if scope["method"] != "GET" or not scope["path"].startswith("/v2/"):
                await JSONResponse(
                    {"detail": "MCP 仅允许查询 ERP v2 接口"}, status_code=403
                )(scope, receive, send)
                return
            scope["erp.parent_grant"] = grant
            await self.app(scope, receive, send)

        # No network, cookie jar sharing, env URL or service key fallback.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=dispatch, raise_app_exceptions=False),
            base_url="http://erp.internal",
            headers={"Accept": "application/json, text/markdown;q=0.9"},
        ) as client:
            return await get_text(client, path, params)


@asynccontextmanager
async def mcp_lifespan(app: FastAPI) -> AsyncIterator[None]:
    # The deployed ERP environment can predate the stand-alone MCP package.
    # A missing/incompatible SDK must not take unrelated API routes offline.
    try:
        from tts_erp_v2.mcp_server.server import create_server

        security = _transport_security()
    except (ImportError, ValueError):
        logging.getLogger(__name__).exception(
            "MCP unavailable, check SDK and public origin"
        )
        yield
        return

    # Each SDK manager can only run once, even when the same app is restarted.
    server = create_server(_LocalReader(app))
    server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=security,
    )
    async with server.session_manager.run():
        app.state.mcp = server.session_manager
        try:
            yield
        finally:
            del app.state.mcp


class McpEndpoint:
    """An exact ASGI route behind the normal ERP auth and rate limiter."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        manager = getattr(scope["app"].state, "mcp", None)
        if manager is None:
            await JSONResponse({"detail": "MCP unavailable"}, status_code=503)(
                scope, receive, send
            )
            return
        token = _caller.set(scope["access_grant"])
        try:
            await manager.handle_request(scope, receive, send)
        finally:
            _caller.reset(token)
