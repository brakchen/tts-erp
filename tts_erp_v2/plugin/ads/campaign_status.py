"""Current campaign observations, separate from daily advertising cost facts."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

CAMPAIGN_ENDPOINTS = frozenset(
    {
        "/oec_ads/shopping/v1/oec/stat/post_campaign_list",
        "/oec_ads/shopping/v1/oec/stat/post_campaign_list_v2",
    }
)
STALE_AFTER = timedelta(minutes=20)
MAX_CLOCK_SKEW = timedelta(minutes=5)
_STATUS_FIELDS = ("campaign_primary_status", "campaign_status", "campaign_opt_status")


class InvalidCampaignSnapshot(ValueError):
    """A page is not a successful, complete campaign observation."""


def _scalar(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise InvalidCampaignSnapshot(f"{field} must be a string or integer")
    return str(value).strip() or None


def _source_row(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        result = {key: value for key, value in row.items() if key != "stat_data"}
        cells = row.get("stat_data", [])
    elif isinstance(row, list):
        result = {}
        cells = row
    else:
        raise InvalidCampaignSnapshot(
            "response campaign rows must be objects or cell arrays"
        )
    if not isinstance(cells, list):
        raise InvalidCampaignSnapshot("stat_data must be an array")
    seen_cells: set[str] = set()
    for cell in cells:
        if (
            not isinstance(cell, dict)
            or not isinstance(cell.get("name"), str)
            or "data" not in cell
        ):
            raise InvalidCampaignSnapshot("campaign cells require name and data")
        name = cell["name"]
        if name in seen_cells or (name in result and result[name] != cell["data"]):
            raise InvalidCampaignSnapshot(
                "campaign cells contain duplicate or conflicting names"
            )
        seen_cells.add(name)
        result[cell["name"]] = cell["data"]
    return result


def validate_snapshot(
    *,
    endpoint: str,
    rows: list[dict[str, Any]],
    response: dict[str, Any],
    observed_at: datetime,
    snapshot_id: str | None,
    page: int | None,
    page_count: int | None,
    now: datetime,
) -> list[dict[str, Any]]:
    if endpoint not in CAMPAIGN_ENDPOINTS:
        raise InvalidCampaignSnapshot(
            "campaignSnapshot requires a campaign-list endpoint"
        )
    if not snapshot_id or not snapshot_id.strip() or page is None or page_count is None:
        raise InvalidCampaignSnapshot("snapshotId, page and pageCount are required")
    if (
        page < 1
        or page_count < 0
        or page > max(1, page_count)
        or (page_count == 0 and rows)
    ):
        raise InvalidCampaignSnapshot("invalid campaign snapshot pagination")
    if observed_at > now + MAX_CLOCK_SKEW:
        raise InvalidCampaignSnapshot(
            "createdAt must not be more than 5 minutes in the future"
        )
    status = response.get("status")
    body = response.get("body")
    if (
        isinstance(status, bool)
        or not isinstance(status, int)
        or not 200 <= status < 300
    ):
        raise InvalidCampaignSnapshot("source HTTP response must be successful")
    if (
        not isinstance(body, dict)
        or isinstance(body.get("code"), bool)
        or body.get("code") not in (0, "0")
    ):
        raise InvalidCampaignSnapshot("source response.code must be 0")
    data = body.get("data")
    if not isinstance(data, dict):
        raise InvalidCampaignSnapshot("source response.data is required")
    source_rows = data.get("table_v2") if "table_v2" in data else data.get("table")
    if not isinstance(source_rows, list) or len(source_rows) != len(rows):
        raise InvalidCampaignSnapshot(
            "rows must contain the complete source table/table_v2 page"
        )
    normalized = []
    seen: set[str] = set()
    for index, (row, original) in enumerate(zip(rows, source_rows, strict=True)):
        source = _source_row(original)
        campaign_id = _scalar(row.get("campaign_id"), "campaign_id")
        fields = {key: _scalar(row.get(key), key) for key in _STATUS_FIELDS}
        if not campaign_id or campaign_id in seen or not any(fields.values()):
            raise InvalidCampaignSnapshot(
                f"rows[{index}] requires a unique campaign_id and a status"
            )
        for key in ("campaign_id", *_STATUS_FIELDS):
            if _scalar(row.get(key), key) != _scalar(source.get(key), key):
                raise InvalidCampaignSnapshot(
                    f"rows[{index}].{key} differs from the source response"
                )
        seen.add(campaign_id)
        normalized.append(
            {
                "campaign_id": campaign_id,
                "campaign_name": _scalar(row.get("campaign_name"), "campaign_name"),
                "raw_primary_status": fields["campaign_primary_status"],
                "raw_status": fields["campaign_status"],
                "raw_opt_status": fields["campaign_opt_status"],
                "raw_data": row,
            }
        )
    return normalized


_UPSERT = text("""
INSERT INTO plugin.ad_campaigns (
    seller_id, advertiser_id, campaign_id, campaign_name,
    raw_primary_status, raw_status, raw_opt_status, raw_data,
    observed_at, received_at, source_endpoint, snapshot_id
) VALUES (
    :seller_id, :advertiser_id, :campaign_id, :campaign_name,
    :raw_primary_status, :raw_status, :raw_opt_status, CAST(:raw_data AS jsonb),
    :observed_at, :received_at, :source_endpoint, :snapshot_id
)
ON CONFLICT (seller_id, advertiser_id, campaign_id) DO UPDATE SET
    campaign_name = EXCLUDED.campaign_name,
    raw_primary_status = EXCLUDED.raw_primary_status,
    raw_status = EXCLUDED.raw_status,
    raw_opt_status = EXCLUDED.raw_opt_status,
    raw_data = EXCLUDED.raw_data,
    observed_at = EXCLUDED.observed_at,
    received_at = EXCLUDED.received_at,
    source_endpoint = EXCLUDED.source_endpoint,
    snapshot_id = EXCLUDED.snapshot_id
