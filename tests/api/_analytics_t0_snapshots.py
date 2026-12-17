"""T+0 / daily 快照语义：观察时间覆盖、祖先事实、legacy 落库与 ad_daily 刷新。"""


from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text

from tests.api._analytics_t0_support import (
    ADVERTISER,
    CAMPAIGN,
    DAY,
    ENDPOINT,
    SELLER,
    _dump,
    _one,
    _post,
    _row,
    _scalar,
)


def test_today_writes_ad_daily_and_replay_only_touches_replay_metadata(
    api_client, readwrite_key, db_engine
):
    body = _dump()
    first = _post(api_client, readwrite_key, body)
    assert first.status_code == 200, first.text
    assert first.json()["data"]["storage"] == "plugin.ad_daily"
    assert first.json()["data"]["assembled"] is True
    assert first.json()["data"]["applied"] is True
    assert first.json()["data"]["snapshotId"] == "TEST_t0_snapshot_1"
    assert (
        _scalar(
            db_engine,
            "SELECT source_kind FROM plugin.ad_daily WHERE seller_id = :s",
            s=SELLER,
        )
        == "today"
    )
    before = _one(
        db_engine,
        "SELECT observed_at, received_at, last_replay_at FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
        s=SELLER,
    )
    updated_before = _scalar(
        db_engine,
        "SELECT updated_at FROM plugin.ad_daily WHERE seller_id = :s",
        s=SELLER,
    )

    replay = _post(api_client, readwrite_key, body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["applied"] is False
    assert replay.json()["data"]["inserted"] == 0
    after = _one(
        db_engine,
        "SELECT observed_at, received_at, last_replay_at FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
        s=SELLER,
    )
    assert after.observed_at == before.observed_at
    assert after.received_at == before.received_at
    assert after.last_replay_at is not None
    assert (
        _scalar(
            db_engine,
            "SELECT updated_at FROM plugin.ad_daily WHERE seller_id = :s",
            s=SELLER,
        )
        == updated_before
    )
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_raw_log WHERE seller_id = :s",
            s=SELLER,
        )
        == 2
    )


def test_snapshot_conflict_old_observation_and_consecutive_hours(
    api_client, readwrite_key, db_engine
):
    assert (
        _post(api_client, readwrite_key, _dump(rows=[_row(cost="10.00")])).status_code
        == 200
    )
    newer = _dump(
        snapshot="TEST_t0_snapshot_2",
        observed="2026-12-13T04:00:00Z",
        rows=[_row(cost="25.00")],
    )
    assert _post(api_client, readwrite_key, newer).status_code == 200
    stale = _dump(
        snapshot="TEST_t0_snapshot_0",
        observed="2026-12-13T02:00:00Z",
        rows=[_row(cost="1.00")],
    )
    stale_response = _post(api_client, readwrite_key, stale)
    assert stale_response.status_code == 200
    assert stale_response.json()["data"]["applied"] is False
    conflict = _dump(
        snapshot="TEST_t0_snapshot_2",
        observed="2026-12-13T04:00:00Z",
        rows=[_row(cost="99.00")],
    )
    conflict_response = _post(api_client, readwrite_key, conflict)
    assert conflict_response.status_code == 422
    assert conflict_response.json()["code"] == "SNAPSHOT_CONFLICT"
    assert _scalar(
        db_engine,
        "SELECT mixed_real_cost FROM plugin.ad_daily WHERE seller_id = :s",
        s=SELLER,
    ) == Decimal("25.00")


@pytest.mark.parametrize("chunk_count", [1, 2])
def test_today_superseded_observation_returns_raw_only_for_state(
    api_client, readwrite_key, db_engine, chunk_count
):
    current = _dump(
        snapshot="TEST_current_snapshot",
        observed="2026-12-13T04:00:00Z",
    )
    assert _post(api_client, readwrite_key, current).status_code == 200
    stale = _dump(
        snapshot="TEST_superseded_snapshot",
        observed="2026-12-13T03:00:00Z",
        chunk_index=1,
        chunk_count=chunk_count,
    )
    response = _post(api_client, readwrite_key, stale)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["storage"] == "plugin.ad_raw_log"
    assert data["assembled"] is False
    assert data["applied"] is False
    assert (
        _scalar(
            db_engine,
            "SELECT last_snapshot_id FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
            s=SELLER,
        )
        == "TEST_current_snapshot"
    )
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_sync_snapshot_parts WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )

    replay = _post(api_client, readwrite_key, current)
    assert replay.status_code == 200
    assert replay.json()["data"]["storage"] == "plugin.ad_daily"
    assert replay.json()["data"]["assembled"] is True
    assert replay.json()["data"]["applied"] is False


