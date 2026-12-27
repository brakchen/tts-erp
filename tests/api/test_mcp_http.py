"""Exercise the SDK transport through the actual ERP middleware and GET handlers."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop
from tts_erp_v2.access import Role, UserCredential, _access
from tts_erp_v2.accounts import service
from tts_erp_v2.app import build_app
from tts_erp_v2.db.models import ChannelAccount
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
        assert len(listing.tools) == 22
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


def _login(client, user) -> None:
    # Use the same host for the browser cookie and the SDK transport checks.
    client.base_url = _URL.removesuffix("/mcp")
    response = client.post(
        "/v2/auth/login", json={"username": user.username, "password": user.password}
    )
    assert response.status_code == 200
    assert client.get("/v2/auth/me").json()["username"] == user.username


def _tool_result(client, name: str, **arguments: Any) -> dict:
    response = client.post("/mcp", headers=_HEADERS, json=_call(name, **arguments))
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _matching_get(
    client, path: str, tool: str, *, params=None, **arguments: Any
) -> dict:
    response = client.get(path, params=params)
    assert response.status_code == 200
    result = _tool_result(client, tool, **arguments)
    assert not result.get("isError")
    body = json.loads(result["content"][0]["text"])
    assert body == response.json()
    return body


def _catalog_item(client, schema: str, table: str) -> dict | None:
    params = {"schema": schema, "q": table, "limit": 1, "offset": 0}
    catalog = _matching_get(
        client, "/v2/db/tables", "list_database_tables", params=params, **params
    )
    if not catalog["items"]:
        assert catalog["total"] == 0
        return None
    [item] = catalog["items"]
    assert (item["schema"], item["table"]) == (schema, table)
    return item


def _query_rows(client, schema: str, table: str, **filters: str) -> dict:
    return _matching_get(
        client,
        f"/v2/db/query/{schema}/{table}",
        "query_database_table",
        params=filters,
        schema=schema,
        table=table,
        filters=filters,
        include_total=True,
    )


def _assert_table_hidden(client, schema: str, table: str) -> None:
    assert _catalog_item(client, schema, table) is None
    for route, tool in (
        ("tables", "describe_database_table"),
        ("query", "query_database_table"),
    ):
        assert client.get(f"/v2/db/{route}/{schema}/{table}").status_code == 404
        result = _tool_result(client, tool, schema=schema, table=table)
        assert result["isError"] and "404" in result["content"][0]["text"]


def test_viewer_table_access_and_role_removal_in_same_session(
    api_client, ua_user_factory, db_engine
):
    viewer = ua_user_factory("TEST_ua_mcp_viewer", roles=("viewer",))
    _login(api_client, viewer)
    filters = {"account_name": "TEST_MCP_SHOPS"}
    with Session(db_engine) as db:
        shop = ChannelAccount(platform="tiktok", shop_id="TEST_MCP_ACTIVE", **filters)
        db.add(shop)
        db.add(ChannelAccount(platform="tiktok", shop_id="TEST_MCP_PENDING", **filters))
        db.flush()
        authorize_test_shop(db, shop.id, shop.shop_id)
        db.commit()

    item = _catalog_item(api_client, "commerce", "shops")
    assert item is not None
    assert "columns" not in item
    detail = _matching_get(
        api_client,
        "/v2/db/tables/commerce/shops",
        "describe_database_table",
        schema="commerce",
        table="shops",
    )
    columns = {col["name"] for col in detail["columns"]}
    assert len(columns) == item["column_count"]
    assert "shop_id" in columns
    assert columns.isdisjoint({"credential_id", "plugin_metadata"})

    business_path = "/v2/commerce/channel-accounts?q=TEST_MCP"
    business = api_client.get(business_path)
    assert business.status_code == 200
    assert [row["shop_id"] for row in business.json()] == ["TEST_MCP_ACTIVE"]
    rows = _query_rows(api_client, "commerce", "shops", **filters)
    assert rows["total"] == 1
    assert [row["shop_id"] for row in rows["items"]] == ["TEST_MCP_ACTIVE"]
    assert set(rows["items"][0]) == columns

    # Role changes leave the session valid. Warm metadata must not retain access.
    with Session(db_engine) as db:
        service.set_user_roles(db, user_id=viewer.user_id, roles=[])
    me = api_client.get("/v2/auth/me").json()
    assert me["authenticated"] and me["pages"] == []
    assert api_client.get(business_path).status_code == 403
    _assert_table_hidden(api_client, "commerce", "shops")


def test_admin_catalog_does_not_expose_unmapped_tables_to_viewer(
    api_client, ua_user_factory
):
    admin = ua_user_factory("TEST_ua_mcp_admin", roles=("admin",))
    _login(api_client, admin)
    first = _matching_get(
        api_client, "/v2/db/tables", "list_database_tables", params={"limit": 50}
    )
    assert first["limit"] == len(first["items"]) == first["next_offset"] == 50
    assert all("columns" not in item for item in first["items"])
    assert _catalog_item(api_client, "security", "roles") is not None
    rows = _query_rows(api_client, "security", "roles", code="viewer")
    assert [row["code"] for row in rows["items"]] == ["viewer"]

    assert api_client.post("/v2/auth/logout").status_code == 204
    viewer = ua_user_factory("TEST_ua_mcp_viewer", roles=("viewer",))
    _login(api_client, viewer)
    _assert_table_hidden(api_client, "security", "roles")


def test_custom_admin_tier_does_not_grant_builtin_admin_table_access(
    api_client, ua_role_factory, ua_user_factory
):
    role = ua_role_factory(
        "TEST_ua_mcp_custom", api_tier="admin", permissions=("page:dashboard",)
    )
    user = ua_user_factory("TEST_ua_mcp_custom", roles=(role,))
    _login(api_client, user)
    assert api_client.get("/v2/auth/me").json()["role"] == "admin"
    assert _catalog_item(api_client, "commerce", "shops") is not None
    _assert_table_hidden(api_client, "security", "roles")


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
