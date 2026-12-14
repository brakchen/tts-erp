"""Transactional daily/today product snapshots and optional chunk assembly."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.plugin.ads.metrics import normalize_ad_metrics

PRODUCT_ENDPOINT = "/oec_ads/shopping/v1/oec/stat/post_product_list"
_CORE_METRIC_KEYS = frozenset(
    {
        "product_id",
        "mixed_real_cost",
        "onsite_roi2_shopping_sku",
        "onsite_roi2_shopping_value",
        "onsite_mixed_real_roi2_shopping",
    }
)


class InvalidAdSnapshot(ValueError):
    code = "INVALID_AD_SNAPSHOT"


class SnapshotConflict(InvalidAdSnapshot):
    code = "SNAPSHOT_CONFLICT"


@dataclass(frozen=True)
class SnapshotWriteResult:
    inserted: int
    row_count: int
    storage: str
    assembled: bool
    applied: bool
    snapshot_id: str
    observed_at: datetime


def _decimal_text(value: Decimal) -> str:
    if value.is_zero():
        return "0"
    return format(value.normalize(), "f")


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    return value


def _normalize_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        product = row.get("product_id")
        if (
            isinstance(product, bool)
            or not isinstance(product, (str, int))
            or not str(product).strip()
        ):
            raise InvalidAdSnapshot(f"rows[{index}].product_id is required")
        product_id = str(product).strip()
        if product_id in seen:
            raise InvalidAdSnapshot(f"rows[{index}].product_id is duplicated")
        seen.add(product_id)
        metrics = normalize_ad_metrics(row, row_index=index)
        normalized.append(
            {
                "product_id": product_id,
                **metrics,
                "metrics_extra": {
                    key: value
                    for key, value in row.items()
                    if key not in _CORE_METRIC_KEYS
                },
            }
        )
    normalized.sort(key=lambda row: row["product_id"])
    return normalized


def _payload_hash(rows: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        _json_value(rows),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _request_hash(rows: list[dict[str, Any]]) -> str:
    return _payload_hash(rows)


def _legacy_snapshot_id(
    *,
    seller_id: str,
    advertiser_id: str,
    endpoint: str,
    campaign_id: str,
    day: date,
    observed_at: datetime,
    payload_hash: str,
) -> str:
    identity = json.dumps(
        [
            seller_id,
            advertiser_id,
            endpoint,
            campaign_id,
            day.isoformat(),
            observed_at.isoformat(),
            payload_hash,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"legacy-{hashlib.sha256(identity.encode()).hexdigest()}"


def _validate_source(
    *,
    request: dict[str, Any],
    response: dict[str, Any],
    day: date,
) -> int | None:
    body = request.get("body")
    if not isinstance(body, dict):
        raise InvalidAdSnapshot("request.body is required")
    if (
        body.get("start_time") != day.isoformat()
        or body.get("end_time") != day.isoformat()
    ):
        raise InvalidAdSnapshot("request.body start_time/end_time must equal dump.day")
    status = response.get("status")
    if (
        isinstance(status, bool)
        or not isinstance(status, int)
        or not 200 <= status < 300
    ):
        raise InvalidAdSnapshot("source HTTP response must be successful")
    response_body = response.get("body")
    if not isinstance(response_body, dict):
        raise InvalidAdSnapshot("source response.body must be an object")
    if "code" in response_body and (
        isinstance(response_body.get("code"), bool)
        or response_body.get("code") not in (0, "0")
    ):
        raise InvalidAdSnapshot("source response.code must be 0")
    data = response_body.get("data")
    if not isinstance(data, dict):
        raise InvalidAdSnapshot("source response.data must be an object")
    pagination = data.get("pagination")
    total_count = (
        pagination.get("total_count") if isinstance(pagination, dict) else None
    )
    if total_count is None:
        total_count = data.get("total_count")
    if total_count is not None and (
        isinstance(total_count, bool)
        or not isinstance(total_count, int)
        or total_count < 0
    ):
        raise InvalidAdSnapshot("source total_count must be a non-negative integer")
    return total_count


_STATE_KEY = """
    seller_id = :seller_id AND advertiser_id = :advertiser_id
    AND endpoint = :endpoint AND campaign_id = :campaign_id AND day = :day
