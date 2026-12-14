"""/v2/analytics/sync/* — Chrome extension (tk-adv-cost-monitor) ad-data ingest.

⚠ 命名历史：本模块及 URL 前缀 ``/v2/analytics/sync/*`` 保留 ``analytics``
名称，原因是 Chrome 扩展侧已将此路径作为 stable 契约依赖，改 URL 需要
扩展同步发版。实际数据全部写入 ``plugin`` schema
（``plugin.ad_daily`` / ``ad_raw_log`` / ``plugin_logs``），
仓储层在 ``tts_erp_v2/plugin/ads/repository.py``。
``analytics`` 仅是路由文件名和 URL 前缀层面的历史残留，不代表独立 schema。

v4 protocol（docs/design/daily-sync-with-coverage.md）：
- POST /dumps: daily/today 写结构化表，按源观察时间合并快照
- GET /coverage: 查询 daily 覆盖数据
- POST /plugin-logs: 插件运行时日志上传

Handler 结构说明：
- ``post_dumps`` 需要在 Pydantic 解析**之前**拿原始 body（413 尺寸闸 +
  MALFORMED_JSON 与 SCHEMA_INVALID 的区分），原始 body 只能异步读,
  因此用 async 依赖 ``_raw_body`` 喂给同步 handler —— handler 本体保持
  同步 + ``Depends(get_session)``,不引入 async session。
"""

from __future__ import annotations

import json
import logging
import re
import sys
import uuid
from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import AliasChoices, BaseModel, Field, ValidationError, field_validator
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.plugin.ads import leases

# ─── Config ───────────────────────────────────────────────────────────

PROTOCOL_VERSION = 4
SUPPORTED_PROTOCOL_VERSIONS = {4}
PROTOCOL_VERSION_HEADER = "X-Protocol-Version"
MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MB per protocol §5
MAX_RESPONSE_DATA_BYTES = 256 * 1024  # cap individual response_data JSON

_PATH_COVERAGE = "/v2/analytics/sync/coverage"
_PATH_DUMPS = "/v2/analytics/sync/dumps"

# Known endpoint whitelist (used for coverage validation)
_KNOWN_ENDPOINTS: dict[str, str] = {
    "/oec_ads/shopping/v1/oec/stat/post_product_list": "productAnalyses",
    "/oec_ads/shopping/v1/oec/stat/campaign_opt_log_list": "campaignChangeLogs",
}


# ─── Logger（审计迁移自 DB → 文件日志）──────────────────────────────
log = logging.getLogger("tts_erp_v2.analytics.ingest")
log.setLevel(logging.INFO)
if not any(
    isinstance(h, logging.StreamHandler) and h.stream is sys.stdout
    for h in log.handlers
):
    _ingest_stdout = logging.StreamHandler(sys.stdout)
    _ingest_stdout.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_ingest_stdout)


def _log_ingest_event(
    *,
    level: int,
    request_id: str | None,
    key_prefix: str | None,
    method: str,
    path: str,
    status: int,
    records_in: int | None = None,
    records_ok: int | None = None,
    records_rej: int | None = None,
    error_code: str | None = None,
    message: str | None = None,
) -> None:
    """Emit a single key=value ingest log line."""
    parts: list[str] = [
        f"request_id={request_id or '-'}",
        f"key_prefix={key_prefix or '-'}",
        f"method={method}",
        f"path={path}",
        f"status={status}",
    ]
    if records_in is not None:
        parts.append(f"records_in={records_in}")
    if records_ok is not None:
        parts.append(f"records_ok={records_ok}")
    if records_rej is not None:
        parts.append(f"records_rej={records_rej}")
    if error_code:
        parts.append(f"error_code={error_code}")
    if message:
        parts.append(f"message={_sanitize_message(message)}")
    log.log(level, " ".join(parts))


def _sanitize_message(message: Any) -> str:
    """Mirror the previous DB-column + stderr sanitization: whitespace
    flattened, ≤500 chars, no newlines (single-line grep-friendly)."""
    return " ".join(str(message).split())[:500]


# ─── Scope-grant helper ──────────────────────────────────────────────


def scope_grants(scopes, *, seller_id, advertiser_id):
    """Return True iff the token's scopes cover the requested scope."""
    if not scopes or "*" in scopes:
        return True
    seller_grants = [s[len("seller:") :] for s in scopes if s.startswith("seller:")]
    advertiser_grants = [
        s[len("advertiser:") :] for s in scopes if s.startswith("advertiser:")
    ]
    known = len(seller_grants) + len(advertiser_grants)
    if known != len(scopes):
        return False
    if seller_grants and seller_id not in seller_grants:
        return False
    return not (advertiser_grants and advertiser_id not in advertiser_grants)


# ─── Router ───────────────────────────────────────────────────────────


router = APIRouter(prefix="/v2/analytics/sync", tags=["analytics"])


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


# ─── Coverage endpoint (v4) ──────────────────────────────────────────


