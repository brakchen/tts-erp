"""分片（chunk）上传组装、重放与冲突拒绝契约。"""


from __future__ import annotations





from tests.api._analytics_t0_support import SELLER, _dump, _one, _post, _row, _scalar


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
