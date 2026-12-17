"""POST /plugin-logs：插件运行时日志上传端点。"""


from __future__ import annotations


import json
import logging
import sys

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session


# ═════════════════════════════════════════════════════════════════════
# SPU 实际 ROI 看板（D6/D7/D8，2026-09-07）
# ═════════════════════════════════════════════════════════════════════

from tts_erp_v2.analytics.cockpit import router as cockpit_router  # noqa: F401 — re-export
from tts_erp_v2.analytics.spu_roi import roi_router  # noqa: F401 — re-export


from ._models import PluginLogsRequest, _raw_body
from ._protocol import (
    _audit_and_error,
    _error_response,
    _key_prefix,
    _log_ingest_event,
    _request_id_from_headers,
    _sanitize_pydantic_errors,
    _scopes,
    scope_grants,
)
from ._router import router


# ═════════════════════════════════════════════════════════════════════
# Plugin logs upload
# ═════════════════════════════════════════════════════════════════════

_PATH_PLUGIN_LOGS = "/v2/analytics/sync/plugin-logs"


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