@router.get("/coverage")
def get_coverage_endpoint(
    request: Request,
    sellerId: str = Query(min_length=1, max_length=128),
    advertiserId: str = Query(min_length=1, max_length=128),
    endpoint: str = Query(min_length=1, max_length=512),
    kind: str = Query(..., max_length=16),
    startDay: date | None = Query(default=None),
    endDay: date | None = Query(default=None),
    # 插件传入本轮已发现的完整计划集合；重复 query 参数对应多个 campaign。
    campaignId: list[str] = Query(default=[]),
    # 2026-09-11 加分页（隐患 #3）：默认 page=1, pageSize=500。客户端 fetchBatchCoverage
    # 会自动迭代到最后一页，把所有 campaign 合并成一个 BatchCoverageResponse。
    # 不在 Query 上加 le/ge 是因为 FastAPI 会返 422，与端点其它校验（返 400）不一致；
    # 在下面手动校验返 400 SCHEMA_INVALID。
    page: int = Query(default=1, description="分页页码，从 1 开始"),
    pageSize: int = Query(default=500, description="每页 campaign 数，1-1000"),
    sess: Session = Depends(get_session),
) -> JSONResponse:
    """Coverage 批量查询（方案 B）：分页返回 campaign 的覆盖数据。

    docs/design/daily-sync-with-coverage.md §5.1。
    仅支持 kind=daily。
    响应新增 pagination 字段：{page, pageSize, totalCampaigns, totalPages, hasMore}。
    """
    request_id = _request_id_from_headers(request)
    key_prefix = _key_prefix(request)
    audit_path = (
        f"{_PATH_COVERAGE}?sellerId={sellerId}&advertiserId={advertiserId}"
        f"&endpoint={endpoint}&kind={kind}"
        f"&startDay={startDay or ''}&endDay={endDay or ''}"
    )

    if not scope_grants(
        tuple(_scopes(request)),
        seller_id=sellerId,
        advertiser_id=advertiserId,
    ):
        _log_ingest_event(
            level=logging.WARNING,
            request_id=request_id,
            key_prefix=key_prefix,
            method="GET",
            path=audit_path,
            status=403,
            error_code="SCOPE_DENIED",
        )
        return _error_response(
            status=403,
            code="SCOPE_DENIED",
            message="api key does not grant access to this scope",
            request_id=request_id,
            retryable=False,
        )

    storage_key_value = _KNOWN_ENDPOINTS.get(endpoint)
    if storage_key_value is None:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message=f"unknown endpoint: {endpoint}",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method="GET",
            path=audit_path,
        )

    if kind != "daily":
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message="kind must be 'daily'",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method="GET",
            path=audit_path,
        )

    # 2026-09-11：手动校验 page/pageSize（与端点其它校验返 400 一致）
    if page < 1:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message="page must be >= 1",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method="GET",
            path=audit_path,
        )
    if pageSize < 1 or pageSize > 1000:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message="pageSize must be between 1 and 1000",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method="GET",
            path=audit_path,
        )

    requested_campaign_ids = sorted(
        {
            campaign_id.strip()
            for value in campaignId
            for campaign_id in value.split(",")
            if campaign_id.strip()
        }
    )
    if len(requested_campaign_ids) > 5000:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message="campaignId supports at most 5000 values",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method="GET",
            path=audit_path,
        )

    if startDay is None or endDay is None:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message="startDay and endDay are required for kind=daily",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method="GET",
            path=audit_path,
        )
    if startDay > endDay:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message="startDay must be <= endDay",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method="GET",
            path=audit_path,
        )

    from tts_erp_v2.plugin.ads.repository import (
        get_coverage_daily,
    )

    # 2026-09-11：分页实现。get_coverage_* 现在返回 (campaigns_page, totalCampaigns)
    campaigns, total_campaigns = get_coverage_daily(
        sess,
        seller_id=sellerId,
        advertiser_id=advertiserId,
        endpoint=endpoint,
        start_day=startDay,  # type: ignore[arg-type]
        end_day=endDay,  # type: ignore[arg-type]
        page=page,
        page_size=pageSize,
        requested_campaign_ids=requested_campaign_ids if campaignId else None,
    )
    total_requested = (endDay - startDay).days + 1  # type: ignore[operator]

    # Empty results intentionally have zero pages; callers can distinguish an
    # empty scope from a non-empty single-page response.
    total_pages = (total_campaigns + pageSize - 1) // pageSize
    has_more = page < total_pages

    coverage_data: dict[str, object] = {
        "kind": kind,
        "endpoint": endpoint,
        "storageKey": storage_key_value,
        "totalRequested": total_requested,
        "campaigns": {
            cid: {
                "coveredPeriods": periods,
                "totalCovered": len(periods),
            }
            for cid, periods in campaigns.items()
        },
        "pagination": {
            "page": page,
            "pageSize": pageSize,
            "totalCampaigns": total_campaigns,
            "totalPages": total_pages,
            "hasMore": has_more,
        },
    }
    coverage_data["startDay"] = startDay.isoformat()  # type: ignore[union-attr]
    coverage_data["endDay"] = endDay.isoformat()  # type: ignore[union-attr]

    _log_ingest_event(
        level=logging.INFO,
        request_id=request_id,
        key_prefix=key_prefix,
        method="GET",
        path=audit_path,
        status=200,
        records_in=1,
        records_ok=1,
    )

    return JSONResponse(
        status_code=200,
        content={
            "code": 0,
            "requestId": request_id,
            "data": coverage_data,
        },
    )


