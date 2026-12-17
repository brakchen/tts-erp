"""collection lease 与 today-runs 台账端点（开始 / 完成）及 run 行序列化。"""


from __future__ import annotations


import uuid
from typing import Any

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.plugin.ads import leases


# ═════════════════════════════════════════════════════════════════════
# SPU 实际 ROI 看板（D6/D7/D8，2026-09-07）
# ═════════════════════════════════════════════════════════════════════

from tts_erp_v2.analytics.cockpit import router as cockpit_router  # noqa: F401 — re-export
from tts_erp_v2.analytics.spu_roi import roi_router  # noqa: F401 — re-export


from ._leases import _generation, _lease_scope, _reject_stale, _today_run_error
from ._models import LeaseRequest, TodayRunCompleteRequest, TodayRunStartRequest
from ._protocol import (
    PROTOCOL_VERSION,
    _collector_metadata,
    _log_run_collector,
    _request_id_from_headers,
    _scopes,
    log,
    scope_grants,
)
from ._router import router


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
