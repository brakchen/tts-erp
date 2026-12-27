"""Thin HTTP client for the tts-erp v2 API used by the MCP tools.

The MCP server never talks to PostgreSQL directly: every tool call goes
through the existing authenticated v2 HTTP endpoints so role checks,
rate limits, and access policy keep a single owner.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Protocol

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:9877"
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_RESPONSE_CHARS = 50_000


class ErpConfigError(RuntimeError):
    """Raised when required MCP server configuration is missing."""


class ErpError(RuntimeError):
    """Raised when the tts-erp API is unreachable or returns an error status."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def _error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict) and "detail" in payload:
        detail = payload["detail"]
        if isinstance(detail, str):
            return detail
        return json.dumps(detail, ensure_ascii=False)
    text = response.text.strip()
    return text[:500] if text else response.reason_phrase


def _format_error(response: httpx.Response) -> str:
    detail = _error_detail(response)
    status = response.status_code
    if status == 401:
        return f"认证失败(401)：请检查 ERP 登录状态或 API Key。detail={detail}"
    if status == 403:
        return f"权限不足(403)：当前身份无权访问该接口。detail={detail}"
    return f"tts-erp API 返回 {status}: {detail}"


class ErpReader(Protocol):
    async def get(self, path: str, params: Mapping[str, Any] | None = None) -> str: ...


async def get_text(
    http: httpx.AsyncClient,
    path: str,
    params: Mapping[str, Any] | None,
    max_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> str:
    filtered = {
        key: value
        for key, value in (params or {}).items()
        if value is not None and value != ""
    }
    try:
        response = await http.get(path, params=filtered)
    except httpx.HTTPError as exc:
        raise ErpError(
            0, f"无法连接 tts-erp API ({type(exc).__name__}): {exc}"
        ) from exc
    if not response.is_success:
        raise ErpError(response.status_code, _format_error(response))
    text = response.text
    content_type = response.headers.get("content-type", "")
    if "json" in content_type and len(text) <= max_chars:
        try:
            text = json.dumps(
                response.json(), ensure_ascii=False, separators=(",", ":")
            )
        except ValueError:
            pass
    if len(text) <= max_chars:
        return text
    return (
        text[:max_chars]
        + f"\n...[响应过长已截断：原始 {len(text)} 字符，上限 {max_chars}]"
    )


class ErpClient:
    """Authenticated GET-only client bound to one tts-erp base URL."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        key = api_key.strip()
        if not key:
            raise ErpConfigError("TTS_ERP_API_KEY 未配置")
        self.max_chars = max_chars
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {key}",
                "Accept": "application/json, text/markdown;q=0.9",
            },
            timeout=timeout,
            transport=transport,
        )

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> ErpClient:
        base_url = (env.get("TTS_ERP_BASE_URL") or DEFAULT_BASE_URL).strip()
        api_key = (
            env.get("TTS_ERP_API_KEY") or env.get("TTS_ERP_SERVICE_KEY") or ""
        ).strip()
        if not api_key:
            raise ErpConfigError(
                "缺少 API Key：请设置环境变量 TTS_ERP_API_KEY（或 TTS_ERP_SERVICE_KEY）"
            )
        return cls(base_url=base_url, api_key=api_key, transport=transport)

    async def get(self, path: str, params: Mapping[str, Any] | None = None) -> str:
        return await get_text(self._client, path, params, self.max_chars)

    async def aclose(self) -> None:
        await self._client.aclose()