# ─── Dumps endpoint (v4 protocol only) ───────────────────────────────


@router.post("/dumps")
def post_dumps(
    request: Request,
    body_bytes: bytes = Depends(_raw_body),
    sess: Session = Depends(get_session),
) -> JSONResponse:
    """v4 结构化 rows 写入协议。

    协议契约（docs/design/daily-sync-with-coverage.md §5）：
    - protocolVersion = 4
    - dump.kind ∈ {daily, today}
    - dump.rows = 结构化行数组
    - 2 MB body 上限
    """
    request_id = _request_id_from_headers(request)
    key_prefix = _key_prefix(request)
    method = "POST"
    path = _PATH_DUMPS

    cl = _parse_content_length(request.headers.get("content-length"))
    if cl is not None and cl > MAX_BODY_BYTES:
        return _audit_and_error(
            request_id=request_id,
            status=413,
            code="PAYLOAD_TOO_LARGE",
            message=f"Content-Length {cl} exceeds maximum {MAX_BODY_BYTES} bytes",
            retryable=False,
            key_prefix=key_prefix,
            error_code="PAYLOAD_TOO_LARGE",
            method=method,
            path=path,
        )

    if len(body_bytes) > MAX_BODY_BYTES:
        return _audit_and_error(
            request_id=request_id,
            status=413,
            code="PAYLOAD_TOO_LARGE",
            message=f"actual body size {len(body_bytes)} exceeds maximum {MAX_BODY_BYTES} bytes",
            retryable=False,
            key_prefix=key_prefix,
            error_code="PAYLOAD_TOO_LARGE",
            method=method,
            path=path,
        )

    try:
        body = json.loads(body_bytes)
    except json.JSONDecodeError as exc:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="MALFORMED_JSON",
            message=f"JSON parse error: {exc.msg}",
            retryable=False,
            key_prefix=key_prefix,
            error_code="MALFORMED_JSON",
            method=method,
            path=path,
        )

    try:
        payload = DumpRequest.model_validate(body)
    except ValidationError as exc:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message=str(exc),
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method=method,
            path=path,
            structured_errors=_sanitize_pydantic_errors(exc),
        )
    except Exception as exc:  # noqa: BLE001
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message=str(exc),
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method=method,
            path=path,
            structured_errors=[
                {
                    "loc": [],
                    "msg": type(exc).__name__,
                    "type": "internal_error",
                }
            ],
        )

    if payload.protocolVersion != 4:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="UNSUPPORTED_PROTOCOL_VERSION",
            message=(
                f"server supports protocolVersion 4 only, "
                f"client sent {payload.protocolVersion}"
            ),
            retryable=False,
            key_prefix=key_prefix,
            error_code="UNSUPPORTED_PROTOCOL_VERSION",
            method=method,
            path=path,
        )

    if not scope_grants(
        tuple(_scopes(request)),
        seller_id=payload.scope.sellerId,
        advertiser_id=payload.scope.advertiserId,
    ):
        _log_ingest_event(
            level=logging.WARNING,
            request_id=payload.requestId or request_id,
            key_prefix=key_prefix,
            method=method,
            path=path,
            status=403,
            records_in=0,
            records_ok=0,
            records_rej=0,
            error_code="SCOPE_DENIED",
        )
        return _error_response(
            status=403,
            code="SCOPE_DENIED",
            message="api key does not grant access to this scope",
            request_id=request_id,
            retryable=False,
        )

    dump_kind = payload.dump.kind
    if dump_kind is None:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message="dump.kind is required for protocolVersion 4",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method=method,
            path=_PATH_DUMPS,
        )
    if dump_kind not in ("daily", "today", "campaignSnapshot"):
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message=f"unsupported dump.kind for v4: {dump_kind!r}",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method=method,
            path=_PATH_DUMPS,
        )

    rows = payload.dump.rows
    if rows is None:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message="dump.rows is required for protocolVersion 4",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method=method,
            path=_PATH_DUMPS,
        )

    snapshot = (payload.dump.snapshotId or "") if dump_kind == "today" else None
    if rejection := _reject_stale(request, sess, payload.scope, snapshot):
        return rejection

    # Reserved archive metadata. Keep the source request body, snapshot hash
    # and all business keys independent of the uploading installation.
    payload.dump.request.pop("collector", None)
    if collector := _collector_metadata(request):
        payload.dump.request["collector"] = collector
        if (generation := _generation(request)) is not None:
            payload.dump.request["collector"]["generation"] = generation

    if dump_kind == "campaignSnapshot":
        return _post_campaign_snapshot(payload, sess, request_id, key_prefix)

    legacy_today = (
        dump_kind == "today"
        and not payload.dump.snapshotId
        and payload.dump.source == "tiktok-shop-data-sync"
        and "source" in payload.dump.model_fields_set
    )
    if dump_kind == "today" and not payload.dump.snapshotId and not legacy_today:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message="dump.snapshotId is required for kind=today",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method=method,
            path=_PATH_DUMPS,
        )

    if payload.dump.day is None or payload.dump.campaignId is None:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message=f"dump.day and dump.campaignId are required for kind={dump_kind}",
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method=method,
            path=_PATH_DUMPS,
        )

    from tts_erp_v2.plugin.ads.metrics import InvalidAdMetric
    from tts_erp_v2.plugin.ads.repository import (
        InvalidCampaignOptLog,
        is_product_level_endpoint,
        upsert_campaign_opt_logs,
        upsert_daily_rows,
        upsert_today_rows,
    )
    from tts_erp_v2.plugin.ads.snapshots import (
        PRODUCT_ENDPOINT,
        InvalidAdSnapshot,
        ingest_ad_snapshot,
    )

    repo_fn = {"daily": upsert_daily_rows, "today": upsert_today_rows}[dump_kind]

    # v4 product dumps carry the canonical row set in dump.rows. Newer plugins
    # omit the duplicate response.data.table to stay below the 2 MB wire limit;
    # restore that table only at the raw-log archive boundary.
    # 同一个 endpoint 后面还要再判一次，先算一次存起来。
    product_level = is_product_level_endpoint(payload.dump.endpoint)
    stored_response_body = payload.dump.response
    if product_level and rows:
        response_data = stored_response_body.get("body")
        if isinstance(response_data, dict) and isinstance(
            response_data.get("data"), dict
        ):
            data = response_data["data"]
            if "table" not in data:
                stored_response_body = {
                    **stored_response_body,
                    "body": {**response_data, "data": {**data, "table": rows}},
                }

    request_url = (
        (payload.dump.request.get("url") or "")
        if isinstance(payload.dump.request, dict)
        else ""
    )
    response_status = (
        payload.dump.response.get("status")
        if isinstance(payload.dump.response, dict)
        else None
    )

    opt_logs_inserted = 0
    try:
        if dump_kind == "today" and payload.dump.endpoint != PRODUCT_ENDPOINT:
            raise InvalidAdSnapshot("today supports only post_product_list")
        if (
            payload.dump.endpoint
            == "/oec_ads/shopping/v1/oec/stat/campaign_opt_log_list"
        ):
            response = payload.dump.response or {}
            inner_body = response.get("body", response)
            data = inner_body.get("data") if isinstance(inner_body, dict) else None
            if not isinstance(data, dict) or (
                "logs" not in data and not isinstance(data.get("table"), list)
            ):
                raise InvalidCampaignOptLog(
                    "response.data must contain logs or a legacy table"
                )
            if "logs" in data:
                opt_logs = data["logs"]
                if not isinstance(opt_logs, list):
                    raise InvalidCampaignOptLog("response.data.logs must be an array")
                # The raw archive write below commits both records together.
                opt_logs_inserted = upsert_campaign_opt_logs(
                    sess,
                    seller_id=payload.scope.sellerId,
                    advertiser_id=payload.scope.advertiserId,
                    logs=opt_logs,
                    commit=False,
                    strict=True,
                )

        common_kwargs: dict = {
            "sess": sess,
            "seller_id": payload.scope.sellerId,
            "advertiser_id": payload.scope.advertiserId,
            "endpoint": payload.dump.endpoint,
            "campaign_id": payload.dump.campaignId,
            "rows": rows,
            "request_url": request_url,
            "request_body": payload.dump.request,
            "response_status": response_status,
            "response_body": stored_response_body,
            "created_at": payload.dump.createdAt,
            "request_id": payload.requestId or request_id,
            "source": payload.dump.source,
        }
        common_kwargs["day"] = payload.dump.day
        snapshot_result = None
        if product_level and not legacy_today:
            snapshot_result = ingest_ad_snapshot(
                **common_kwargs,
                kind=dump_kind,
                snapshot_id=payload.dump.snapshotId,
                snapshot_request_id=(
                    payload.requestId if dump_kind == "daily" else None
                ),
                request_method=payload.dump.method,
                chunk_index=payload.dump.chunkIndex or 1,
                chunk_count=payload.dump.chunkCount or 1,
            )
            inserted = snapshot_result.inserted
        elif legacy_today:
            inserted = repo_fn(**common_kwargs, archive_only=True)
        else:
            inserted = repo_fn(**common_kwargs)
    except InvalidAdSnapshot as exc:
        sess.rollback()
        return _audit_and_error(
            request_id=request_id,
            status=422,
            code=exc.code,
            message=str(exc),
            retryable=False,
            key_prefix=key_prefix,
            error_code=exc.code,
            method=method,
            path=path,
        )
    except InvalidAdMetric as exc:
        sess.rollback()
        return _audit_and_error(
            request_id=request_id,
            status=422,
            code="INVALID_AD_METRIC",
            message=str(exc),
            retryable=False,
            key_prefix=key_prefix,
            error_code="INVALID_AD_METRIC",
            method=method,
            path=path,
            structured_errors=[
                {
                    "loc": ["dump", "rows", exc.row_index, exc.field],
                    "msg": exc.reason,
                    "type": "invalid_ad_metric",
                }
            ],
        )
    except InvalidCampaignOptLog as exc:
        sess.rollback()
        return _audit_and_error(
            request_id=request_id,
            status=422,
            code="INVALID_CAMPAIGN_CHANGE_LOG",
            message=str(exc),
            retryable=False,
            key_prefix=key_prefix,
            error_code="INVALID_CAMPAIGN_CHANGE_LOG",
            method=method,
            path=path,
        )
    # pi-lens-ignore: no-boolean-in-except
    except Exception as exc:  # noqa: BLE001 — 落库失败统一转 500，细节进 stderr/ingest log
        sess.rollback()
        exc_class = type(exc).__name__
        sys.stderr.write(
            f"[analytics-sync] v4 persistence failure: {exc_class}: {exc}\n"
        )
        _log_ingest_event(
            level=logging.ERROR,
            request_id=payload.requestId or request_id,
            key_prefix=key_prefix,
            method=method,
            path=_PATH_DUMPS,
            status=500,
            records_in=len(rows),
            records_ok=0,
            records_rej=0,
            error_code=f"INTERNAL_ERROR:{exc_class}",
        )
        return _error_response(
            status=500,
            code="INTERNAL_ERROR",
            message="persistence failure (see server logs)",
            request_id=request_id,
            retryable=True,
        )

    _log_ingest_event(
        level=logging.INFO,
        request_id=payload.requestId or request_id,
        key_prefix=key_prefix,
        method=method,
        path=_PATH_DUMPS,
        status=200,
        records_in=len(rows),
        records_ok=inserted,
        records_rej=0,
    )

    resp_data: dict[str, object] = {
        "kind": dump_kind,
        "rowCount": len(rows),
        "inserted": inserted,
        "duplicates": len(rows) - inserted,
    }
    if opt_logs_inserted > 0:
        resp_data["optLogsInserted"] = opt_logs_inserted
    resp_data["day"] = payload.dump.day.isoformat()  # type: ignore[union-attr]
    if not product_level:
        resp_data["status"] = "campaign_level"
    if snapshot_result is not None:
        resp_data.update(
            {
                "storage": snapshot_result.storage,
                "assembled": snapshot_result.assembled,
                "applied": snapshot_result.applied,
                "snapshotId": snapshot_result.snapshot_id,
                "observedAt": snapshot_result.observed_at.isoformat(),
            }
        )

    return JSONResponse(
        status_code=200,
        content={"code": 0, "requestId": request_id, "data": resp_data},
    )


