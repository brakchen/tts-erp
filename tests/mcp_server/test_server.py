"""Unit and stdio-handshake tests for the tts-erp MCP server."""

from __future__ import annotations

import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.mcpserver.exceptions import ToolError
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from tts_erp_v2.mcp_server.__main__ import main
from tts_erp_v2.mcp_server.client import ErpClient
from tts_erp_v2.mcp_server.server import (
    BearerTokenMiddleware,
    create_server,
)
from tts_erp_v2.mcp_server.tools import build_tools

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_unit]

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _client(handler) -> ErpClient:
    return ErpClient(
        base_url="http://erp.test",
        api_key="TEST_key",
        transport=httpx.MockTransport(handler),
    )


def _tools(client: ErpClient) -> dict[str, Callable[..., Awaitable[str]]]:
    return {tool.__name__: tool for tool in build_tools(client)}


@pytest.mark.asyncio
async def test_tools_map_to_expected_v2_endpoints_and_params():
    captured: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json={"ok": True})

    client = _client(handler)
    tools = _tools(client)

    assert await tools["get_llm_context"](output_format="json") == '{"ok":true}'
    await tools["list_shops"](platform="tiktok", q="TEST_shop")
    await tools["spu_roi"](
        scope="all",
        w_start="2026-12-01",
        w_end="2026-12-15",
        profit_basis="model",
        limit=20,
    )
    await tools["business_cockpit"](shop_pk=314, start_date="2026-12-01")
    await tools["ad_daily"](seller_id="TEST_seller", day_from="2026-12-01", limit=10)
    await tools["ad_daily_options"]()
    await tools["list_orders"](shop_pk=314, status="AWAITING_SHIPMENT")
    await tools["get_order"](order_pk=11)
    await tools["get_order_lines"](order_pk=11)
    await tools["list_products"](
        shop_pk=314, missing_purchase_cost=True, sort="unit_cost"
    )
    await tools["get_product"](spu_pk=22)
    await tools["get_product_variants"](spu_pk=22)
    await tools["missing_cost_products"](shop_pk=314)
    await tools["list_purchase_prices"](q="TEST_sku")
    await tools["focused_spus"](shop_pk=314)
    await tools["after_sales_cases"](
        shop_pk=314,
        case_type="refund",
        handled=False,
        order_id_search="TEST_order",
    )
    await tools["sync_status"]()
    await tools["sync_freshness_overview"]()
    await tools["sync_freshness"](shop_pk=314)
    await tools["list_database_tables"]()
    await tools["query_database_table"](
        schema="public",
        table="sales_orders",
        filters={
            "shop_pk": "314",
            "status": "TEST_status",
            "limit": "999",
            "order": "desc",
            "include_total": "true",
            "cursor": "ignored",
        },
        order_by="created_at",
        limit=10,
        offset=5,
    )
    await client.aclose()

    paths = [path for path, _ in captured]
    assert paths == [
        "/v2/llm-context",
        "/v2/commerce/channel-accounts",
        "/v2/analytics/spu-roi",
        "/v2/bi/cockpit",
        "/v2/reporting/ad-daily",
        "/v2/reporting/ad-daily/options",
        "/v2/commerce/sales-orders",
        "/v2/commerce/sales-orders/11",
        "/v2/commerce/sales-orders/11/lines",
        "/v2/commerce/channel-products",
        "/v2/commerce/channel-products/22",
        "/v2/commerce/channel-products/22/variants",
        "/v2/reporting/missing-cost-products",
        "/v2/reporting/purchase-prices",
        "/v2/reporting/focused-spus/314",
        "/v2/after-sales/cases",
        "/v2/sync/status",
        "/v2/sync/freshness-overview",
        "/v2/sync/freshness",
        "/v2/db/tables",
        "/v2/db/query/public/sales_orders",
    ]
    by_path = {path: params for path, params in captured}
    assert by_path["/v2/llm-context"] == {"format": "json"}
    assert by_path["/v2/commerce/channel-accounts"] == {
        "platform": "tiktok",
        "q": "TEST_shop",
        "limit": "100",
        "offset": "0",
    }
    assert by_path["/v2/analytics/spu-roi"] == {
        "scope": "all",
        "w_start": "2026-12-01",
        "w_end": "2026-12-15",
        "report_version": "2",
        "profit_basis": "model",
        "limit": "20",
        "offset": "0",
    }
    assert by_path["/v2/commerce/channel-products"] == {
        "shop_pk": "314",
        "missing_purchase_cost": "true",
        "sort": "unit_cost",
        "limit": "100",
        "offset": "0",
    }
    assert by_path["/v2/after-sales/cases"] == {
        "shopPk": "314",
        "caseType": "refund",
        "handled": "false",
        "orderIdSearch": "TEST_order",
        "limit": "50",
        "offset": "0",
    }
    assert by_path["/v2/db/tables"] == {}
    assert by_path["/v2/db/query/public/sales_orders"] == {
        "shop_pk": "314",
        "status": "TEST_status",
        "order_by": "created_at",
        "order": "asc",
        "limit": "10",
        "offset": "5",
        "include_total": "false",
    }


