"""Advertising T+0 snapshots, chunk assembly, and collection-run contracts."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import CheckConstraint, text

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

SELLER = "TEST_t0_seller"
ADVERTISER = "TEST_t0_advertiser"
CAMPAIGN = "TEST_t0_campaign"
ENDPOINT = "/oec_ads/shopping/v1/oec/stat/post_product_list"
DAY = "2026-12-13"


@pytest.fixture(autouse=True)
def _cleanup(db_engine):
    statements = (
        "DELETE FROM plugin.ad_sync_snapshot_parts WHERE seller_id = :s",
        "DELETE FROM plugin.ad_sync_runs WHERE seller_id = :s",
        "DELETE FROM plugin.ad_collection_leases WHERE seller_id = :s",
        "DELETE FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
        "DELETE FROM plugin.ad_daily WHERE seller_id = :s",
        "DELETE FROM plugin.ad_raw_log WHERE seller_id = :s",
    )
    with db_engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement), {"s": SELLER})
    yield
    with db_engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement), {"s": SELLER})


def _row(product: str = "TEST_t0_product", cost: str = "10.00", **extra) -> dict:
    return {
        "product_id": product,
        "mixed_real_cost": cost,
        "onsite_roi2_shopping_sku": "2",
        "onsite_roi2_shopping_value": "30.00",
        "onsite_mixed_real_roi2_shopping": "3.00",
        **extra,
    }


def _dump(
    *,
    kind: str = "today",
    snapshot: str = "TEST_t0_snapshot_1",
    request: str | None = None,
    observed: str = "2026-12-13T03:00:00Z",
    rows: list[dict] | None = None,
    campaign: str = CAMPAIGN,
    chunk_index: int | None = None,
    chunk_count: int | None = None,
    total_count: int | None = None,
) -> dict:
    rows = [_row()] if rows is None else rows
    dump = {
        "kind": kind,
        "endpoint": ENDPOINT,
        "method": "POST",
        "day": DAY,
        "campaignId": campaign,
        "snapshotId": snapshot,
        "rows": rows,
        "request": {
            "url": "https://ads.example/post_product_list",
            "body": {"start_time": DAY, "end_time": DAY, "page": 1},
        },
        "response": {
            "status": 200,
            "body": {"code": 0, "data": {"pagination": {}}},
        },
        "createdAt": observed,
    }
    if chunk_index is not None:
        dump["chunkIndex"] = chunk_index
    if chunk_count is not None:
        dump["chunkCount"] = chunk_count
    if total_count is not None:
        dump["response"]["body"]["data"]["pagination"]["total_count"] = total_count
    return {
        "protocolVersion": 4,
        "requestId": request or f"TEST_req_{snapshot}",
        "scope": {"sellerId": SELLER, "advertiserId": ADVERTISER},
        "dump": dump,
    }


def _post(api_client, key: str, body: dict, **headers):
    return api_client.post(
        "/v2/analytics/sync/dumps",
        headers={"Authorization": f"Bearer {key}", **headers},
        json=body,
    )


def _run_start(snapshot: str, selected: list[str], observed: str) -> dict:
    return {
        "protocolVersion": 4,
        "requestId": f"TEST_run_start_{snapshot}",
        "scope": {"sellerId": SELLER, "advertiserId": ADVERTISER},
        "run": {
            "snapshotId": snapshot,
            "endpoint": ENDPOINT,
            "day": DAY,
            "observedAt": observed,
            "listedCampaignCount": max(1, len(selected)),
            "selectedCampaignIds": selected,
        },
    }


def _run_complete(snapshot: str, observed: str) -> dict:
    return {
        "protocolVersion": 4,
        "requestId": f"TEST_run_complete_{snapshot}",
        "scope": {"sellerId": SELLER, "advertiserId": ADVERTISER},
        "run": {"observedAt": observed},
    }


def _post_run(api_client, key: str, body: dict, snapshot: str | None = None, **headers):
    suffix = f"/{snapshot}/complete" if snapshot else ""
    return api_client.post(
        f"/v2/analytics/sync/today-runs{suffix}",
        headers={"Authorization": f"Bearer {key}", **headers},
        json=body,
    )


def _one(db_engine, sql: str, **params):
    with db_engine.connect() as conn:
        return conn.execute(text(sql), params).one()


def _scalar(db_engine, sql: str, **params):
    with db_engine.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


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


def test_chunks_assemble_out_of_order_and_replay_parts(
    api_client, readwrite_key, db_engine
):
    first = _dump(
        rows=[_row("TEST_chunk_a")],
        chunk_index=1,
        chunk_count=2,
    )
    second = _dump(
        rows=[_row("TEST_chunk_b", cost="20.00")],
        chunk_index=2,
        chunk_count=2,
        request="TEST_chunk_request_2",
    )
    pending = _post(api_client, readwrite_key, second)
    assert pending.status_code == 200, pending.text
    assert pending.json()["data"]["storage"] == "plugin.ad_sync_snapshot_parts"
    assert pending.json()["data"]["assembled"] is False
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )
    replay = _post(api_client, readwrite_key, second)
    assert replay.status_code == 200
    assert replay.json()["data"]["assembled"] is False
    assembled = _post(api_client, readwrite_key, first)
    assert assembled.status_code == 200, assembled.text
    assert assembled.json()["data"]["storage"] == "plugin.ad_daily"
    assert assembled.json()["data"]["assembled"] is True
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_daily WHERE seller_id = :s",
            s=SELLER,
        )
        == 2
    )
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_sync_snapshot_parts WHERE seller_id = :s",
            s=SELLER,
        )
        == 2
    )


def test_assembled_last_chunk_replay_recovers_lost_response(
    api_client, readwrite_key, db_engine
):
    first = _dump(
        rows=[_row("TEST_recover_a")],
        chunk_index=1,
        chunk_count=2,
    )
    last = _dump(
        rows=[_row("TEST_recover_b")],
        chunk_index=2,
        chunk_count=2,
        request="TEST_recover_last",
    )
    assert _post(api_client, readwrite_key, first).status_code == 200
    assembled = _post(api_client, readwrite_key, last)
    assert assembled.status_code == 200
    assert assembled.json()["data"]["assembled"] is True
    before = _one(
        db_engine,
        "SELECT observed_at, received_at FROM plugin.ad_sync_snapshots "
        "WHERE seller_id = :s",
        s=SELLER,
    )

    replay = _post(api_client, readwrite_key, last)
    assert replay.status_code == 200, replay.text
    data = replay.json()["data"]
    assert data["storage"] == "plugin.ad_daily"
    assert data["assembled"] is True
    assert data["applied"] is False
    assert data["inserted"] == 0
    after = _one(
        db_engine,
        "SELECT observed_at, received_at, last_replay_at "
        "FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
        s=SELLER,
    )
    assert after.observed_at == before.observed_at
    assert after.received_at == before.received_at
    assert after.last_replay_at is not None
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_sync_snapshot_parts WHERE seller_id = :s",
            s=SELLER,
        )
        == 2
    )

    newer = _dump(
        snapshot="TEST_recover_newer_snapshot",
        observed="2026-12-13T04:00:00Z",
    )
    assert _post(api_client, readwrite_key, newer).status_code == 200
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_sync_snapshot_parts WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )


def test_chunk_total_count_must_be_declared_consistently_on_every_part(
    api_client, readwrite_key, db_engine
):
    first = _dump(
        rows=[_row("TEST_total_a")],
        chunk_index=1,
        chunk_count=2,
        total_count=2,
    )
    second_without_total = _dump(
        rows=[_row("TEST_total_b")],
        chunk_index=2,
        chunk_count=2,
        request="TEST_total_request_2",
    )
    assert _post(api_client, readwrite_key, first).status_code == 200
    response = _post(api_client, readwrite_key, second_without_total)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "INVALID_AD_SNAPSHOT"
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_daily WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )
    assert (
        _scalar(
            db_engine,
            "SELECT total_count FROM plugin.ad_sync_snapshot_parts "
            "WHERE seller_id = :s AND chunk_index = 1",
            s=SELLER,
        )
        == 2
    )


def test_chunk_total_count_mismatch_never_assembles(
    api_client, readwrite_key, db_engine
):
    first = _dump(
        rows=[_row("TEST_mismatch_a")],
        chunk_index=1,
        chunk_count=2,
        total_count=2,
    )
    second = _dump(
        rows=[_row("TEST_mismatch_b")],
        chunk_index=2,
        chunk_count=2,
        total_count=3,
        request="TEST_mismatch_request_2",
    )
    assert _post(api_client, readwrite_key, first).status_code == 200
    assert _post(api_client, readwrite_key, second).status_code == 422
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )


def test_chunk_conflicts_and_cross_chunk_duplicate_never_apply(
    api_client, readwrite_key, db_engine
):
    first = _dump(rows=[_row("TEST_shared")], chunk_index=1, chunk_count=2)
    conflicting = _dump(
        rows=[_row("TEST_other")],
        chunk_index=2,
        chunk_count=2,
    )
    assert _post(api_client, readwrite_key, first).status_code == 200
    duplicate = _post(api_client, readwrite_key, conflicting)
    assert duplicate.status_code == 422
    assert duplicate.json()["code"] == "INVALID_AD_SNAPSHOT"

    changed_part = _dump(
        rows=[_row("TEST_changed")],
        chunk_index=1,
        chunk_count=2,
    )
    changed = _post(api_client, readwrite_key, changed_part)
    assert changed.status_code == 422
    assert changed.json()["code"] == "SNAPSHOT_CONFLICT"
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_daily WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )
    assert (
        _scalar(
            db_engine,
            "SELECT count(*) FROM plugin.ad_sync_snapshots WHERE seller_id = :s",
            s=SELLER,
        )
        == 0
    )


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


def test_run_waits_for_selected_snapshot_and_empty_selection_completes(
    api_client, readwrite_key, db_engine
):
    start = _run_start("TEST_run_snapshot", [CAMPAIGN], "2026-12-13T03:00:00Z")
    assert _post_run(api_client, readwrite_key, start).status_code == 200
    incomplete = _post_run(
        api_client,
        readwrite_key,
        _run_complete("TEST_run_snapshot", "2026-12-13T03:00:00Z"),
        "TEST_run_snapshot",
    )
    assert incomplete.status_code == 422
    assert incomplete.json()["code"] == "RUN_INCOMPLETE"
    assert (
        _post(
            api_client,
            readwrite_key,
            _dump(snapshot="TEST_run_snapshot"),
        ).status_code
        == 200
    )
    complete = _post_run(
        api_client,
        readwrite_key,
        _run_complete("TEST_run_snapshot", "2026-12-13T03:00:00Z"),
        "TEST_run_snapshot",
    )
    assert complete.status_code == 200, complete.text
    assert (
        _scalar(
            db_engine,
            "SELECT completed_at IS NOT NULL FROM plugin.ad_sync_runs WHERE snapshot_id = :id",
            id="TEST_run_snapshot",
        )
        is True
    )

    empty_id = "TEST_run_empty"
    empty_observed = "2026-12-13T05:00:00Z"
    empty_start = _run_start(empty_id, [], empty_observed)
    empty_start["run"]["listedCampaignCount"] = 0
    assert _post_run(api_client, readwrite_key, empty_start).status_code == 200
    assert (
        _post_run(
            api_client,
            readwrite_key,
            _run_complete(empty_id, empty_observed),
            empty_id,
        ).status_code
        == 200
    )

    late_id = "TEST_run_late"
    assert (
        _post_run(
            api_client,
            readwrite_key,
            _run_start(late_id, [], "2026-12-13T01:00:00Z"),
        ).status_code
        == 200
    )
    assert (
        _post_run(
            api_client,
            readwrite_key,
            _run_complete(late_id, "2026-12-13T01:00:00Z"),
            late_id,
        ).status_code
        == 200
    )
    latest = _scalar(
        db_engine,
        "SELECT max(observed_at) FROM plugin.ad_sync_runs WHERE seller_id = :s AND completed_at IS NOT NULL",
        s=SELLER,
    )
    assert latest == datetime(2026, 12, 13, 5, tzinfo=UTC)


def test_run_start_replays_original_body_after_newer_complete(
    api_client, readwrite_key, db_engine
):
    snapshot = "TEST_run_start_replay"
    start = _run_start(snapshot, [], "2026-12-13T03:00:00Z")
    start["run"]["listedCampaignCount"] = 0
    assert _post_run(api_client, readwrite_key, start).status_code == 200
    complete = _post_run(
        api_client,
        readwrite_key,
        _run_complete(snapshot, "2026-12-13T04:00:00Z"),
        snapshot,
    )
    assert complete.status_code == 200, complete.text

    replay = _post_run(api_client, readwrite_key, start)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["observedAt"].startswith("2026-12-13T04:00:00")
    row = _one(
        db_engine,
        "SELECT started_observed_at, observed_at, completed_at "
        "FROM plugin.ad_sync_runs WHERE snapshot_id = :id",
        id=snapshot,
    )
    assert row.started_observed_at == datetime(2026, 12, 13, 3, tzinfo=UTC)
    assert row.observed_at == datetime(2026, 12, 13, 4, tzinfo=UTC)
    assert row.completed_at is not None

    changed = _run_start(snapshot, [], "2026-12-13T03:30:00Z")
    changed["run"]["listedCampaignCount"] = 0
    conflict = _post_run(api_client, readwrite_key, changed)
    assert conflict.status_code == 422
    assert conflict.json()["code"] == "RUN_CONFLICT"


def test_run_replay_conflict_and_auth_scope(
    api_client, readonly_key, readwrite_key, monkeypatch
):
    body = _run_start("TEST_run_auth", [], "2026-12-13T03:00:00Z")
    body["run"]["listedCampaignCount"] = 0
    assert _post_run(api_client, readonly_key, body).status_code == 403
    assert _post_run(api_client, readwrite_key, body).status_code == 200
    changed = _run_start("TEST_run_auth", [CAMPAIGN], "2026-12-13T03:00:00Z")
    conflict = _post_run(api_client, readwrite_key, changed)
    assert conflict.status_code == 422
    assert conflict.json()["code"] == "RUN_CONFLICT"

    from tts_erp_v2.access._credentials import hash_key
    from tts_erp_v2.access._types import Credential, Role

    scoped_key = "ttserp_readwrite_TEST_t0_other_seller"

    def authenticate_scoped(key: str) -> Credential | None:
        if key != scoped_key:
            return None
        return Credential(
            key_hash=hash_key(key),
            role=Role.READWRITE,
            scopes=("seller:TEST_other_seller",),
        )

    monkeypatch.setattr(
        "tts_erp_v2.access._access.authenticate_key", authenticate_scoped
    )
    denied_start = _post_run(api_client, scoped_key, body)
    assert denied_start.status_code == 403, denied_start.text
    assert denied_start.json()["code"] == "SCOPE_DENIED"
    denied_complete = _post_run(
        api_client,
        scoped_key,
        _run_complete("TEST_run_auth", "2026-12-13T03:00:00Z"),
        "TEST_run_auth",
    )
    assert denied_complete.status_code == 403, denied_complete.text
    assert denied_complete.json()["code"] == "SCOPE_DENIED"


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


def test_mixed_collectors_keep_only_compatible_hourly_fields(
    api_client, readwrite_key, db_engine
):
    def upload(hour, rows, kind="today"):
        payload = _dump(
            kind=kind,
            snapshot=f"TEST_mix_{hour}",
            observed=f"2026-12-13T{hour:02d}:00:00Z",
            rows=rows,
        )
        response = _post(api_client, readwrite_key, payload)
        assert response.status_code == 200, response.text

    def fact(product):
        return _one(
            db_engine,
            "SELECT mixed_real_cost, metrics_extra, onsite_mixed_real_roi2_shopping "
            "FROM plugin.ad_daily WHERE seller_id=:s AND product_id=:p",
            s=SELLER,
            p=product,
        )

    upload(
        3,
        [
            _row(
                p,
                product_status="excluded",
                onsite_mixed_real_roi2_shopping="2.9876",
                title="old",
            )
            for p in ("a", "b", "c")
        ],
    )
    legacy = [
        _row("a", title="new"),
        _row("b", "12"),
        _row("c", onsite_roi2_shopping_value="31"),
        _row("d"),
    ]
    for row in legacy:
        del row["onsite_mixed_real_roi2_shopping"]
    upload(4, legacy)
    assert tuple(fact("a")) == (
        10,
        {"product_status": "excluded", "title": "new"},
        Decimal("2.9876"),
    )
    assert tuple(fact("b")) == (12, {"product_status": "excluded"}, None)
    assert tuple(fact("c")) == (10, {"product_status": "excluded"}, None)
    assert tuple(fact("d")) == (10, {}, None)

    upload(
        5, [_row("a", product_status="available", onsite_mixed_real_roi2_shopping="0")]
    )
    assert tuple(fact("a")) == (10, {"product_status": "available"}, 0)
    upload(6, legacy)
    assert fact("a").metrics_extra["product_status"] == "available"
    upload(7, legacy, kind="daily")
    assert tuple(fact("a")) == (10, {"title": "new"}, None)


def test_simultaneous_installations_share_facts_but_keep_raw_identity(
    api_client, readwrite_key, db_engine
):
    ids = [f"12345678-1234-4321-8123-12345678901{i}" for i in range(2)]

    def post_device(i):
        return _post(
            api_client,
            readwrite_key,
            _dump(
                snapshot=f"TEST_device_{i}",
                observed=f"2026-12-13T03:0{i}:00Z",
                rows=[_row(cost=str(10 + i), product_status="available")],
            ),
            **{"X-Plugin-Version": "0.1.268", "X-Plugin-Instance-Id": ids[i]},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        for response in pool.map(post_device, range(2)):
            assert response.status_code == 200, response.text

    assert tuple(
        _one(
            db_engine,
            "SELECT count(*), sum(mixed_real_cost) FROM plugin.ad_daily WHERE seller_id=:s",
            s=SELLER,
        )
    ) == (1, 11)
    assert (
        _scalar(
            db_engine,
            "SELECT array_agg(request_body #>> '{collector,instanceId}' ORDER BY created_at) "
            "FROM plugin.ad_raw_log WHERE seller_id=:s AND request_body #>> '{collector,pluginVersion}'='0.1.268'",
            s=SELLER,
        )
        == ids
    )
    assert post_device(0).json()["data"]["applied"] is False
    assert post_device(1).status_code == 200
    equal = _dump(
        snapshot="TEST_equal", observed="2026-12-13T03:01:00Z", rows=[_row(cost="99")]
    )
    equal["dump"]["request"]["collector"] = {"instanceId": "bogus"}
    response = _post(
        api_client, readwrite_key, equal, **{"X-Plugin-Version": "invalid"}
    )
    assert response.json()["data"]["applied"] is False
    assert (
        _scalar(
            db_engine,
            "SELECT request_body -> 'collector' FROM plugin.ad_raw_log WHERE request_id=:r",
            r=equal["requestId"],
        )
        is None
    )
    assert (
        _scalar(
            db_engine,
            "SELECT sum(mixed_real_cost) FROM plugin.ad_daily WHERE seller_id=:s",
            s=SELLER,
        )
        == 11
    )


def test_second_installation_can_supersede_first_before_completion(
    api_client, readwrite_key
):
    runs = [
        ("TEST_first", "2026-12-13T03:00:00Z"),
        ("TEST_second", "2026-12-13T03:01:00Z"),
    ]
    for snapshot, observed in runs:
        start = _run_start(snapshot, [CAMPAIGN], observed)
        assert _post_run(api_client, readwrite_key, start).status_code == 200
        assert (
            _post(
                api_client, readwrite_key, _dump(snapshot=snapshot, observed=observed)
            ).status_code
            == 200
        )
    first, second = [
        _post_run(
            api_client, readwrite_key, _run_complete(snapshot, observed), snapshot
        )
        for snapshot, observed in runs
    ]
    assert first.status_code == 422
    assert first.json()["code"] == "RUN_INCOMPLETE"
    assert second.status_code == 200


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


def test_orm_check_constraints_match_migration() -> None:
    from tts_erp_v2.db.base import Base

    expected = {
        "plugin.ad_daily": {
            "source_kind IN ('daily', 'today')",
        },
        "plugin.ad_sync_snapshots": {
            "last_kind IN ('daily', 'today')",
            "row_count >= 0",
            "payload_hash ~ '^[0-9a-f]{64}$'",
        },
        "plugin.ad_sync_runs": {
            "listed_campaign_count >= 0",
            "jsonb_typeof(selected_campaign_ids) = 'array'",
        },
        "plugin.ad_sync_snapshot_parts": {
            "chunk_index >= 1 AND chunk_count >= 1 AND chunk_index <= chunk_count",
            "payload_hash ~ '^[0-9a-f]{64}$'",
            "jsonb_typeof(rows) = 'array'",
            "total_count >= 0",
        },
    }
    for table_name, expected_sql in expected.items():
        table = Base.metadata.tables[table_name]
        actual_sql = {
            " ".join(str(constraint.sqltext).split())
            for constraint in table.constraints
            if isinstance(constraint, CheckConstraint)
        }
        assert actual_sql == expected_sql


def test_completed_runs_drive_ad_freshness_without_replay_regression(db_session):
    from tts_erp_v2.api.v2.sync_status import _ads_synced_at

    now = datetime.now(UTC)
    db_session.execute(
        text(
            """
            INSERT INTO plugin.ad_sync_runs (
                snapshot_id, seller_id, advertiser_id, endpoint, day,
                started_observed_at, observed_at,
                listed_campaign_count, selected_campaign_ids, completed_at
            ) VALUES
                ('TEST_fresh_old', :s, :a, :e, :d, :old, :old, 0, '[]'::jsonb, :now),
                ('TEST_fresh_new', :s, :a, :e, :d, :new, :new, 0, '[]'::jsonb, :now)
            """
        ),
        {
            "s": SELLER,
            "a": ADVERTISER,
            "e": ENDPOINT,
            "d": date(2026, 12, 13),
            "old": now - timedelta(hours=3),
            "new": now - timedelta(minutes=5),
            "now": now,
        },
    )
    assert _ads_synced_at(db_session, SELLER) == now - timedelta(minutes=5)


def _device(i, generation=None):
    headers = {
        "X-Plugin-Version": "0.1.269",
        "X-Plugin-Instance-Id": f"12345678-1234-4321-8123-12345678901{i}",
    }
    if generation is not None:
        headers["X-Collection-Generation"] = str(generation)
    return headers


def _lease(client, key, i, action="acquire", generation=None, advertiser=ADVERTISER):
    return client.post(
        "/v2/analytics/sync/collection-lease",
        headers={"Authorization": f"Bearer {key}", **_device(i, generation)},
        json={
            "action": action,
            "scope": {"sellerId": SELLER, "advertiserId": advertiser},
        },
    )


def test_lease_competition_is_scoped_and_expiry_fences_old_work(
    api_client, readwrite_key, db_engine
):
    c, k = api_client, readwrite_key
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda i: _lease(c, k, i).json()["data"], range(2)))
    assert sorted(item["owned"] for item in results) == [False, True]
    a = int(results[1]["owned"])
    b = 1 - a
    assert results[a]["generation"] == 1
    assert _lease(c, k, b, advertiser="TEST_other").json()["data"]["owned"]
    assert _lease(c, k, a, "renew", 1).json()["data"]["owned"]
    assert not _lease(c, k, b, "release", 1).json()["data"]["owned"]
    assert not _lease(c, k, b).json()["data"]["owned"]
    snap, at = "TEST_takeover", "2026-12-13T03:00:00Z"
    start = _run_start(snap, [CAMPAIGN], at)
    assert _post_run(c, k, start, **_device(a, 1)).status_code == 200
    assert _post(c, k, _dump(snapshot=snap), **_device(a, 1)).status_code == 200
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE plugin.ad_collection_leases SET expires_at=now()-interval '1 second' WHERE seller_id=:s"
            ),
            {"s": SELLER},
        )
    assert not _lease(c, k, a, "renew", 1).json()["data"]["owned"]
    assert _lease(c, k, b).json()["data"]["generation"] == 2
    assert _scalar(
        db_engine,
        "SELECT superseded_at IS NOT NULL FROM plugin.ad_sync_runs WHERE snapshot_id=:id",
        id=snap,
    )
    assert (
        _post_run(c, k, _run_complete(snap, at), snap, **_device(a, 1)).status_code
        == 409
    )
    assert _post(c, k, _dump(snapshot=snap), **_device(b, 2)).status_code == 409
    assert _post(c, k, _dump(kind="daily"), **_device(a, 1)).status_code == 409
    assert _post(c, k, _dump(kind="daily"), **_device(a, 2)).status_code == 409
    assert not _lease(c, k, a).json()["data"]["owned"]
    second = "TEST_success"
    assert (
        _post_run(c, k, _run_start(second, [], at), **_device(b, 2)).status_code == 200
    )
    assert (
        _post_run(c, k, _run_complete(second, at), second, **_device(b, 2)).status_code
        == 200
    )
    assert not _lease(c, k, b, "release", 2).json()["data"]["owned"]
    next_owner = _lease(c, k, a).json()["data"]
    assert next_owner["generation"] == 3
    assert next_owner["lastSuccess"]["today"]
    assert _post(c, k, _dump(kind="daily"), **_device(a, 1)).status_code == 409


def test_lease_legacy_rollout_and_bad_headers(api_client, readwrite_key, db_engine):
    c, k = api_client, readwrite_key
    assert _lease(c, k, 1, "renew").status_code == 400
    assert _lease(c, k, 1).json()["data"]["owned"]
    assert _post(c, k, _dump()).status_code == 200
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE plugin.ad_collection_leases SET enforced=true WHERE seller_id=:s"
            ),
            {"s": SELLER},
        )
    assert _post(c, k, _dump()).json()["code"] == "LEASE_LOST"
    assert _post(c, k, _dump(kind="daily"), **_device(1, "bogus")).status_code == 409
    assert (
        _post_run(c, k, _run_start("TEST_old", [], "2026-12-13T03:00:00Z")).status_code
        == 409
    )
    assert (
        _post(
            c,
            k,
            _dump(kind="daily", snapshot="TEST_daily", observed="2026-12-13T05:00:00Z"),
            **_device(1, 1),
        ).status_code
        == 200
    )