def test_daily_coverage_excludes_today_and_t1_same_content_advances_source(
    api_client, readwrite_key, db_engine
):
    assert _post(api_client, readwrite_key, _dump()).status_code == 200
    coverage = api_client.get(
        "/v2/analytics/sync/coverage",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        params={
            "sellerId": SELLER,
            "advertiserId": ADVERTISER,
            "endpoint": ENDPOINT,
            "kind": "daily",
            "startDay": DAY,
            "endDay": DAY,
        },
    )
    assert coverage.status_code == 200
    assert coverage.json()["data"]["campaigns"] == {}

    daily = _dump(
        kind="daily",
        snapshot="TEST_t0_daily_snapshot",
        observed="2026-12-14T01:00:00Z",
    )
    daily_response = _post(api_client, readwrite_key, daily)
    assert daily_response.status_code == 200, daily_response.text
    row = _one(
        db_engine,
        "SELECT source_kind, snapshot_id, observed_at FROM plugin.ad_daily WHERE seller_id = :s",
        s=SELLER,
    )
    assert row.source_kind == "daily"
    assert row.snapshot_id == "TEST_t0_daily_snapshot"
    assert row.observed_at == datetime(2026, 12, 14, 1, tzinfo=UTC)
    coverage = api_client.get(
        "/v2/analytics/sync/coverage",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        params={
            "sellerId": SELLER,
            "advertiserId": ADVERTISER,
            "endpoint": ENDPOINT,
            "kind": "daily",
            "startDay": DAY,
            "endDay": DAY,
        },
    )
    assert coverage.json()["data"]["campaigns"][CAMPAIGN]["coveredPeriods"] == [DAY]


def test_empty_snapshot_is_a_heartbeat_without_fake_zero_fact(
    api_client, readwrite_key, db_engine
):
    response = _post(api_client, readwrite_key, _dump(rows=[]))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["rowCount"] == 0
    assert response.json()["data"]["applied"] is True
    assert (
        _scalar(
            db_engine,
            "SELECT row_count FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_daily WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )


def test_today_requires_snapshot_and_validates_day_rows_and_total_count(
    api_client, readwrite_key
):
    missing = _dump()
    del missing["dump"]["snapshotId"]
    rejected = _post(api_client, readwrite_key, missing)
    assert rejected.status_code == 400
    assert rejected.json()["code"] == "SCHEMA_INVALID"
    assert rejected.json()["message"] == "dump.snapshotId is required for kind=today"

    # 旧版插件显式 source 且无 snapshotId 的 today 不再豁免
    legacy = _dump()
    del legacy["dump"]["snapshotId"]
    legacy["dump"]["source"] = "tiktok-shop-data-sync"
    legacy_rejected = _post(api_client, readwrite_key, legacy)
    assert legacy_rejected.status_code == 400
    assert legacy_rejected.json()["code"] == "SCHEMA_INVALID"
    assert (
        legacy_rejected.json()["message"]
        == "dump.snapshotId is required for kind=today"
    )

    bad_day = _dump()
    bad_day["dump"]["request"]["body"]["end_time"] = "2026-12-14"
    bad_day_response = _post(api_client, readwrite_key, bad_day)
    assert bad_day_response.status_code == 422
    assert bad_day_response.json()["code"] == "INVALID_AD_SNAPSHOT"

    duplicate = _dump(rows=[_row("TEST_dup"), _row("TEST_dup")])
    assert _post(api_client, readwrite_key, duplicate).status_code == 422
    missing_product = _dump(rows=[{"mixed_real_cost": "1"}])
    assert _post(api_client, readwrite_key, missing_product).status_code == 422
    wrong_count = _dump(total_count=2)
    assert _post(api_client, readwrite_key, wrong_count).status_code == 422


def test_legacy_daily_uses_request_id_or_deterministic_id(
    api_client, readwrite_key, db_engine
):
    explicit = _dump(kind="daily", snapshot="TEST_daily_explicit")
    del explicit["dump"]["snapshotId"]
    explicit["requestId"] = "TEST_daily_request_identity"
    assert _post(api_client, readwrite_key, explicit).status_code == 200
    assert (
        _scalar(
            db_engine,
            "SELECT last_snapshot_id FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
            s=SELLER,
        )
        == "TEST_daily_request_identity"
    )

    with db_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM plugin.ad_sync_snapshots WHERE seller_id = :s"),
            {"s": SELLER},
        )
    legacy = _dump(kind="daily", snapshot="TEST_unused")
    del legacy["dump"]["snapshotId"]
    legacy["requestId"] = None
    first = api_client.post(
        "/v2/analytics/sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=legacy,
    )
    assert first.status_code == 200, first.text
    snapshot_id = first.json()["data"]["snapshotId"]
    assert snapshot_id.startswith("legacy-")
    assert len(snapshot_id) == len("legacy-") + 64

    replay = api_client.post(
        "/v2/analytics/sync/dumps",
        headers={
            "Authorization": f"Bearer {readwrite_key}",
            "X-Request-Id": "TEST_legacy_trace_only",
        },
        json=legacy,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["snapshotId"] == snapshot_id
    raw_request_ids = _scalar(
        db_engine,
        "SELECT array_agg(request_id ORDER BY id) FROM plugin.ad_raw_log "
        "WHERE seller_id = :s AND kind = 'daily'",
        s=SELLER,
    )
    assert raw_request_ids[-1] == "TEST_legacy_trace_only"
    assert all(value != snapshot_id for value in raw_request_ids[-2:])


def test_legacy_fact_uses_created_at_for_observation_ordering(
    api_client, readwrite_key, db_engine
):
    with db_engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO plugin.ad_daily (
                    seller_id, advertiser_id, endpoint, campaign_id, product_id, day,
                    mixed_real_cost, created_at
                ) VALUES (
                    :s, :a, :e, :c, 'TEST_legacy_product', :d, 50,
                    '2026-12-13T03:00:00Z'::timestamptz
                )
                """
            ),
            {"s": SELLER, "a": ADVERTISER, "e": ENDPOINT, "c": CAMPAIGN, "d": DAY},
        )
    stale = _dump(
        snapshot="TEST_legacy_stale",
        observed="2026-12-13T02:00:00Z",
        rows=[_row("TEST_legacy_product", cost="1.00")],
    )
    stale_response = _post(api_client, readwrite_key, stale)
    assert stale_response.status_code == 200, stale_response.text
    assert stale_response.json()["data"]["storage"] == "plugin.ad_raw_log"
    assert stale_response.json()["data"]["assembled"] is False
    assert stale_response.json()["data"]["applied"] is False
    assert _scalar(
        db_engine,
        "SELECT mixed_real_cost FROM plugin.ad_daily WHERE seller_id = :s",
        s=SELLER,
    ) == Decimal("50.0000")
    newer = _dump(
        snapshot="TEST_legacy_newer",
        observed="2026-12-13T04:00:00Z",
        rows=[_row("TEST_legacy_product", cost="60.00")],
    )
    assert _post(api_client, readwrite_key, newer).status_code == 200
    row = _one(
        db_engine,
        "SELECT mixed_real_cost, source_kind, observed_at FROM plugin.ad_daily WHERE seller_id = :s",
        s=SELLER,
    )
    assert row.mixed_real_cost == Decimal("60.0000")
    assert row.source_kind == "today"
    assert row.observed_at == datetime(2026, 12, 13, 4, tzinfo=UTC)


def test_legacy_stale_chunk_reports_raw_only_without_fake_part_storage(
    api_client, readwrite_key, db_engine
):
    with db_engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO plugin.ad_daily (
                    seller_id, advertiser_id, endpoint, campaign_id, product_id, day,
                    mixed_real_cost, created_at
                ) VALUES (
                    :s, :a, :e, :c, 'TEST_legacy_chunk_product', :d, 50,
                    '2026-12-13T03:00:00Z'::timestamptz
                )
                """
            ),
            {"s": SELLER, "a": ADVERTISER, "e": ENDPOINT, "c": CAMPAIGN, "d": DAY},
        )
    stale = _dump(
        snapshot="TEST_legacy_stale_chunk",
        observed="2026-12-13T02:00:00Z",
        rows=[_row("TEST_legacy_chunk_product", cost="1.00")],
        chunk_index=1,
        chunk_count=2,
    )
    response = _post(api_client, readwrite_key, stale)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["storage"] == "plugin.ad_raw_log"
    assert data["assembled"] is False
    assert data["applied"] is False
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_sync_snapshot_parts WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_raw_log WHERE seller_id = :s",
            s=SELLER,
        )
        == 1
    )


