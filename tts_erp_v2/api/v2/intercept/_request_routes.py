"""拦截请求查询路由与统计辅助：分布聚合、可见范围过滤、统计、列表与详情。"""


from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2.intercept_queries import CaptureFilters, capture_filters
from tts_erp_v2.commerce.shop_access import authorized_shop_clause

from ._base import router
from ._helpers import _serialize_config

# ─── Data Query (readonly) ───────────────────────────────────────────


def _distribution_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _distribution_payload(
    rows: Sequence[Any], *, key: str, denominator: int | None
) -> list[dict[str, Any]]:
    """Serialize ordered distribution rows with a backend-owned percentage."""
    total = _distribution_int(denominator)
    payload: list[dict[str, Any]] = []
    for raw_label, raw_count in rows:
        count = _distribution_int(raw_count)
        percentage = f"{(count * 100 / total) if total else 0:.1f}"
        payload.append(
            {
                key: raw_label,
                "label": str(raw_label) if raw_label is not None else "未知",
                "count": count,
                "percentage": percentage,
            }
        )
    return payload


_VISIBLE_CAPTURE = (
    "(seller_id IS NULL OR seller_id IN (SELECT s.shop_id FROM commerce.shops s "
    "WHERE s.platform = 'tiktok' AND " + authorized_shop_clause("s") + "))"
)


def _capture_query(sql: str):
    """Apply the same shop visibility to the list, details and aggregate reads."""
    return text(sql.replace("WHERE ", "WHERE " + _VISIBLE_CAPTURE + " AND ", 1))


@router.get("/requests/stats")
def get_requests_stats(
    request: Request,
    days: int = Query(7, ge=1, le=31),
    query_filters: CaptureFilters = Depends(capture_filters),
    db: Session = Depends(get_session),
) -> Response:
    """获取拦截统计"""
    now = datetime.now(UTC)
    effective = query_filters if query_filters.all_time else replace(
        query_filters,
        start=query_filters.start or now - timedelta(days=days),
        end=query_filters.end or now,
    )
    filters, params = effective.where()

    # 总请求数
    total = db.execute(
        _capture_query(
            "SELECT COUNT(*) FROM plugin.intercepted_requests WHERE 1=1" + filters
        ),
        params,
    ).scalar()

    # 白名单请求数
    whitelisted = db.execute(
        _capture_query(
            "SELECT COUNT(*) FROM plugin.intercepted_requests WHERE is_whitelisted = true" + filters
        ),
        params,
    ).scalar()

    # 今日请求数
    today_filters, today_params = replace(
        query_filters, start=now.replace(hour=0, minute=0, second=0, microsecond=0), end=None,
    ).where()
    today_count = db.execute(
        _capture_query(
            "SELECT COUNT(*) FROM plugin.intercepted_requests WHERE 1=1" + today_filters
        ),
        today_params,
    ).scalar()

    # 错误请求数
    errors = db.execute(
        _capture_query(
            "SELECT COUNT(*) FROM plugin.intercepted_requests WHERE error_type IS NOT NULL" + filters
        ),
        params,
    ).scalar()

    # 按域名分布
    by_host = db.execute(
        _capture_query(
            f"""
            SELECT endpoint_host, COUNT(*) as count
            FROM plugin.intercepted_requests
            WHERE 1=1 {filters}
            GROUP BY endpoint_host
            ORDER BY count DESC
            LIMIT 10
            """
        ),
        params,
    ).fetchall()

    # 按方法分布
    by_method = db.execute(
        _capture_query(
            f"""
            SELECT method, COUNT(*) as count
            FROM plugin.intercepted_requests
            WHERE 1=1 {filters}
            GROUP BY method
            ORDER BY count DESC
            """
        ),
        params,
    ).fetchall()

    # 按状态码分布
    by_status = db.execute(
        _capture_query(
            f"""
            SELECT response_status, COUNT(*) as count
            FROM plugin.intercepted_requests
            WHERE 1=1 {filters}
            GROUP BY response_status
            ORDER BY count DESC
            LIMIT 10
            """
        ),
        params,
    ).fetchall()

    daily = db.execute(
        _capture_query(
            f"""
            SELECT DATE(captured_at AT TIME ZONE 'UTC') AS day, COUNT(*) AS count
            FROM plugin.intercepted_requests
            WHERE 1=1 {filters}
            GROUP BY day
            ORDER BY day
            """
        ),
        params,
    ).fetchall()

    host_distribution = _distribution_payload(
        list(by_host), key="host", denominator=total
    )
    method_distribution = _distribution_payload(
        list(by_method), key="method", denominator=total
    )
    status_distribution = _distribution_payload(
        list(by_status), key="status", denominator=total
    )
    return JSONResponse(
        content={
            "total": total,
            "total_requests": total,
            "whitelisted": whitelisted,
            "whitelisted_requests": whitelisted,
            "today": today_count,
            "today_requests": today_count,
            "errors": errors,
            "error_requests": errors,
            "by_host": host_distribution,
            "byHost": host_distribution,
            "by_method": method_distribution,
            "byMethod": method_distribution,
            "by_status": status_distribution,
            "byStatus": status_distribution,
            "daily": [{"date": str(row[0]), "count": row[1]} for row in daily],
        }
    )