def _post_campaign_snapshot(
    payload: DumpRequest,
    sess: Session,
    request_id: str | None,
    key_prefix: str | None,
) -> JSONResponse:
    from tts_erp_v2.plugin.ads.campaign_status import (
        InvalidCampaignSnapshot,
        upsert_campaign_snapshot,
    )

    dump = payload.dump
    try:
        if (
            dump.day is not None
            or dump.campaignId is not None
            or dump.method not in {"GET", "POST"}
        ):
            raise InvalidCampaignSnapshot(
                "campaignSnapshot requires GET/POST without day or campaignId"
            )
        upsert_campaign_snapshot(
            sess,
            seller_id=payload.scope.sellerId,
            advertiser_id=payload.scope.advertiserId,
            endpoint=dump.endpoint,
            method=dump.method,
            rows=dump.rows or [],
            request=dump.request,
            response=dump.response,
            created_at=dump.createdAt,
            snapshot_id=dump.snapshotId,
            page=dump.page,
            page_count=dump.pageCount,
            request_id=payload.requestId or request_id,
            source=dump.source,
        )
    except InvalidCampaignSnapshot as exc:
        sess.rollback()
        return _audit_and_error(
            request_id=request_id,
            status=422,
            code="INVALID_CAMPAIGN_SNAPSHOT",
            message=str(exc),
            retryable=False,
            key_prefix=key_prefix,
            error_code="INVALID_CAMPAIGN_SNAPSHOT",
            method="POST",
            path=_PATH_DUMPS,
        )
    except Exception as exc:  # noqa: BLE001 — persist errors must fail the complete page
        sess.rollback()
        # Database exceptions can include bound raw HTTP data; log only the type.
        log.error("campaign snapshot persistence failure: %s", type(exc).__name__)
        return _audit_and_error(
            request_id=request_id,
            status=500,
            code="INTERNAL_ERROR",
            message="persistence failure (see server logs)",
            retryable=True,
            key_prefix=key_prefix,
            error_code="INTERNAL_ERROR",
            method="POST",
            path=_PATH_DUMPS,
        )
    _log_ingest_event(
        level=logging.INFO,
        request_id=payload.requestId or request_id,
        key_prefix=key_prefix,
        method="POST",
        path=_PATH_DUMPS,
        status=200,
        records_in=len(dump.rows or []),
    )
    return JSONResponse(
        status_code=200,
        content={
            "code": 0,
            "requestId": request_id,
            "data": {"kind": "campaignSnapshot"},
        },
    )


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


