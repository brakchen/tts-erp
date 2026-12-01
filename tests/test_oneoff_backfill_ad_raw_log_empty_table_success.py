"""Tests for scripts/oneoff_backfill_ad_raw_log_empty_table_success.py."""

from __future__ import annotations

from datetime import date

import pytest

from tts_erp_v2.db.models import AdRawLog

pytestmark = [pytest.mark.layer_integration]


def _log(**kwargs) -> AdRawLog:
    values = {
        "seller_id": "TEST_ETS_SELLER",
        "advertiser_id": "TEST_ETS_ADV",
        "campaign_id": "TEST_ETS_CAMP",
        "endpoint": "/oec_ads/shopping/v1/oec/stat/post_product_list",
        "kind": "daily",
        "day": date(2026, 9, 1),
        "request_url": "https://example.invalid",
        "request_method": "POST",
        "response_status": 200,
        "response_body": {"status": 200, "body": {"code": 0, "data": {"table": []}}},
        "empty_table_success": None,
    }
    values.update(kwargs)
    return AdRawLog(**values)


def test_backfill_sets_flags_and_is_idempotent(db_session) -> None:
    from scripts.oneoff_backfill_ad_raw_log_empty_table_success import run_backfill

    ok = _log()
    failed = _log(
        campaign_id="TEST_ETS_FAIL",
        response_status=200,
        response_body={"status": 200, "body": {"code": 4, "data": {"table": []}}},
    )
    today = _log(kind="today", campaign_id="TEST_ETS_TODAY")
    db_session.add_all([ok, failed, today])
    db_session.flush()

    first = run_backfill(db_session, apply=True, batch_size=10)
    db_session.flush()
    db_session.refresh(ok)
    db_session.refresh(failed)
    db_session.refresh(today)
    assert first["scanned"] >= 3
    assert first["updated"] >= 2  # today stays null, may still be counted if already null
    assert ok.empty_table_success is True
    assert failed.empty_table_success is False
    assert today.empty_table_success is None

    second = run_backfill(db_session, apply=True, batch_size=10)
    db_session.flush()
    assert second["would_change"] == 0
    assert second["updated"] == 0


def test_backfill_dry_run_does_not_write(db_session) -> None:
    from scripts.oneoff_backfill_ad_raw_log_empty_table_success import run_backfill

    row = _log(campaign_id="TEST_ETS_DRY")
    db_session.add(row)
    db_session.flush()
    counts = run_backfill(db_session, apply=False, batch_size=10)
    db_session.refresh(row)
    assert counts["would_change"] >= 1
    assert counts["updated"] == 0
    assert row.empty_table_success is None


def test_backfill_confirm_refuses_when_resolved_url_is_prod_shaped(monkeypatch) -> None:
    from scripts.oneoff_backfill_ad_raw_log_empty_table_success import main

    monkeypatch.setenv(
        "TTS_ERP_DB_URL",
        "postgresql://user:pass@127.0.0.1:5432/tts_erp_test",
    )
    monkeypatch.setenv(
        "TTS_ERP_DB_URL_TEST",
        "postgresql://user:pass@127.0.0.1:5432/tts_erp",
    )
    monkeypatch.delenv("ALLOW_PROD_DESTRUCTIVE", raising=False)

    connected = {"n": 0}

    def fake_create_engine(url, *args, **kwargs):
        connected["n"] += 1
        raise AssertionError("must not connect after a prod-shaped refuse")

    monkeypatch.setattr("sqlalchemy.create_engine", fake_create_engine)

    with pytest.raises(SystemExit) as excinfo:
        main(["--confirm"])
    assert excinfo.value.code == 2
    assert connected["n"] == 0


def test_backfill_confirm_commits_each_batch(db_session, monkeypatch) -> None:
    from sqlalchemy import text

    from scripts.oneoff_backfill_ad_raw_log_empty_table_success import run_backfill

    rows = [_log(campaign_id=f"TEST_ETS_COMMIT_{i}") for i in range(5)]
    db_session.add_all(rows)
    db_session.flush()
    scanned = int(
        db_session.execute(text("SELECT count(*) FROM plugin.ad_raw_log")).scalar_one()
    )

    commits = {"n": 0}
    original_commit = db_session.commit

    def _counting_commit():
        commits["n"] += 1
        original_commit()

    monkeypatch.setattr(db_session, "commit", _counting_commit)
    counts = run_backfill(
        db_session, apply=True, batch_size=2, commit_batches=True
    )
    expected_batches = (scanned + 1) // 2
    assert commits["n"] == expected_batches
    assert counts["scanned"] == scanned
    db_session.refresh(rows[0])
    assert rows[0].empty_table_success is True


def test_backfill_dry_run_rolls_back_each_batch(db_session, monkeypatch) -> None:
    from sqlalchemy import text

    from scripts.oneoff_backfill_ad_raw_log_empty_table_success import run_backfill

    row = _log(campaign_id="TEST_ETS_DRY_BATCH")
    db_session.add(row)
    db_session.flush()
    scanned = int(
        db_session.execute(text("SELECT count(*) FROM plugin.ad_raw_log")).scalar_one()
    )

    rollbacks = {"n": 0}

    def _counting_rollback():
        # Do not call the real rollback: that would abort the pytest
        # transaction and drop this test's unsaved rows.
        rollbacks["n"] += 1

    monkeypatch.setattr(db_session, "rollback", _counting_rollback)
    counts = run_backfill(
        db_session, apply=False, batch_size=2, rollback_batches=True
    )
    # One rollback per filled page, plus one for the terminating empty fetch.
    expected_batches = (scanned + 1) // 2
    assert rollbacks["n"] == expected_batches + 1
    assert counts["updated"] == 0
    assert counts["would_change"] >= 1
    db_session.refresh(row)
    assert row.empty_table_success is None
