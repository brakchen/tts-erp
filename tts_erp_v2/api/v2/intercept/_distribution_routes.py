"""拦截配置下发与数据同步路由：插件拉取配置、插件上报拦截请求。"""


from __future__ import annotations

import hashlib
import json

from fastapi import Depends, HTTPException, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session

from ._base import SUPPORTED_PROTOCOL_VERSIONS, log, router
from ._helpers import (
    _compute_url_hash,
    _extract_seller_id_from_url,
    _jsonb_parameter,
    _serialize_config,
)
from ._schemas import InterceptSyncRequest

# ─── Config Distribution (readonly) ──────────────────────────────────


@router.get("/config")
def get_config_for_plugin(
    db: Session = Depends(get_session),
) -> Response:
    """配置下发（插件用）"""
    result = db.execute(
        text(
            "SELECT * FROM plugin.intercept_configs WHERE enabled = true ORDER BY id"
        )
    )
    configs = [dict(row._mapping) for row in result]

    # 转换 JSON 字段
    for config in configs:
        if config.get("tags") and isinstance(config["tags"], str):
            try:
                config["tags"] = json.loads(config["tags"])
            except json.JSONDecodeError:
                config["tags"] = []

    # 计算配置版本（基于配置内容的哈希）
    config_hash = hashlib.sha256(
        json.dumps(configs, sort_keys=True, default=str).encode()
    ).hexdigest()
    version = int(config_hash[:8], 16) % 1000000

    return JSONResponse(
        content={
            "version": version,
            "configs": [_serialize_config(c) for c in configs],
        }
    )


# ─── Data Sync (readwrite) ───────────────────────────────────────────


@router.post("/sync")
def sync_intercepted_requests(
    body: InterceptSyncRequest,
    db: Session = Depends(get_session),
) -> Response:
    """数据同步（插件用）"""
    if body.protocol_version not in SUPPORTED_PROTOCOL_VERSIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported protocol version: {body.protocol_version}",
        )

    accepted = 0
    inserted = 0
    rejected = 0
    errors = []

    # 插入请求记录
    for i, req in enumerate(body.requests):
        try:
            url_hash = _compute_url_hash(req.url)

            with db.begin_nested():
                insert_result = db.execute(
                    text(
                        """
                        INSERT INTO plugin.intercepted_requests (
                            request_id, trace_id, session_id, method, url, url_hash,
                            endpoint_path, endpoint_host, is_whitelisted, matched_config_id,
                            request_headers, request_body, response_status, response_status_text,
                            response_headers, response_body, duration_ms, error_type, error_message,
                            seller_id, advertiser_id, business_context, pagination, captured_at
                        ) VALUES (
                            :request_id, :trace_id, :session_id, :method, :url, :url_hash,
                            :endpoint_path, :endpoint_host, :is_whitelisted, :matched_config_id,
                            :request_headers, :request_body, :response_status, :response_status_text,
                            :response_headers, :response_body, :duration_ms, :error_type, :error_message,
                            :seller_id, :advertiser_id, :business_context, :pagination, :captured_at
                        )
                        ON CONFLICT (request_id) DO NOTHING
                        RETURNING request_id
                        """
                    ),
                    {
                        "request_id": req.request_id,
                        "trace_id": req.trace_id,
                        "session_id": req.session_id,
                        "method": req.method,
                        "url": req.url,
                        "url_hash": url_hash,
                        "endpoint_path": req.endpoint_path,
                        "endpoint_host": req.endpoint_host,
                        "is_whitelisted": req.is_whitelisted,
                        "matched_config_id": req.matched_config_id,
                        "request_headers": _jsonb_parameter(req.request_headers),
                        "request_body": _jsonb_parameter(req.request_body),
                        "response_status": req.response_status,
                        "response_status_text": req.response_status_text,
                        "response_headers": _jsonb_parameter(req.response_headers),
                        "response_body": _jsonb_parameter(req.response_body),
                        "duration_ms": req.duration_ms,
                        "error_type": req.error_type,
                        "error_message": req.error_message,
                        "seller_id": req.seller_id or _extract_seller_id_from_url(req.url),
                        "advertiser_id": req.advertiser_id,
                        "business_context": _jsonb_parameter(req.business_context),
                        "pagination": _jsonb_parameter(req.pagination),
                        "captured_at": req.captured_at,
                    },
                )
            accepted += 1
            inserted += 1 if insert_result.first() is not None else 0
        except Exception as e:
            rejected += 1
            errors.append({"index": i, "error": str(e)})

    # 会话统计只增加实际新插入的请求，避免重试/重复 request_id 造成膨胀。
    session_data = body.session
    db.execute(
        text(
            """
            INSERT INTO plugin.intercept_sessions (session_id, tab_id, tab_url, started_at, total_requests)
            VALUES (:session_id, :tab_id, :tab_url, :started_at, :total_requests)
            ON CONFLICT (session_id) DO UPDATE SET
                tab_id = EXCLUDED.tab_id,
                tab_url = EXCLUDED.tab_url,
                last_request_at = now(),
                total_requests = plugin.intercept_sessions.total_requests + EXCLUDED.total_requests
            """
        ),
        {
            "session_id": session_data.session_id,
            "tab_id": session_data.tab_id,
            "tab_url": session_data.tab_url,
            "started_at": session_data.started_at,
            "total_requests": inserted,
        },
    )

    # 更新同步游标
    cursor_key = (
        body.scope.seller_id
        or next((req.seller_id for req in body.requests if req.seller_id), "default")
    )
    try:
        cursor_total = db.execute(
            text(
                """
                INSERT INTO plugin.intercept_sync_cursors (cursor_key, last_synced_at, total_synced)
                VALUES (:cursor_key, now(), :total_synced)
                ON CONFLICT (cursor_key) DO UPDATE SET
                    last_synced_at = now(),
                    total_synced = plugin.intercept_sync_cursors.total_synced + EXCLUDED.total_synced
                RETURNING total_synced
                """
            ),
            {"cursor_key": cursor_key, "total_synced": inserted},
        ).scalar_one()
        # 请求、会话和游标必须在同一事务中提交，避免游标永久落后。
        db.commit()
    except Exception:
        db.rollback()
        raise

    log.info(
        f"Synced intercepted requests: {accepted} accepted, {inserted} inserted, {rejected} rejected"
    )

    return JSONResponse(
        content={
            "accepted": accepted,
            "inserted": inserted,
            "rejected": rejected,
            "errors": errors,
            "cursor": {
                "key": cursor_key,
                "totalSynced": cursor_total,
            },
        }
    )