def _today_run_data(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "storage": "plugin.ad_sync_runs",
        "snapshotId": row["snapshot_id"],
        "startedObservedAt": row["started_observed_at"].isoformat(),
        "observedAt": row["observed_at"].isoformat(),
        "listedCampaignCount": row["listed_campaign_count"],
        "selectedCampaignIds": row["selected_campaign_ids"],
        "startedAt": row["started_at"].isoformat(),
        "completedAt": row["completed_at"].isoformat() if row["completed_at"] else None,
        "completed": row["completed_at"] is not None,
    }


def _today_run_error(
    *,
    request: Request,
    request_id: str,
    status: int,
    code: str,
    message: str,
) -> JSONResponse:
    return _audit_and_error(
        request_id=request_id,
        status=status,
        code=code,
        message=message,
        retryable=status >= 500,
        key_prefix=_key_prefix(request),
        error_code=code,
        method="POST",
        path=request.url.path,
    )


class LeaseRequest(BaseModel):
    scope: ScopeIn
    action: Literal["acquire", "renew", "release", "discovery"]


def _lease_scope(scope: ScopeIn) -> dict[str, str]:
    return {"seller": scope.sellerId, "advertiser": scope.advertiserId}


def _generation(request: Request) -> int | None:
    value = request.headers.get("x-collection-generation")
    if value is None:
        return None
    return int(value) if re.fullmatch("[1-9][0-9]{0,17}", value) else -1


