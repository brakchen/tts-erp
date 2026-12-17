"""collection lease / generation 防过期写闸（dumps、collection-lease 与 today-runs 共用）。"""


from __future__ import annotations

import re

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

# ═════════════════════════════════════════════════════════════════════
# SPU 实际 ROI 看板（D6/D7/D8，2026-09-07）
# ═════════════════════════════════════════════════════════════════════
from tts_erp_v2.analytics.cockpit import router as cockpit_router  # noqa: F401 — re-export
from tts_erp_v2.analytics.spu_roi import roi_router  # noqa: F401 — re-export
from tts_erp_v2.plugin.ads import leases

from ._models import ScopeIn
from ._protocol import (
    _audit_and_error,
    _collector_metadata,
    _key_prefix,
    _request_id_from_headers,
)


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