"""

_SELECT_STATE = f"""
SELECT last_kind, last_snapshot_id, last_request_id, observed_at,
       received_at, last_replay_at, row_count, payload_hash
FROM plugin.ad_sync_snapshots
WHERE {_STATE_KEY}
FOR UPDATE
"""

_UPSERT_STATE = """
INSERT INTO plugin.ad_sync_snapshots (
    seller_id, advertiser_id, endpoint, campaign_id, day,
    last_kind, last_snapshot_id, last_request_id, observed_at,
    row_count, payload_hash
) VALUES (
    :seller_id, :advertiser_id, :endpoint, :campaign_id, :day,
    :kind, :snapshot_id, :request_id, :observed_at, :row_count, :payload_hash
)
ON CONFLICT (seller_id, advertiser_id, endpoint, campaign_id, day) DO UPDATE SET
    last_kind = EXCLUDED.last_kind,
    last_snapshot_id = EXCLUDED.last_snapshot_id,
    last_request_id = EXCLUDED.last_request_id,
    observed_at = EXCLUDED.observed_at,
    received_at = now(),
    last_replay_at = NULL,
    row_count = EXCLUDED.row_count,
    payload_hash = EXCLUDED.payload_hash
WHERE ad_sync_snapshots.observed_at < EXCLUDED.observed_at
"""

_UPSERT_FACT = """
INSERT INTO plugin.ad_daily (
    seller_id, advertiser_id, endpoint, campaign_id, product_id, day,
    mixed_real_cost, onsite_roi2_shopping_sku, onsite_roi2_shopping_value,
    onsite_mixed_real_roi2_shopping, metrics_extra,
    observed_at, source_kind, snapshot_id, created_at
) VALUES (
    :seller_id, :advertiser_id, :endpoint, :campaign_id, :product_id, :day,
    :mixed_real_cost, :onsite_roi2_shopping_sku, :onsite_roi2_shopping_value,
    :onsite_mixed_real_roi2_shopping, CAST(:metrics_extra AS JSONB),
    :observed_at, :source_kind, :snapshot_id, :created_at
)
ON CONFLICT ON CONSTRAINT uq_ad_daily DO UPDATE SET
    mixed_real_cost = EXCLUDED.mixed_real_cost,
    onsite_roi2_shopping_sku = EXCLUDED.onsite_roi2_shopping_sku,
    onsite_roi2_shopping_value = EXCLUDED.onsite_roi2_shopping_value,
    -- Older hourly clients omit both fields. Never carry a ratio across a
    -- change to its inputs or derive a replacement for the source value.
    onsite_mixed_real_roi2_shopping = CASE
        WHEN EXCLUDED.source_kind = 'today'
         AND EXCLUDED.onsite_mixed_real_roi2_shopping IS NULL
         AND ad_daily.mixed_real_cost = EXCLUDED.mixed_real_cost
         AND ad_daily.onsite_roi2_shopping_value = EXCLUDED.onsite_roi2_shopping_value
        THEN ad_daily.onsite_mixed_real_roi2_shopping
        ELSE EXCLUDED.onsite_mixed_real_roi2_shopping
    END,
    metrics_extra = CASE
        WHEN EXCLUDED.source_kind = 'today'
         AND COALESCE(btrim(EXCLUDED.metrics_extra ->> 'product_status'), '') IN ('', '-', '--')
         AND ad_daily.metrics_extra ->> 'product_status' IN ('available', 'excluded', 'unavailable')
        THEN EXCLUDED.metrics_extra || jsonb_build_object(
            'product_status', ad_daily.metrics_extra -> 'product_status'
        )
        ELSE EXCLUDED.metrics_extra
    END,
    observed_at = EXCLUDED.observed_at,
    source_kind = EXCLUDED.source_kind,
    snapshot_id = EXCLUDED.snapshot_id,
    updated_at = now()
