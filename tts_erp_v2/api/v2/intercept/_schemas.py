"""拦截配置与拦截请求同步接口的 pydantic 模型。"""


from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# ─── Pydantic Models ─────────────────────────────────────────────────


class InterceptConfigIn(BaseModel):
    """创建/更新配置的请求体"""

    domain: str = Field(min_length=1, max_length=255)
    endpoint: str = Field(min_length=1, max_length=512)
    mode: str = Field(
        default="whitelist",
        pattern=r"^(whitelist|blacklist)$",
        description="whitelist = 记录匹配请求; blacklist = 完全跳过",
    )
    capture_headers: bool = True
    capture_body: bool = True
    description: str | None = None
    tags: list[str] = []
    enabled: bool = True


class InterceptConfigToggle(BaseModel):
    """启停用配置的请求体"""

    enabled: bool


class InterceptConfigBatch(BaseModel):
    """批量操作的请求体"""

    action: str = Field(pattern=r"^(enable|disable|delete)$")
    ids: list[int] = Field(min_length=1)


class InterceptConfigImport(BaseModel):
    """批量导入的请求体"""

    configs: list[InterceptConfigIn] = Field(min_length=1)


class SessionIn(BaseModel):
    """会话信息"""

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(
        min_length=1,
        max_length=128,
        alias="sessionId",
    )
    tab_id: int | None = Field(None, alias="tabId")
    tab_url: str | None = Field(None, alias="tabUrl")
    started_at: datetime = Field(alias="startedAt")


class InterceptedRequestIn(BaseModel):
    """拦截的请求记录"""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=128, alias="requestId")
    trace_id: str | None = Field(None, alias="traceId")
    session_id: str = Field(min_length=1, max_length=128, alias="sessionId")
    method: str = Field(min_length=1, max_length=16)
    url: str = Field(min_length=1)
    endpoint_path: str = Field(min_length=1, max_length=512, alias="endpointPath")
    endpoint_host: str = Field(min_length=1, max_length=255, alias="endpointHost")
    is_whitelisted: bool = Field(alias="isWhitelisted")
    matched_config_id: int | None = Field(None, alias="matchedConfigId")
    request_headers: dict[str, Any] | None = Field(None, alias="requestHeaders")
    request_body: Any | None = Field(None, alias="requestBody")
    response_status: int | None = Field(None, alias="responseStatus")
    response_status_text: str | None = Field(None, alias="responseStatusText")
    response_headers: dict[str, Any] | None = Field(None, alias="responseHeaders")
    response_body: Any | None = Field(None, alias="responseBody")
    duration_ms: int | None = Field(None, alias="durationMs")
    error_type: str | None = Field(None, alias="errorType")
    error_message: str | None = Field(None, alias="errorMessage")
    seller_id: str | None = Field(None, alias="sellerId")
    advertiser_id: str | None = Field(None, alias="advertiserId")
    business_context: dict[str, Any] | None = Field(None, alias="businessContext")
    pagination: dict[str, Any] | None = Field(None, alias="pagination")
    captured_at: datetime = Field(alias="capturedAt")


class InterceptScope(BaseModel):
    """同步协议 scope（wire 字段统一使用 camelCase）。"""

    model_config = ConfigDict(extra="forbid")

    seller_id: str | None = Field(None, alias="sellerId")
    advertiser_id: str | None = Field(None, alias="advertiserId")


class InterceptSyncRequest(BaseModel):
    """数据同步请求"""

    model_config = ConfigDict(extra="forbid")

    protocol_version: int = Field(alias="protocolVersion")
    request_id: str | None = Field(None, alias="requestId")
    scope: InterceptScope
    session: SessionIn
    requests: list[InterceptedRequestIn]