def _reject_stale(
    request: Request, sess: Session, scope: ScopeIn, snapshot: str | None = None
) -> JSONResponse | None:
    generation = _generation(request)
    identity = _collector_metadata(request)
    ok = leases.authorized(
        sess, _lease_scope(scope), identity.get("instanceId"), generation
    )
    if ok and generation is not None and snapshot is not None:
        ok = bool(
            sess.scalar(
                sql_text("""
            SELECT 1 FROM plugin.ad_sync_runs
            WHERE seller_id=:seller AND advertiser_id=:advertiser AND snapshot_id=:snapshot
              AND lease_generation=:generation AND superseded_at IS NULL
        """),
                {**_lease_scope(scope), "snapshot": snapshot, "generation": generation},
            )
        )
    if ok:
        return None
    sess.rollback()
    return _today_run_error(
        request=request,
        request_id=_request_id_from_headers(request),
        status=409,
        code="LEASE_LOST",
        message="collection lease is missing or superseded",
    )


@router.post("/collection-lease")
def post_collection_lease(
    payload: LeaseRequest, request: Request, sess: Session = Depends(get_session)
) -> JSONResponse:
    """Acquire, renew or release the caller's current shop advertising lease."""
    request_id = _request_id_from_headers(request)
    if not scope_grants(
        tuple(_scopes(request)),
        seller_id=payload.scope.sellerId,
        advertiser_id=payload.scope.advertiserId,
    ):
        return _today_run_error(
            request=request,
            request_id=request_id,
            status=403,
            code="SCOPE_DENIED",
            message="scope denied",
        )
    collector = _collector_metadata(request)
    generation = _generation(request)
    if (
        len(collector) != 2
        or generation == -1
        or (payload.action == "acquire") != (generation is None)
    ):
        return _today_run_error(
            request=request,
            request_id=request_id,
            status=400,
            code="INVALID_COLLECTOR",
            message="invalid collector headers",
        )
    data = leases.heartbeat(
        sess,
        _lease_scope(payload.scope),
        instance=collector["instanceId"],
        version=collector["pluginVersion"],
        generation=generation,
        action=payload.action,
    )
    if payload.action in ("acquire", "release") or not data["owned"]:
        log.info(
            "ad_collection_lease action=%s seller=%r advertiser=%r instance=%s version=%s owned=%s generation=%s",
            payload.action,
            payload.scope.sellerId,
            payload.scope.advertiserId,
            collector["instanceId"],
            collector["pluginVersion"],
            data["owned"],
            data["generation"],
        )
    return JSONResponse(content={"code": 0, "requestId": request_id, "data": data})


@router.post("/today-runs")
def post_today_run(
    payload: TodayRunStartRequest,
    request: Request,
    sess: Session = Depends(get_session),
) -> JSONResponse:
    request_id = _request_id_from_headers(request)
    if payload.protocolVersion != PROTOCOL_VERSION:
        return _today_run_error(
            request=request,
            request_id=request_id,
            status=400,
            code="UNSUPPORTED_PROTOCOL_VERSION",
            message="server supports protocolVersion 4 only",
        )
    if not scope_grants(
        tuple(_scopes(request)),
        seller_id=payload.scope.sellerId,
        advertiser_id=payload.scope.advertiserId,
    ):
        return _today_run_error(
            request=request,
            request_id=request_id,
            status=403,
            code="SCOPE_DENIED",
            message="api key does not grant access to this scope",
        )
    from tts_erp_v2.plugin.ads.runs import InvalidAdRun, start_today_run

    if rejection := _reject_stale(request, sess, payload.scope):
        return rejection
    run = payload.run
    _log_run_collector(request, "start", run.snapshotId)
    try:
        stored = start_today_run(
            sess,
            seller_id=payload.scope.sellerId,
            advertiser_id=payload.scope.advertiserId,
            snapshot_id=run.snapshotId,
            endpoint=run.endpoint,
            day=run.day,
            observed_at=run.observedAt,
            listed_campaign_count=run.listedCampaignCount,
            selected_campaign_ids=run.selectedCampaignIds,
            instance_id=uuid.UUID(value)
            if (value := _collector_metadata(request).get("instanceId"))
            else None,
            generation=_generation(request),
        )
    except InvalidAdRun as exc:
        sess.rollback()
        return _today_run_error(
            request=request,
            request_id=request_id,
            status=422,
            code=exc.code,
            message=str(exc),
        )
    except Exception as exc:  # noqa: BLE001
        sess.rollback()
        log.error("today run start persistence failure: %s", type(exc).__name__)
        return _today_run_error(
            request=request,
            request_id=request_id,
            status=500,
            code="INTERNAL_ERROR",
            message="persistence failure (see server logs)",
        )
    return JSONResponse(
        status_code=200,
        content={"code": 0, "requestId": request_id, "data": _today_run_data(stored)},
    )


