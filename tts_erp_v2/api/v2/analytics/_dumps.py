"""POST /dumps（v4）：dump 入库与 campaignSnapshot 快照持久化。"""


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


from ._leases import _generation, _reject_stale
from ._models import DumpRequest, _raw_body
from ._protocol import (
    MAX_BODY_BYTES,
    _PATH_DUMPS,
    _audit_and_error,
    _collector_metadata,
    _error_response,
    _key_prefix,
    _log_ingest_event,
    _parse_content_length,
    _request_id_from_headers,
    _sanitize_pydantic_errors,
    _scopes,
    log,
    scope_grants,
)
from ._router import router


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