# List metadata only — never pull request/response headers/body or other
# large JSON columns. Detail (get_request) still reads the full row from PG.
_LIST_REQUEST_METADATA_COLUMNS = (
    "id",
    "request_id",
    "trace_id",
    "session_id",
    "method",
    "url",
    "url_hash",
    "endpoint_path",
    "endpoint_host",
    "is_whitelisted",
    "matched_config_id",
    "response_status",
    "response_status_text",
    "duration_ms",
    "error_type",
    "error_message",
    "seller_id",
    "advertiser_id",
    "captured_at",
    "received_at",
)


_LIST_REQUEST_BODY_FIELDS = (
    "request_headers",
    "request_body",
    "response_headers",
    "response_body",
    "business_context",
    "pagination",
)


@router.get("/requests")
def list_requests(
    request: Request,
    query_filters: CaptureFilters = Depends(capture_filters),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_session),
) -> Response:
    """查询拦截记录（列表只读元数据，不拉取 headers/body 等大 JSON）。"""
    filters, params = query_filters.where()
    params.update(limit=limit, offset=offset)

    select_list = ", ".join(_LIST_REQUEST_METADATA_COLUMNS)
    query = (
        f"SELECT {select_list} FROM plugin.intercepted_requests WHERE 1=1"
        f"{filters} ORDER BY captured_at DESC LIMIT :limit OFFSET :offset"
    )
    count_query = (
        "SELECT COUNT(*) FROM plugin.intercepted_requests WHERE 1=1" + filters
    )

    result = db.execute(_capture_query(query), params)
    requests = [dict(row._mapping) for row in result]
    total = db.execute(_capture_query(count_query), params).scalar()

    # Response model still exposes these fields; list returns null and
    # does not fetch them from PG.
    for req in requests:
        for field in _LIST_REQUEST_BODY_FIELDS:
            req[field] = None

    return JSONResponse(
        content={
            "requests": [_serialize_config(r) for r in requests],
            "total": total,
            "limit": limit,
            "offset": offset,
        }
    )


@router.get("/requests/{request_id}")
def get_request(
    request_id: str,
    db: Session = Depends(get_session),
) -> Response:
    """查询单条记录"""
    result = db.execute(
        _capture_query("SELECT * FROM plugin.intercepted_requests WHERE request_id = :request_id"),
        {"request_id": request_id},
    )
    row = result.first()

    if not row:
        raise HTTPException(status_code=404, detail="Request not found")

    req = dict(row._mapping)

    # 转换 JSON 字段
    for field in ["request_headers", "request_body", "response_headers", "response_body", "business_context", "pagination"]:
        if req.get(field) and isinstance(req[field], str):
            try:
                req[field] = json.loads(req[field])
            except json.JSONDecodeError:
                pass

    return JSONResponse(content={"request": _serialize_config(req)})
