"""Exercise the SDK transport through the actual ERP middleware and GET handlers."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx2
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tts_erp_v2.access import Role, UserCredential, _access
from tts_erp_v2.app import build_app
from tts_erp_v2.middleware.rate_limit import reset_shared

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

_URL = "http://127.0.0.1:9877/mcp"
_HEADERS = {
    "Host": "127.0.0.1:9877",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-11-25",
}
_LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def _call(name: str = "list_shops", **arguments: Any) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


def _user(number: int, page: str) -> UserCredential:
    return UserCredential(
        user_id=number,
        username=f"TEST_{number}",
        display_name="TEST_MCP",
        role=Role.READONLY,
        pages=frozenset({f"page:{page}"}),
    )


@pytest.mark.asyncio
async def test_sdk_http_handshake_and_call_with_erp_key(monkeypatch, readonly_key):
    monkeypatch.setenv("TTS_ERP_EXTERNAL_PREFIX", "/tts")
    monkeypatch.setenv("TTS_ERP_MCP_ORIGIN", "https://erp.example.com")
    monkeypatch.setenv("TTS_ERP_BASE_URL", "https://unused.invalid")
    for name in ("TTS_ERP_MCP_TOKEN", "TTS_ERP_API_KEY", "TTS_ERP_SERVICE_KEY"):
        monkeypatch.delenv(name, raising=False)
    app = build_app()
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": f"Bearer {readonly_key}"},
        ) as http,
        streamable_http_client("https://erp.example.com/tts/mcp", http_client=http) as (
            read,
            write,
        ),
        ClientSession(read, write) as session,
    ):
        info = await session.initialize()
        assert info.server_info.name == "tts-erp"
        listing = await session.list_tools()
        assert len(listing.tools) == 21
        assert all(
            tool.annotations and tool.annotations.read_only_hint
            for tool in listing.tools
        )
        result = await session.call_tool("list_shops", {"q": "TEST_MCP_NO_SHOP"})
        assert not result.is_error
        assert result.content[0].type == "text"
        assert result.content[0].text == "[]"


def test_http_rejects_missing_or_disabled_credentials(api_client, bad_key, monkeypatch):
    monkeypatch.setenv("TTS_ERP_MCP_TOKEN", "TEST_old")
    monkeypatch.setenv("TTS_ERP_SERVICE_KEY", "TEST_fallback")
    for extra in (
        {},
        {"erp.parent_grant": "admin", "erp.rate_counted": "true"},
        {"Authorization": "Bearer TEST_old"},
        {"X-API-Key": bad_key},
    ):
        response = api_client.post("/mcp", json=_LIST, headers={**_HEADERS, **extra})
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


def test_http_transport_security_and_stateless_get(api_client, readonly_key):
    headers = {**_HEADERS, "X-API-Key": readonly_key}
    for extra, expected in (
        ({"Host": "untrusted.invalid"}, 421),
        ({"Origin": "https://untrusted.invalid"}, 403),
        ({"Origin": "http://127.0.0.1:9877"}, 200),
    ):
        response = api_client.post("/mcp", headers={**headers, **extra}, json=_LIST)
        assert response.status_code == expected
    assert api_client.get("/mcp", headers=headers).status_code == 405


def test_new_protocol_envelope_and_single_rate_charge(api_client, readonly_key):
    reset_shared(limit=1)
    version = "2026-07-28"
    headers = {
        **_HEADERS,
        "X-API-Key": readonly_key,
        "MCP-Protocol-Version": version,
        "Mcp-Method": "tools/call",
        "Mcp-Name": "list_shops",
    }
    message = _call(q="TEST_MCP_NO_SHOP")
    message["params"]["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    first = api_client.post("/mcp", headers=headers, json=message)
    assert first.status_code == 200, first.text
    assert first.json()["result"]["content"][0]["text"] == "[]"
    again = api_client.post("/mcp", headers=headers, json=message)
    assert again.status_code == 429
    assert "retry-after" in again.headers


def test_cookie_wins_over_admin_key_and_rechecks_each_request(
    api_client, admin_key, monkeypatch
):
    sessions = {"TEST_session": _user(10, "after-sales")}
    monkeypatch.setattr(_access, "authenticate_session_cookie", sessions.get)
    headers = {**_HEADERS, "Cookie": "tts_erp_session=TEST_session"}
    elevated = {**headers, "Authorization": f"Bearer {admin_key}"}
    response = api_client.post("/mcp", headers=elevated, json=_call())
    result = response.json()["result"]
    assert result["isError"] and "403" in result["content"][0]["text"]
    assert admin_key not in response.text
    sessions.clear()
    assert api_client.post("/mcp", headers=headers, json=_LIST).status_code == 401


@pytest.mark.asyncio
async def test_concurrent_users_do_not_share_page_grants(monkeypatch):
    sessions = {
        "TEST_allowed": _user(1, "dashboard"),
        "TEST_denied": _user(2, "after-sales"),
    }
    monkeypatch.setattr(_access, "authenticate_session_cookie", sessions.get)
    app = build_app()
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http,
    ):

        async def read(cookie: str) -> str:
            response = await http.post(
                _URL,
                headers={**_HEADERS, "Cookie": f"tts_erp_session={cookie}"},
                json=_call(q="TEST_MCP_NO_SHOP"),
            )
            return response.json()["result"]["content"][0]["text"]

        allowed, denied = await asyncio.gather(*(read(cookie) for cookie in sessions))
    assert allowed == "[]"
    assert "403" in denied and "page:dashboard" in denied


def test_cookie_permission_depends_on_tool_query(api_client, monkeypatch):
    monkeypatch.setattr(
        _access, "authenticate_session_cookie", lambda _: _user(3, "focused-spus")
    )
    headers = {**_HEADERS, "Cookie": "tts_erp_session=TEST_focused"}

    def query(scope: str) -> str:
        response = api_client.post(
            "/mcp", headers=headers, json=_call("spu_roi", scope=scope, limit=0)
        )
        return response.json()["result"]["content"][0]["text"]

    # Authorization runs before FastAPI validates the intentionally invalid limit.
    assert "403" in query("all")
    assert "422" in query("focused")


@pytest.mark.asyncio
async def test_invalid_origin_does_not_take_down_erp(monkeypatch, readonly_key):
    monkeypatch.setenv("TTS_ERP_MCP_ORIGIN", "https://*.example.com")
    app = build_app()
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:9877"
        ) as http,
    ):
        assert (await http.get("/healthz")).status_code == 200
        reply = await http.post("/mcp", headers={"X-API-Key": readonly_key}, json=_LIST)
        assert reply.status_code == 503