def test_today_refresh_fills_product_status_and_source_roi_without_double_counting(
    api_client, readwrite_key, readonly_key
):
    old_row = _row()
    old_row.pop("onsite_mixed_real_roi2_shopping")
    assert _post(api_client, readwrite_key, _dump(rows=[old_row])).status_code == 200
    # Source ROI is intentionally different from the GMV / spend ratio.
    refreshed = _dump(
        snapshot="TEST_t0_snapshot_2",
        observed="2026-12-13T04:00:00Z",
        rows=[
            _row(product_status="excluded", onsite_mixed_real_roi2_shopping="2.9876")
        ],
    )
    result = _post(api_client, readwrite_key, refreshed)
    assert result.status_code == 200, result.text
    response = api_client.get(
        "/v2/reporting/ad-daily",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"seller_id": SELLER, "day_from": DAY, "day_to": DAY},
    )
    assert response.status_code == 200, response.text
    (item,) = response.json()["items"]
    assert item["isProvisional"] is True
    assert item["metrics_extra"]["product_status"] == "excluded"
    assert item["onsite_mixed_real_roi2_shopping"] == "2.9876"
    assert Decimal(item["mixed_real_cost"]) == Decimal(10)


def test_ad_daily_source_metadata_comes_from_latest_empty_snapshot(
    api_client, readwrite_key, readonly_key, db_engine
):
    assert _post(api_client, readwrite_key, _dump()).status_code == 200
    empty = _dump(
        kind="daily",
        snapshot="TEST_t0_empty_daily",
        observed="2026-12-14T01:00:00Z",
        rows=[],
    )
    assert _post(api_client, readwrite_key, empty).status_code == 200
    response = api_client.get(
        "/v2/reporting/ad-daily",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"seller_id": SELLER, "day_from": DAY, "day_to": DAY},
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["sourceKind"] == "daily"
    assert item["snapshotId"] == "TEST_t0_empty_daily"
    assert item["observedAt"].startswith("2026-12-14T01:00:00")
    assert item["isProvisional"] is False
