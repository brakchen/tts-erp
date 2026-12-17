"""请求体与作用域 pydantic 模型（dump / today-run / lease / plugin-logs）及原始 body 依赖。"""


from __future__ import annotations


from datetime import date, datetime
from typing import Any, Literal

from fastapi import Request
from pydantic import AliasChoices, BaseModel, Field, field_validator



# ═════════════════════════════════════════════════════════════════════
# SPU 实际 ROI 看板（D6/D7/D8，2026-09-07）
# ═════════════════════════════════════════════════════════════════════

from tts_erp_v2.analytics.cockpit import router as cockpit_router  # noqa: F401 — re-export
from tts_erp_v2.analytics.spu_roi import roi_router  # noqa: F401 — re-export


from ._protocol import PROTOCOL_VERSION


# ─── Models ───────────────────────────────────────────────────────────


class ScopeIn(BaseModel):
    sellerId: str = Field(min_length=1, max_length=128)
    advertiserId: str = Field(min_length=1, max_length=128)
    shopName: str | None = None


class DumpBodyIn(BaseModel):
    """dump 协议 body 里的 dump object 字段（v4 结构化 rows）。"""

    endpoint: str = Field(min_length=1, max_length=512)
    method: str = Field(min_length=1, max_length=16)
    day: date | None = None
    kind: str | None = Field(default=None, max_length=16)
    campaignId: str | None = Field(default=None, min_length=1, max_length=128)
    snapshotId: str | None = Field(default=None, min_length=1, max_length=128)
    page: int | None = Field(default=None, ge=1, strict=True)
    pageCount: int | None = Field(default=None, ge=0, strict=True)
    chunkIndex: int | None = Field(default=None, ge=1, strict=True)
    chunkCount: int | None = Field(default=None, ge=1, strict=True)
    rows: list[dict[str, Any]] | None = None
    request: dict[str, Any]
    response: dict[str, Any]
    # 统一命名 createdAt（2026-09-10 用户拍板）。capturedAt 仅作旧插件兼容别名，
    # 插件 wire 字段 / 文档 / 测试一律用 createdAt。
    createdAt: datetime = Field(
        validation_alias=AliasChoices("createdAt", "capturedAt"),
    )
    source: str = Field(default="tiktok-shop-data-sync", min_length=1, max_length=64)
    schemaVersion: int = Field(default=1, ge=1)

    @field_validator("createdAt")
    @classmethod
    def _created_at_must_be_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError(
                "createdAt must include a timezone (use ISO-8601 with 'Z' or '+00:00')"
            )
        return v


class DumpRequest(BaseModel):
    """dump 协议顶层 envelope。"""

    protocolVersion: int = Field(default=PROTOCOL_VERSION)
    requestId: str | None = Field(default=None, min_length=1, max_length=128)
    scope: ScopeIn
    dump: DumpBodyIn


# ─── 依赖：原始 body ────────────────────────────────────────────────


async def _raw_body(request: Request) -> bytes:
    """读原始请求体（async 依赖）。"""
    return await request.body()


class TodayRunStartIn(BaseModel):
    snapshotId: str = Field(min_length=1, max_length=128)
    endpoint: str = Field(min_length=1, max_length=512)
    day: date
    observedAt: datetime
    listedCampaignCount: int = Field(ge=0, strict=True)
    selectedCampaignIds: list[str] = Field(max_length=10000)

    @field_validator("observedAt")
    @classmethod
    def _observed_at_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("observedAt must include a timezone")
        return value


class TodayRunStartRequest(BaseModel):
    protocolVersion: int = Field(default=PROTOCOL_VERSION)
    requestId: str | None = Field(default=None, min_length=1, max_length=128)
    scope: ScopeIn
    run: TodayRunStartIn


class TodayRunCompleteIn(BaseModel):
    observedAt: datetime

    @field_validator("observedAt")
    @classmethod
    def _observed_at_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("observedAt must include a timezone")
        return value


class TodayRunCompleteRequest(BaseModel):
    protocolVersion: int = Field(default=PROTOCOL_VERSION)
    requestId: str | None = Field(default=None, min_length=1, max_length=128)
    scope: ScopeIn
    run: TodayRunCompleteIn


class LeaseRequest(BaseModel):
    scope: ScopeIn
    action: Literal["acquire", "renew", "release", "discovery"]


class PluginLogEntryIn(BaseModel):
    level: str = Field(default="info", max_length=16)
    message: str = Field(min_length=1, max_length=10000)
    context: dict[str, Any] | None = None
    occurredAt: datetime

    @field_validator("level")
    @classmethod
    def _level_must_be_valid(cls, v: str) -> str:
        if v not in ("info", "warn", "error"):
            raise ValueError(f"level must be one of info/warn/error, got {v!r}")
        return v

    @field_validator("occurredAt")
    @classmethod
    def _occurred_at_must_be_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError(
                "occurredAt must include a timezone (use ISO-8601 with 'Z' or '+00:00')"
            )
        return v


class PluginLogsRequest(BaseModel):
    scope: ScopeIn
    pluginVersion: str = Field(min_length=1, max_length=64)
    pluginName: str = Field(default="", max_length=128)
    logs: list[PluginLogEntryIn] = Field(min_length=1, max_length=1000)