@router.post("/today-runs/{snapshot_id}/complete")
def complete_today_run_endpoint(
    snapshot_id: str,
    payload: TodayRunCompleteRequest,
    request: Request,
    sess: Session = Depends(get_session),
) -> JSONResponse:
    request_id = _request_id_from_headers(request)
    if payload.protocolVersion != PROTOCOL_VERSION:
        return _today_run_error(
            request=request,
            request_id=request_id,
            status=400,
            code="UNSUPPORTED_PROTOCOL_VERSION",
            message="server supports protocolVersion 4 only",
        )
    if not scope_grants(
        tuple(_scopes(request)),
        seller_id=payload.scope.sellerId,
        advertiser_id=payload.scope.advertiserId,
    ):
        return _today_run_error(
            request=request,
            request_id=request_id,
            status=403,
            code="SCOPE_DENIED",
            message="api key does not grant access to this scope",
        )
    from tts_erp_v2.plugin.ads.runs import (
        InvalidAdRun,
        RunNotFound,
        complete_today_run,
    )

    if rejection := _reject_stale(request, sess, payload.scope):
        return rejection
    _log_run_collector(request, "complete", snapshot_id)
    try:
        stored = complete_today_run(
            sess,
            seller_id=payload.scope.sellerId,
            advertiser_id=payload.scope.advertiserId,
            snapshot_id=snapshot_id,
            observed_at=payload.run.observedAt,
            generation=_generation(request),
        )
    except InvalidAdRun as exc:
        sess.rollback()
        return _today_run_error(
            request=request,
            request_id=request_id,
            status=404 if isinstance(exc, RunNotFound) else 422,
            code=exc.code,
            message=str(exc),
        )
    except Exception as exc:  # noqa: BLE001
        sess.rollback()
        log.error("today run complete persistence failure: %s", type(exc).__name__)
        return _today_run_error(
            request=request,
            request_id=request_id,
            status=500,
            code="INTERNAL_ERROR",
            message="persistence failure (see server logs)",
        )
    return JSONResponse(
        status_code=200,
        content={"code": 0, "requestId": request_id, "data": _today_run_data(stored)},
    )


# ─── Helpers ──────────────────────────────────────────────────────────


def _parse_content_length(value: str | None) -> int | None:
    """Content-Length header → int；垃圾值返回 None。"""
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _collector_metadata(request: Request) -> dict[str, str]:
    result = {}
    version = request.headers.get("x-plugin-version", "")
    if re.fullmatch(r"[0-9]{1,5}(?:[.][0-9]{1,5}){1,3}", version):
        result["pluginVersion"] = version
    instance = request.headers.get("x-plugin-instance-id", "").lower()
    if re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", instance
    ):
        result["instanceId"] = instance
    return result


def _log_run_collector(request: Request, phase: str, snapshot_id: str) -> None:
    if collector := _collector_metadata(request):
        log.info(
            "today_run phase=%s snapshot_id=%r plugin_version=%s instance_id=%s",
            phase,
            snapshot_id,
            collector.get("pluginVersion"),
            collector.get("instanceId"),
        )


def _request_id_from_headers(request: Request) -> str:
    rid = request.headers.get("x-request-id")
    if rid:
        return rid[:128]
    return f"req-{uuid.uuid4()}"


def _key_prefix(request: Request) -> str | None:
    """Read the api key's 16-char prefix from ASGI scope."""
    key_hash = request.scope.get("api_key_hash")
    return key_hash[:16] if isinstance(key_hash, str) else None


def _scopes(request: Request) -> tuple[str, ...]:
    """Read the api key's scopes tuple from ASGI scope."""
    return request.scope.get("api_key_scopes", ())  # type: ignore[no-any-return]


def _error_response(
    *,
    status: int,
    code: str,
    message: str,
    request_id: str | None,
    retryable: bool,
    structured_errors: list[dict[str, object]] | None = None,
) -> JSONResponse:
    """Build a sanitized error envelope."""
    payload: dict[str, object] = {
        "code": code,
        "message": message,
        "requestId": request_id or f"req-{uuid.uuid4()}",
        "retryable": retryable,
    }
    if structured_errors:
        payload["errors"] = structured_errors
    return JSONResponse(status_code=status, content=payload)