@pytest.mark.asyncio
async def test_query_database_table_forwards_cursor_and_total_option():
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(dict(request.url.params))
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    client = _client(handler)
    tools = _tools(client)
    await tools["query_database_table"](
        schema="integration",
        table="sync_jobs",
        cursor="TEST_cursor",
        include_total=True,
    )
    await client.aclose()

    assert captured["cursor"] == "TEST_cursor"
    assert captured["include_total"] == "true"
    assert captured["offset"] == "0"


@pytest.mark.asyncio
async def test_server_exposes_tool_schemas_without_sensitive_defaults():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    client = _client(handler)
    server = create_server(client)
    tools = await server.list_tools()
    await client.aclose()

    names = {tool.name for tool in tools}
    assert {"get_llm_context", "list_shops", "spu_roi", "business_cockpit"} <= names
    assert {"list_database_tables", "query_database_table"} <= names
    assert len(tools) == 21
    spu_tool = next(tool for tool in tools if tool.name == "spu_roi")
    assert spu_tool.description and "shop_pk" in spu_tool.description
    assert "shop_pk" in spu_tool.input_schema["properties"]
    assert "TEST_key" not in str(spu_tool.input_schema)


@pytest.mark.asyncio
async def test_tool_surfaces_api_error_as_tool_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"detail": "forbidden"})

    client = _client(handler)
    server = create_server(client)
    with pytest.raises(ToolError) as info:
        await server.call_tool("list_shops", {})
    await client.aclose()

    assert "403" in str(info.value)
    assert "forbidden" in str(info.value)


@pytest.mark.asyncio
async def test_bearer_middleware_rejects_missing_or_wrong_token():
    async def ok(request):
        return PlainTextResponse("ok")

    gated = BearerTokenMiddleware(
        Starlette(routes=[Route("/mcp", ok, methods=["POST"])]),
        token="TEST_mcp_token",
    )
    async with httpx.AsyncClient(
        base_url="http://mcp.test", transport=httpx.ASGITransport(app=gated)
    ) as http:
        missing = await http.post("/mcp")
        wrong = await http.post("/mcp", headers={"Authorization": "Bearer nope"})
        allowed = await http.post(
            "/mcp", headers={"Authorization": "Bearer TEST_mcp_token"}
        )

    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert wrong.status_code == 401
    assert allowed.status_code == 200
    assert allowed.text == "ok"


def test_main_requires_api_key(monkeypatch):
    monkeypatch.delenv("TTS_ERP_API_KEY", raising=False)
    monkeypatch.delenv("TTS_ERP_SERVICE_KEY", raising=False)
    assert main([]) == 2


def test_http_mode_requires_mcp_token(monkeypatch):
    monkeypatch.setenv("TTS_ERP_API_KEY", "TEST_key")
    monkeypatch.delenv("TTS_ERP_MCP_TOKEN", raising=False)
    assert main(["--transport", "streamable-http"]) == 2


def test_http_mode_allows_external_bind_with_token(monkeypatch):
    import uvicorn

    monkeypatch.setenv("TTS_ERP_API_KEY", "TEST_key")
    monkeypatch.setenv("TTS_ERP_MCP_TOKEN", "TEST_mcp_token")
    called: dict[str, object] = {}

    def fake_run(app, **kwargs):
        called.update(kwargs)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    assert (
        main(["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9999"])
        == 0
    )
    assert called == {"host": "0.0.0.0", "port": 9999, "log_level": "warning"}


@pytest.mark.asyncio
async def test_stdio_handshake_lists_tools():
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "tts_erp_v2.mcp_server"],
        cwd=str(PROJECT_ROOT),
        env={"TTS_ERP_API_KEY": "TEST_dummy"},
    )
    async with (
        stdio_client(params) as (read, write),
        ClientSession(read, write) as session,
    ):
        init = await session.initialize()
        listed = await session.list_tools()

    assert init.server_info is not None
    assert init.server_info.name == "tts-erp"
    assert len(listed.tools) == 21
    assert "get_llm_context" in {tool.name for tool in listed.tools}
    assert {"list_database_tables", "query_database_table"} <= {
        tool.name for tool in listed.tools
    }
