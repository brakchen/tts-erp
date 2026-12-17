"""采集批次（today-runs）启停、重放与安装代际取代契约。"""


from __future__ import annotations


from datetime import UTC, datetime



from tests.api._analytics_t0_support import (
    CAMPAIGN,
    SELLER,
    _dump,
    _one,
    _post,
    _post_run,
    _run_complete,
    _run_start,
    _scalar,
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