def _sanitize_pydantic_errors(exc: ValidationError) -> list[dict[str, object]]:
    """Reduce Pydantic's errors() to the safe identifier triple."""
    sanitized: list[dict[str, object]] = []
    for err in exc.errors():
        loc_segments: list[object] = []
        for segment in err.get("loc", ()):
            if isinstance(segment, (int, str)):
                loc_segments.append(segment)
            else:
                loc_segments.append(str(segment))
        sanitized.append(
            {
                "loc": loc_segments,
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "unknown")),
            }
        )
    return sanitized


def _audit_and_error(
    *,
    request_id: str,
    status: int,
    code: str,
    message: str,
    retryable: bool,
    key_prefix: str | None,
    error_code: str,
    method: str,
    path: str,
    structured_errors: list[dict[str, object]] | None = None,
) -> JSONResponse:
    """一行 stderr 诊断 + 结构化日志。"""
    safe_message = _sanitize_message(message)
    sys.stderr.write(
        f"[analytics-sync] reject status={status} code={code} "
        f"request_id={request_id} key_prefix={key_prefix or '-'} "
        f"method={method} path={path} message={safe_message}\n"
    )
    _log_ingest_event(
        level=logging.WARNING,
        request_id=request_id,
        key_prefix=key_prefix,
        method=method,
        path=path,
        status=status,
        error_code=error_code,
        message=safe_message,
    )
    return _error_response(
        status=status,
        code=code,
        message=message,
        request_id=request_id,
        retryable=retryable,
        structured_errors=structured_errors,
    )


# ═════════════════════════════════════════════════════════════════════
# Plugin logs upload
# ═════════════════════════════════════════════════════════════════════

_PATH_PLUGIN_LOGS = "/v2/analytics/sync/plugin-logs"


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


@router.post("/plugin-logs")
def post_plugin_logs(
    request: Request,
    body_bytes: bytes = Depends(_raw_body),
    sess: Session = Depends(get_session),
) -> JSONResponse:
    """插件日志上传端点。"""
    request_id = _request_id_from_headers(request)
    key_prefix = _key_prefix(request)
    method = "POST"
    path = _PATH_PLUGIN_LOGS

    try:
        body = json.loads(body_bytes)
    except json.JSONDecodeError as exc:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="MALFORMED_JSON",
            message=f"JSON parse error: {exc.msg}",
            retryable=False,
            key_prefix=key_prefix,
            error_code="MALFORMED_JSON",
            method=method,
            path=path,
        )

    try:
        payload = PluginLogsRequest.model_validate(body)
    except ValidationError as exc:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message=str(exc),
            retryable=False,
            key_prefix=key_prefix,
            error_code="SCHEMA_INVALID",
            method=method,
            path=path,
            structured_errors=_sanitize_pydantic_errors(exc),
        )

    if not scope_grants(
        tuple(_scopes(request)),
        seller_id=payload.scope.sellerId,
        advertiser_id=payload.scope.advertiserId,
    ):
        _log_ingest_event(
            level=logging.WARNING,
            request_id=request_id,
            key_prefix=key_prefix,
            method=method,
            path=path,
            status=403,
            error_code="SCOPE_DENIED",
        )
        return _error_response(
            status=403,
            code="SCOPE_DENIED",
            message="api key does not grant access to this scope",
            request_id=request_id,
            retryable=False,
        )

    from tts_erp_v2.plugin.ads.repository import insert_plugin_logs

    log_dicts = [
        {
            "seller_id": payload.scope.sellerId,
            "advertiser_id": payload.scope.advertiserId,
            "plugin_version": payload.pluginVersion,
            "plugin_name": payload.pluginName,
            "level": entry.level,
            "message": entry.message,
            "context": entry.context or {},
            "occurred_at": entry.occurredAt,
        }
        for entry in payload.logs
    ]

    try:
        inserted = insert_plugin_logs(sess, logs=log_dicts)
    except Exception as exc:  # noqa: BLE001
        exc_class = type(exc).__name__
        sys.stderr.write(
            f"[analytics-sync] plugin-logs persistence failure: {exc_class}: {exc}\n"
        )
        _log_ingest_event(
            level=logging.ERROR,
            request_id=request_id,
            key_prefix=key_prefix,
            method=method,
            path=path,
            status=500,
            records_in=len(log_dicts),
            records_ok=0,
            records_rej=0,
            error_code=f"INTERNAL_ERROR:{exc_class}",
        )
        return _error_response(
            status=500,
            code="INTERNAL_ERROR",
            message="persistence failure (see server logs)",
            request_id=request_id,
            retryable=True,
        )

    _log_ingest_event(
        level=logging.INFO,
        request_id=request_id,
        key_prefix=key_prefix,
        method=method,
        path=path,
        status=200,
        records_in=len(log_dicts),
        records_ok=inserted,
    )

    return JSONResponse(
        status_code=200,
        content={
            "code": 0,
            "requestId": request_id,
            "data": {"inserted": inserted},
        },
    )


# ═════════════════════════════════════════════════════════════════════
# SPU 实际 ROI 看板（D6/D7/D8，2026-09-07）
# ═════════════════════════════════════════════════════════════════════

from tts_erp_v2.analytics.cockpit import router as cockpit_router  # noqa: F401 — re-export
from tts_erp_v2.analytics.spu_roi import roi_router  # noqa: F401 — re-export