WHERE COALESCE(ad_daily.observed_at, ad_daily.created_at) < EXCLUDED.observed_at
RETURNING id
"""

_UPDATE_FACT_METADATA = f"""
UPDATE plugin.ad_daily
SET observed_at = :observed_at,
    source_kind = :kind,
    snapshot_id = :snapshot_id,
    updated_at = now()
WHERE {_STATE_KEY}
  AND product_id = ANY(:product_ids)
  AND COALESCE(observed_at, created_at) < :observed_at
"""

_DELETE_PARTS = f"""
DELETE FROM plugin.ad_sync_snapshot_parts
WHERE snapshot_id = :snapshot_id AND {_STATE_KEY}
"""

_DELETE_OTHER_PARTS = f"""
DELETE FROM plugin.ad_sync_snapshot_parts
WHERE snapshot_id <> :snapshot_id AND {_STATE_KEY}
  AND observed_at <= :observed_at
"""


def _scope_params(
    *,
    seller_id: str,
    advertiser_id: str,
    endpoint: str,
    campaign_id: str,
    day: date,
) -> dict[str, Any]:
    return {
        "seller_id": seller_id,
        "advertiser_id": advertiser_id,
        "endpoint": endpoint,
        "campaign_id": campaign_id,
        "day": day,
    }


def _archive_raw(
    sess: Session,
    *,
    kind: str,
    snapshot_id: str,
    chunk_index: int,
    chunk_count: int,
    rows: list[dict[str, Any]],
    request_url: str,
    request_method: str,
    request_body: dict[str, Any],
    response_status: int | None,
    response_body: dict[str, Any],
    created_at: datetime,
    request_id: str | None,
    source: str | None,
    scope: dict[str, Any],
) -> None:
    from tts_erp_v2.plugin.ads.repository import SQL_INSERT_RAW_LOG, _ad_raw_log_params

    sess.execute(
        text(SQL_INSERT_RAW_LOG),
        _ad_raw_log_params(
            **scope,
            product_id=rows[0].get("product_id") if rows else None,
            kind=kind,
            request_url=request_url,
            request_method=request_method,
            request_body={
                **request_body,
                "snapshot": {
                    "snapshotId": snapshot_id,
                    "chunkIndex": chunk_index,
                    "chunkCount": chunk_count,
                },
            },
            response_status=response_status,
            response_body=response_body,
            created_at=created_at,
            request_id=request_id,
            source=source,
        ),
    )


def _apply_snapshot(
    sess: Session,
    *,
    kind: str,
    snapshot_id: str,
    request_id: str | None,
    observed_at: datetime,
    normalized: list[dict[str, Any]],
    payload_hash: str,
    state: Any,
    scope: dict[str, Any],
) -> int:
    if state is not None and state.last_snapshot_id == snapshot_id:
        if state.payload_hash != payload_hash:
            raise SnapshotConflict(
                "snapshotId already identifies different complete rows"
            )
        sess.execute(
            text(
                "UPDATE plugin.ad_sync_snapshots SET last_replay_at = now() "
                f"WHERE {_STATE_KEY}"
            ),
            scope,
        )
        return 0
    if state is not None and observed_at <= state.observed_at:
        return 0

    sess.execute(
        text(_UPSERT_STATE),
        {
            **scope,
            "kind": kind,
            "snapshot_id": snapshot_id,
            "request_id": request_id,
            "observed_at": observed_at,
            "row_count": len(normalized),
            "payload_hash": payload_hash,
        },
    )
    if not normalized:
        return 0
    # A daily reconciliation must replace fields carried forward by a today
    # upload even if the two raw payloads have the same hash.
    if (
        state is not None
        and state.last_kind == kind
        and state.payload_hash == payload_hash
    ):
        result = sess.execute(
            text(_UPDATE_FACT_METADATA),
            {
                **scope,
                "observed_at": observed_at,
                "kind": kind,
                "snapshot_id": snapshot_id,
                "product_ids": [row["product_id"] for row in normalized],
            },
        )
        return result.rowcount

    params = [
        {
            **scope,
            "product_id": row["product_id"],
            "mixed_real_cost": row["mixed_real_cost"],
            "onsite_roi2_shopping_sku": row["onsite_roi2_shopping_sku"],
            "onsite_roi2_shopping_value": row["onsite_roi2_shopping_value"],
            "onsite_mixed_real_roi2_shopping": row["onsite_mixed_real_roi2_shopping"],
            "metrics_extra": json.dumps(row["metrics_extra"], ensure_ascii=False),
            "observed_at": observed_at,
            "source_kind": kind,
            "snapshot_id": snapshot_id,
            "created_at": observed_at,
        }
        for row in normalized
    ]
    result = sess.execute(text(_UPSERT_FACT), params)
    return result.rowcount


def ingest_ad_snapshot(
    sess: Session,
    *,
    seller_id: str,
    advertiser_id: str,
    endpoint: str,
    campaign_id: str,
    day: date,
    kind: str,
    snapshot_id: str | None,
    rows: list[dict[str, Any]],
    request_url: str,
    request_method: str,
    request_body: dict[str, Any],
    response_status: int | None,
    response_body: dict[str, Any],
    created_at: datetime,
    request_id: str | None,
    source: str | None,
    chunk_index: int = 1,
    chunk_count: int = 1,
    snapshot_request_id: str | None = None,
    validate_source: bool = True,
) -> SnapshotWriteResult:
    if kind not in {"daily", "today"}:
        raise InvalidAdSnapshot("kind must be daily or today")
    if kind == "today" and endpoint != PRODUCT_ENDPOINT:
        raise InvalidAdSnapshot("today supports only post_product_list")
    if chunk_count < 1 or chunk_index < 1 or chunk_index > chunk_count:
        raise InvalidAdSnapshot("invalid chunkIndex/chunkCount")
    if chunk_count > 1 and not (snapshot_id or snapshot_request_id):
        raise InvalidAdSnapshot("chunked snapshots require snapshotId or requestId")

    normalized_chunk = _normalize_rows(rows)
    chunk_hash = _request_hash(normalized_chunk)
    total_count = (
        _validate_source(request=request_body, response=response_body, day=day)
        if validate_source
        else None
    )
    scope = _scope_params(
        seller_id=seller_id,
        advertiser_id=advertiser_id,
        endpoint=endpoint,
        campaign_id=campaign_id,
        day=day,
    )
    lock_identity = json.dumps(
        list(scope.values()), ensure_ascii=False, separators=(",", ":"), default=str
    )
    sess.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:identity, 0))"),
        {"identity": lock_identity},
    )
    state = sess.execute(text(_SELECT_STATE), scope).first()

    full_hash = chunk_hash if chunk_count == 1 else None
    resolved_snapshot_id = snapshot_id or snapshot_request_id
    if resolved_snapshot_id is None and full_hash is not None:
        resolved_snapshot_id = _legacy_snapshot_id(
            **scope,
            observed_at=created_at,
            payload_hash=full_hash,
        )
    assert resolved_snapshot_id is not None

    legacy_observed_at = None
    if state is None:
        legacy_observed_at = sess.execute(
            text(
                "SELECT max(COALESCE(observed_at, created_at)) FROM plugin.ad_daily "
                f"WHERE {_STATE_KEY}"
            ),
            scope,
        ).scalar_one()
    boundary = state.observed_at if state is not None else legacy_observed_at
    superseded_today = (
        kind == "today"
        and (state is None or state.last_snapshot_id != resolved_snapshot_id)
        and boundary is not None
        and created_at <= boundary
    )
    stale_legacy = (
        state is None
        and legacy_observed_at is not None
        and created_at <= legacy_observed_at
    )
    if superseded_today or stale_legacy:
        _archive_raw(
            sess,
            kind=kind,
            snapshot_id=resolved_snapshot_id,
            chunk_index=chunk_index,
            chunk_count=chunk_count,
            rows=rows,
            request_url=request_url,
            request_method=request_method,
            request_body=request_body,
            response_status=response_status,
            response_body=response_body,
            created_at=created_at,
            request_id=request_id,
            source=source,
            scope=scope,
        )
        sess.commit()
        raw_only = kind == "today"
        return SnapshotWriteResult(
            inserted=0,
            row_count=len(rows),
            storage=(
                "plugin.ad_raw_log"
                if raw_only
                else (
                    "plugin.ad_daily"
                    if chunk_count == 1
                    else "plugin.ad_sync_snapshot_parts"
                )
            ),
            assembled=False if raw_only else chunk_count == 1,
            applied=False,
            snapshot_id=resolved_snapshot_id,
            observed_at=created_at,
        )

    if chunk_count == 1:
        assert full_hash is not None
        if total_count is not None and total_count != len(normalized_chunk):
            raise InvalidAdSnapshot("complete rows do not match source total_count")
        _archive_raw(
            sess,
            kind=kind,
            snapshot_id=resolved_snapshot_id,
            chunk_index=1,
            chunk_count=1,
            rows=rows,
            request_url=request_url,
            request_method=request_method,
            request_body=request_body,
            response_status=response_status,
            response_body=response_body,
            created_at=created_at,
            request_id=request_id,
            source=source,
            scope=scope,
        )
        applied_before = state is None or (
            state.last_snapshot_id != resolved_snapshot_id
            and created_at > state.observed_at
        )
        inserted = _apply_snapshot(
            sess,
            kind=kind,
            snapshot_id=resolved_snapshot_id,
            request_id=request_id,
            observed_at=created_at,
            normalized=normalized_chunk,
            payload_hash=full_hash,
            state=state,
            scope=scope,
        )
        if applied_before:
            sess.execute(
                text(_DELETE_OTHER_PARTS),
                {
                    **scope,
                    "snapshot_id": resolved_snapshot_id,
                    "observed_at": created_at,
                },
            )
        sess.commit()
        return SnapshotWriteResult(
            inserted=inserted,
            row_count=len(rows),
            storage="plugin.ad_daily",
            assembled=True,
            applied=applied_before,
            snapshot_id=resolved_snapshot_id,
            observed_at=created_at,
        )

    existing_part = sess.execute(
        text(
            "SELECT chunk_count, observed_at, payload_hash, total_count "
            "FROM plugin.ad_sync_snapshot_parts "
            f"WHERE snapshot_id = :snapshot_id AND {_STATE_KEY} AND chunk_index = :chunk_index"
        ),
        {**scope, "snapshot_id": resolved_snapshot_id, "chunk_index": chunk_index},
    ).first()
    if existing_part is not None and (
        existing_part.chunk_count != chunk_count
        or existing_part.observed_at != created_at
        or existing_part.payload_hash != chunk_hash
        or existing_part.total_count != total_count
    ):
        raise SnapshotConflict("chunk identity already identifies different content")
    if request_id is not None:
        duplicate_request = sess.execute(
            text(
                "SELECT chunk_index FROM plugin.ad_sync_snapshot_parts "
                f"WHERE snapshot_id = :snapshot_id AND {_STATE_KEY} "
                "AND request_id = :request_id AND chunk_index <> :chunk_index LIMIT 1"
            ),
            {
                **scope,
                "snapshot_id": resolved_snapshot_id,
                "request_id": request_id,
                "chunk_index": chunk_index,
            },
        ).first()
        if duplicate_request is not None:
            raise InvalidAdSnapshot("requestId already identifies another chunk")
    if existing_part is None:
        sess.execute(
            text(
                "INSERT INTO plugin.ad_sync_snapshot_parts ("
                "snapshot_id, seller_id, advertiser_id, endpoint, campaign_id, day, "
                "chunk_index, chunk_count, observed_at, request_id, payload_hash, rows, "
                "total_count"
                ") VALUES ("
                ":snapshot_id, :seller_id, :advertiser_id, :endpoint, :campaign_id, :day, "
                ":chunk_index, :chunk_count, :observed_at, :request_id, :payload_hash, "
                "CAST(:rows AS JSONB), :total_count)"
            ),
            {
                **scope,
                "snapshot_id": resolved_snapshot_id,
                "chunk_index": chunk_index,
                "chunk_count": chunk_count,
                "observed_at": created_at,
                "request_id": request_id,
                "payload_hash": chunk_hash,
                "rows": json.dumps(rows, ensure_ascii=False),
                "total_count": total_count,
            },
        )
    _archive_raw(
        sess,
        kind=kind,
        snapshot_id=resolved_snapshot_id,
        chunk_index=chunk_index,
        chunk_count=chunk_count,
        rows=rows,
        request_url=request_url,
        request_method=request_method,
        request_body=request_body,
        response_status=response_status,
        response_body=response_body,
        created_at=created_at,
        request_id=request_id,
        source=source,
        scope=scope,
    )
    parts = sess.execute(
        text(
            "SELECT chunk_index, chunk_count, observed_at, rows, total_count "
            "FROM plugin.ad_sync_snapshot_parts "
            f"WHERE snapshot_id = :snapshot_id AND {_STATE_KEY} ORDER BY chunk_index"
        ),
        {**scope, "snapshot_id": resolved_snapshot_id},
    ).all()
    if len(parts) != chunk_count or [part.chunk_index for part in parts] != list(
        range(1, chunk_count + 1)
    ):
        sess.commit()
        return SnapshotWriteResult(
            inserted=0,
            row_count=len(rows),
            storage="plugin.ad_sync_snapshot_parts",
            assembled=False,
            applied=False,
            snapshot_id=resolved_snapshot_id,
            observed_at=created_at,
        )
    if any(
        part.chunk_count != chunk_count or part.observed_at != created_at
        for part in parts
    ):
        raise SnapshotConflict("all chunks must share chunkCount and observedAt")
    if any(part.total_count != total_count for part in parts):
        raise InvalidAdSnapshot("all chunks must declare the same total_count")
    combined_rows = [row for part in parts for row in part.rows]
    normalized = _normalize_rows(combined_rows)
    if total_count is not None and total_count != len(normalized):
        raise InvalidAdSnapshot("assembled rows do not match source total_count")
    payload_hash = _payload_hash(normalized)
    applied_before = state is None or (
        state.last_snapshot_id != resolved_snapshot_id
        and created_at > state.observed_at
    )
    inserted = _apply_snapshot(
        sess,
        kind=kind,
        snapshot_id=resolved_snapshot_id,
        request_id=request_id,
        observed_at=created_at,
        normalized=normalized,
        payload_hash=payload_hash,
        state=state,
        scope=scope,
    )
    if applied_before:
        sess.execute(
            text(_DELETE_OTHER_PARTS),
            {**scope, "snapshot_id": resolved_snapshot_id, "observed_at": created_at},
        )
    elif state is not None and state.last_snapshot_id != resolved_snapshot_id:
        sess.execute(
            text(_DELETE_PARTS), {**scope, "snapshot_id": resolved_snapshot_id}
        )
    sess.commit()
    return SnapshotWriteResult(
        inserted=inserted,
        row_count=len(rows),
        storage="plugin.ad_daily",
        assembled=True,
        applied=applied_before,
        snapshot_id=resolved_snapshot_id,
        observed_at=created_at,
    )


__all__ = [
    "PRODUCT_ENDPOINT",
    "InvalidAdSnapshot",
    "SnapshotConflict",
    "SnapshotWriteResult",
    "ingest_ad_snapshot",
]
