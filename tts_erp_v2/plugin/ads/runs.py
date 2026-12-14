"""Scope/day collection runs for advertising T+0 completeness and freshness."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.plugin.ads.leases import mark_success


class InvalidAdRun(ValueError):
    code = "RUN_CONFLICT"


class RunNotFound(InvalidAdRun):
    code = "RUN_NOT_FOUND"


class RunIncomplete(InvalidAdRun):
    code = "RUN_INCOMPLETE"


def start_today_run(
    sess: Session,
    *,
    seller_id: str,
    advertiser_id: str,
    snapshot_id: str,
    endpoint: str,
    day: date,
    observed_at: datetime,
    listed_campaign_count: int,
    selected_campaign_ids: list[str],
    instance_id: UUID | None = None,
    generation: int | None = None,
) -> dict[str, Any]:
    selected = sorted(selected_campaign_ids)
    if endpoint != "/oec_ads/shopping/v1/oec/stat/post_product_list":
        raise InvalidAdRun("today runs support only post_product_list")
    if len(set(selected)) != len(selected) or any(
        not item.strip() for item in selected
    ):
        raise InvalidAdRun("selectedCampaignIds must contain unique non-empty IDs")
    if listed_campaign_count < 0 or len(selected) > listed_campaign_count:
        raise InvalidAdRun(
            "listedCampaignCount is smaller than the selected campaign set"
        )
    params = {
        "snapshot_id": snapshot_id,
        "seller_id": seller_id,
        "advertiser_id": advertiser_id,
        "endpoint": endpoint,
        "day": day,
        "started_observed_at": observed_at,
        "observed_at": observed_at,
        "listed_campaign_count": listed_campaign_count,
        "selected_campaign_ids": selected,
        "instance_id": instance_id,
        "lease_generation": generation,
    }
    sess.execute(
        text(
            """
            INSERT INTO plugin.ad_sync_runs (
                snapshot_id, seller_id, advertiser_id, endpoint, day,
                started_observed_at, observed_at,
                listed_campaign_count, selected_campaign_ids, instance_id, lease_generation
            ) VALUES (
                :snapshot_id, :seller_id, :advertiser_id, :endpoint, :day,
                :started_observed_at, :observed_at,
                :listed_campaign_count, CAST(:selected_campaign_ids AS JSONB), :instance_id, :lease_generation
            ) ON CONFLICT (snapshot_id) DO NOTHING
            """
        ),
        {**params, "selected_campaign_ids": json.dumps(selected)},
    )
    row = sess.execute(
        text(
            "SELECT * FROM plugin.ad_sync_runs WHERE snapshot_id = :snapshot_id FOR UPDATE"
        ),
        {"snapshot_id": snapshot_id},
    ).one()
    if row.superseded_at is not None or row.lease_generation != generation:
        raise InvalidAdRun("collection run was superseded")
    if generation is not None and row.instance_id != instance_id:
        raise InvalidAdRun("different collector")
    if generation is not None and row.completed_at is None:
        sess.execute(
            text("""
            UPDATE plugin.ad_collection_leases SET task_success_at=task_success_at - 'today'
            WHERE seller_id=:seller_id AND advertiser_id=:advertiser_id
        """),
            params,
        )
    for field in (
        "seller_id",
        "advertiser_id",
        "endpoint",
        "day",
        "started_observed_at",
        "listed_campaign_count",
        "selected_campaign_ids",
    ):
        if getattr(row, field) != params[field]:
            raise InvalidAdRun(
                "snapshotId already identifies a different collection run"
            )
    sess.commit()
    return dict(row._mapping)


def complete_today_run(
    sess: Session,
    *,
    seller_id: str,
    advertiser_id: str,
    snapshot_id: str,
    observed_at: datetime,
    generation: int | None = None,
) -> dict[str, Any]:
    row = sess.execute(
        text(
            "SELECT * FROM plugin.ad_sync_runs WHERE snapshot_id = :snapshot_id FOR UPDATE"
        ),
        {"snapshot_id": snapshot_id},
    ).first()
    if row is None or row.seller_id != seller_id or row.advertiser_id != advertiser_id:
        raise RunNotFound("today run was not found in the requested scope")
    if row.superseded_at is not None or row.lease_generation != generation:
        raise InvalidAdRun("collection run was superseded")
    if observed_at < row.started_observed_at:
        raise InvalidAdRun(
            "complete observedAt cannot precede the run start observation"
        )
    if row.completed_at is not None:
        if row.observed_at != observed_at:
            raise InvalidAdRun("completed run cannot change observedAt")
        sess.commit()
        return dict(row._mapping)

    selected = list(row.selected_campaign_ids)
    if selected:
        complete_count = sess.execute(
            text(
                """
                SELECT count(*) FROM plugin.ad_sync_snapshots
                WHERE seller_id = :seller_id AND advertiser_id = :advertiser_id
                  AND endpoint = :endpoint AND day = :day
                  AND last_kind = 'today' AND last_snapshot_id = :snapshot_id
                  AND campaign_id = ANY(:campaign_ids)
                """
            ),
            {
                "seller_id": seller_id,
                "advertiser_id": advertiser_id,
                "endpoint": row.endpoint,
                "day": row.day,
                "snapshot_id": snapshot_id,
                "campaign_ids": selected,
            },
        ).scalar_one()
        if complete_count != len(selected):
            raise RunIncomplete("not every selected campaign has a complete snapshot")

    completed = sess.execute(
        text(
            """
            UPDATE plugin.ad_sync_runs
            SET observed_at = :observed_at, completed_at = now(), updated_at = now()
            WHERE snapshot_id = :snapshot_id
            RETURNING *
            """
        ),
        {"snapshot_id": snapshot_id, "observed_at": observed_at},
    ).one()
    if generation is not None:
        mark_success(sess, {"seller": seller_id, "advertiser": advertiser_id}, "today")
    sess.commit()
    return dict(completed._mapping)


__all__ = [
    "InvalidAdRun",
    "RunIncomplete",
    "RunNotFound",
    "complete_today_run",
    "start_today_run",
]
