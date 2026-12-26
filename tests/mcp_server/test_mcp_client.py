"""Unit tests for the tts-erp MCP HTTP client wrapper."""

from __future__ import annotations

import json

import httpx
import pytest

from tts_erp_v2.mcp_server.client import ErpClient, ErpConfigError, ErpError

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_unit]


def _client(handler, **kwargs) -> ErpClient:
    return ErpClient(
        base_url="http://erp.test/",
        api_key="TEST_key",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def test_from_env_prefers_api_key_and_defaults_base_url():
    client = ErpClient.from_env(
        {"TTS_ERP_API_KEY": "TEST_primary", "TTS_ERP_SERVICE_KEY": "TEST_fallback"}
    )
    assert client._client.base_url == httpx.URL("http://127.0.0.1:9877")
    assert client._client.headers["Authorization"] == "Bearer TEST_primary"


def test_from_env_falls_back_to_service_key():
    client = ErpClient.from_env(
        {
            "TTS_ERP_SERVICE_KEY": "TEST_service",
            "TTS_ERP_BASE_URL": "https://erp.test/tts",
        }
    )
    assert str(client._client.base_url).rstrip("/") == "https://erp.test/tts"
    assert client._client.headers["Authorization"] == "Bearer TEST_service"


def test_from_env_requires_key():
    with pytest.raises(ErpConfigError):
        ErpClient.from_env({})


@pytest.mark.asyncio
async def test_get_injects_auth_filters_empty_params_and_compacts_json():
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={"name": "测试", "n": "1187324.0000"},
            headers={"content-type": "application/json; charset=utf-8"},
        )

    client = _client(handler)
    text = await client.get("/v2/demo", {"a": 1, "empty": "", "missing": None})
    await client.aclose()

    assert seen["auth"] == "Bearer TEST_key"
    assert seen["url"] == "http://erp.test/v2/demo?a=1"
    assert "测试" in text
    assert json.loads(text) == {"name": "测试", "n": "1187324.0000"}


@pytest.mark.asyncio
async def test_get_truncates_oversized_response():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="x" * 100)

    client = _client(handler, max_chars=20)
    text = await client.get("/v2/demo")
    await client.aclose()

    assert text.startswith("x" * 20)
    assert "已截断" in text
    assert "原始 100 字符" in text


@pytest.mark.asyncio
async def test_get_truncates_oversized_json_without_reparsing(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"items": [{"value": "x" * 100}]},
            headers={"content-type": "application/json"},
        )

    def fail_json(self):
        raise AssertionError("oversized JSON must not be reparsed")

    monkeypatch.setattr(httpx.Response, "json", fail_json)
    client = _client(handler, max_chars=20)
    text = await client.get("/v2/demo")
    await client.aclose()

    assert len(text) > 20
    assert "已截断" in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "detail", "expected"),
    [
        (401, {"detail": "invalid key"}, "认证失败(401)"),
        (403, {"detail": "forbidden"}, "权限不足(403)"),
        (404, {"detail": "sales order not found"}, "sales order not found"),
        (422, {"detail": [{"loc": ["query", "limit"], "msg": "bad"}]}, "limit"),
    ],
)
async def test_get_maps_error_responses(status, detail, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=detail)

    client = _client(handler)
    with pytest.raises(ErpError) as info:
        await client.get("/v2/demo")
    await client.aclose()

    assert info.value.status_code == status
    assert expected in str(info.value)


@pytest.mark.asyncio
async def test_get_maps_transport_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = _client(handler)
    with pytest.raises(ErpError) as info:
        await client.get("/v2/demo")
    await client.aclose()

    assert info.value.status_code == 0
    assert "无法连接 tts-erp API" in str(info.value)


@pytest.mark.asyncio
async def test_get_returns_plain_text_for_non_json():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text="# context", headers={"content-type": "text/markdown"}
        )

    client = _client(handler)
    text = await client.get("/v2/llm-context")
    await client.aclose()

    assert text == "# context"
