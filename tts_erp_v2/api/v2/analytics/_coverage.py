"""GET /coverage（v4）：daily 覆盖数据查询端点。"""


from __future__ import annotations


import logging
from datetime import date

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session


# ═════════════════════════════════════════════════════════════════════
# SPU 实际 ROI 看板（D6/D7/D8，2026-09-07）
# ═════════════════════════════════════════════════════════════════════

from tts_erp_v2.analytics.cockpit import router as cockpit_router  # noqa: F401 — re-export
from tts_erp_v2.analytics.spu_roi import roi_router  # noqa: F401 — re-export


from ._protocol import (
    _KNOWN_ENDPOINTS,
    _PATH_COVERAGE,
    _audit_and_error,
    _error_response,
    _key_prefix,
    _log_ingest_event,
    _request_id_from_headers,
    _scopes,
    scope_grants,
)
from ._router import router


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