WHERE EXCLUDED.observed_at > ad_campaigns.observed_at
""")


def upsert_campaign_snapshot(
    sess: Session,
    *,
    seller_id: str,
    advertiser_id: str,
    endpoint: str,
    method: str,
    rows: list[dict[str, Any]],
    request: dict[str, Any],
    response: dict[str, Any],
    created_at: datetime,
    snapshot_id: str | None,
    page: int | None,
    page_count: int | None,
    request_id: str | None,
    source: str,
) -> None:
    from tts_erp_v2.plugin.ads.repository import (
        SQL_INSERT_RAW_LOG,
        _ad_raw_log_params,
    )

    received_at = datetime.now(UTC)
    normalized = validate_snapshot(
        endpoint=endpoint,
        rows=rows,
        response=response,
        observed_at=created_at,
        snapshot_id=snapshot_id,
        page=page,
        page_count=page_count,
        now=received_at,
    )
    for row in normalized:
        sess.execute(
            _UPSERT,
            {
                **row,
                "raw_data": json.dumps(row["raw_data"], ensure_ascii=False),
                "seller_id": seller_id,
                "advertiser_id": advertiser_id,
                "observed_at": created_at,
                "received_at": received_at,
                "source_endpoint": endpoint,
                "snapshot_id": snapshot_id,
            },
        )
    # Keep the exact HTTP exchange and its page identity together. This archive
    # and every accepted observation commit atomically; absent plans are untouched.
    # Reuse the shared binder so new ad_raw_log columns (such as
    # empty_table_success) cannot be omitted from this writer.
    # campaignSnapshot is not daily, so the flag is stored as NULL.
    sess.execute(
        text(SQL_INSERT_RAW_LOG),
        _ad_raw_log_params(
            seller_id=seller_id,
            advertiser_id=advertiser_id,
            endpoint=endpoint,
            campaign_id=None,
            product_id=None,
            kind="campaignSnapshot",
            day=None,
            request_url=request.get("url", ""),
            request_method=method,
            request_body={
                **request,
                "snapshot": {
                    "snapshotId": snapshot_id,
                    "page": page,
                    "pageCount": page_count,
                },
            },
            response_status=response["status"],
            response_body=response,
            created_at=created_at,
            request_id=request_id,
            source=source,
        ),
    )
    if page == page_count and request.get("collector", {}).get("generation") is not None:
        from tts_erp_v2.plugin.ads.leases import mark_success
        mark_success(sess, {"seller":seller_id,"advertiser":advertiser_id}, "status")
    sess.commit()


def campaign_status_view(
    snapshot: Mapping[str, Any] | None, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """One server-owned interpretation; unknown source codes remain inspectable."""
    if not snapshot:
        return None
    primary = snapshot.get("raw_primary_status")
    status = snapshot.get("raw_status")
    if status == "campaign_disable":
        code, label = "paused", "已暂停"
    elif primary == "delete" or status == "campaign_delete":
        code, label = "deleted", "已删除"
    elif primary == "delivery_ok" and status == "campaign_delivery_ok":
        code, label = "active", "投放中"
    elif primary == "disable":
        code, label = "not_delivering", "未投放"
    else:
        code, label = "unknown", "未知状态"
    observed = snapshot["observed_at"]
    received = snapshot["received_at"]
    if isinstance(observed, str):
        observed = datetime.fromisoformat(observed)
    if isinstance(received, str):
        received = datetime.fromisoformat(received)
    current_time = now or datetime.now(UTC)
    return {
        "code": code,
        "label": label,
        "detail": None
        if code in {"active", "paused", "deleted"}
        else status or primary,
        "observedAt": observed.isoformat(),
        "receivedAt": received.isoformat(),
        "isStale": current_time - min(observed, received) > STALE_AFTER,
        "rawPrimaryStatus": primary,
        "rawStatus": status,
        "rawOptStatus": snapshot.get("raw_opt_status"),
    }


AD_DELIVERY_FILTERS = ("all", "active", "inactive")


def ad_delivery_filter_matches(code: str, ad_delivery: str) -> bool:
    """Whether one SPU delivery code passes the requested row filter.

    "active" keeps only SPUs currently delivering. "inactive" is its exact
    complement — not delivering, never linked, or linked but not yet
    observed — so "all" is always "active" + "inactive" with no SPU left
    between them. The per-SPU code itself stays owned by
    spu_ad_delivery_view.
    """
    if ad_delivery == "all":
        return True
    if ad_delivery == "active":
        return code == "active"
    if ad_delivery == "inactive":
        return code != "active"
    raise ValueError(f"unsupported ad_delivery filter: {ad_delivery}")


def spu_ad_delivery_view(
    snapshots: Iterable[Mapping[str, Any] | None], *, now: datetime | None = None
) -> dict[str, Any]:
    """Aggregate one SPU's linked campaigns into a single delivery indicator.

    ``snapshots`` carries one entry per linked campaign; a ``None`` entry marks
    a linked campaign whose state was never observed. Per-campaign raw-code
    interpretation stays with :func:`campaign_status_view`; this aggregation
    only composes it and never re-implements the mapping. A linked product's
    latest explicit ``excluded`` status overrides that campaign for this SPU;
    an hourly row without any membership evidence cannot confirm delivery.
    """
    snaps = list(snapshots)
    linked = len(snaps)
    current = now or datetime.now(UTC)
    observed = []
    for snapshot in snaps:
        view = campaign_status_view(snapshot, now=current)
        if view is not None:
            status = snapshot.get("product_status") if snapshot is not None else None
            if status == "excluded":
                view = {**view, "code": "excluded", "label": "已移除", "detail": None}
            elif status != "available" and snapshot is not None and snapshot.get("source_kind") == "today":
                continue
            observed.append(view)
    if not observed:
        return {
            "code": "unobserved" if linked else "none",
            "label": "尚未同步" if linked else "无投放记录",
            "detail": None,
            "activeCampaignCount": 0,
            "linkedCampaignCount": linked,
            "observedCampaignCount": 0,
            "observedAt": None,
            "isStale": False,
        }
    active = [v for v in observed if v["code"] == "active"]
    freshest = max(observed, key=lambda v: v["observedAt"])
    base: dict[str, Any] = {
        "activeCampaignCount": len(active),
        "linkedCampaignCount": linked,
        "observedCampaignCount": len(observed),
        "observedAt": freshest["observedAt"],
        "isStale": freshest["isStale"],
    }
    if active:
        return {"code": "active", "label": "投放中", "detail": None, **base}
    counts: dict[str, int] = {}
    labels: dict[str, str] = {}
    for v in observed:
        counts[v["code"]] = counts.get(v["code"], 0) + 1
        labels[v["code"]] = v["label"]
    detail = "、".join(f"{labels[code]}×{counts[code]}" for code in counts)
    return {"code": "inactive", "label": "未投放", "detail": detail, **base}
