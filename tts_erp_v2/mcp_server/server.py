"""MCPServer assembly and optional HTTP transport auth gate."""

from __future__ import annotations

import hmac
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from tts_erp_v2.mcp_server.client import ErpClient
from tts_erp_v2.mcp_server.tools import build_tools

INSTRUCTIONS = (
    "tts-erp 只读数据助手。需要理解系统口径或表结构时先调用 get_llm_context；"
    "查询通常先用 list_shops 解析内部 shop_pk。金额为后端返回的字符串，"
    "不要在本地重算财务公式。当前服务只暴露只读查询工具。"
)


def create_server(client: ErpClient, *, name: str = "tts-erp") -> MCPServer:
    """Create the MCP server with all read-only ERP tools registered."""
    server = MCPServer(name=name, instructions=INSTRUCTIONS, log_level="WARNING")
    for tool in build_tools(client):
        server.add_tool(tool)
    return server


class BearerTokenMiddleware:
    """Require ``Authorization: Bearer <token>`` for the streamable HTTP transport."""

    def __init__(self, app: Any, token: str) -> None:
        if not token:
            raise ValueError("BearerTokenMiddleware requires a non-empty token")
        self.app = app
        self._token = token

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        provided = ""
        for key, value in scope.get("headers") or []:
            if key.lower() == b"authorization":
                scheme, _, token = value.decode("latin-1").partition(" ")
                if scheme.lower() == "bearer":
                    provided = token.strip()
                break
        if not provided or not hmac.compare_digest(provided, self._token):
            from starlette.responses import JSONResponse

            response = JSONResponse(
                {"detail": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_http_app(
    server: MCPServer,
    *,
    token: str,
    host: str = "127.0.0.1",
) -> Any:
    """Build the streamable HTTP ASGI app wrapped with a Bearer token gate.

    Stateless JSON responses keep the endpoint friendly to reverse proxies
    (no session affinity or long-lived SSE buffering required). Request
    authorization comes from the Bearer gate, so the SDK's localhost-only
    DNS-rebinding filter is disabled.
    """
    app = server.streamable_http_app(
        host=host,
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    return BearerTokenMiddleware(app, token)
