"""Tests for scripts/oneoff_backfill_raw_payload_hashes.py."""

from __future__ import annotations

import hashlib
import json

import pytest

from tts_erp_v2.db.models import RawRecord

pytestmark = [pytest.mark.domain_finance, pytest.mark.layer_integration]


def _hash(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def test_backfill_fills_null_hashes_and_is_idempotent(db_session) -> None:
    from sqlalchemy import text

    from scripts.oneoff_backfill_raw_payload_hashes import run_backfill

    payload = {"payment_id": "PAY_HASH_BF", "n": 1}
    row = RawRecord(
        endpoint="/finance/202309/payments",
        external_id="PAY_HASH_BF",
        payload=payload,
        payload_hash=None,
    )
    already = RawRecord(
        endpoint="/finance/202309/payments",
        external_id="PAY_HASH_DONE",
        payload={"payment_id": "PAY_HASH_DONE"},
        payload_hash=_hash({"payment_id": "PAY_HASH_DONE"}),
    )
    db_session.add_all([row, already])
    db_session.flush()
    # CI templates may already contain other NULL-hash rows; assert
    # the delta and our own rows, not an absolute full-table count.
    nulls_before = int(
        db_session.execute(
            text(
                "SELECT count(*) FROM integration.raw_records "
                "WHERE payload_hash IS NULL"
            )
        ).scalar_one()
    )
    first = run_backfill(db_session, apply=True, batch_size=10)
    db_session.flush()
    db_session.refresh(row)
    db_session.refresh(already)
    assert first["null_hash_rows"] == nulls_before
    assert first["updated"] == nulls_before
    assert row.payload_hash == _hash(payload)
    original = already.payload_hash
    second = run_backfill(db_session, apply=True, batch_size=10)
    db_session.flush()
    db_session.refresh(already)
    assert second["null_hash_rows"] == 0
    assert second["updated"] == 0
    assert already.payload_hash == original


def test_backfill_dry_run_does_not_write(db_session) -> None:
    from sqlalchemy import text

    from scripts.oneoff_backfill_raw_payload_hashes import run_backfill

    row = RawRecord(
        endpoint="/finance/202309/payments",
        external_id="PAY_HASH_DRY",
        payload={"payment_id": "PAY_HASH_DRY"},
        payload_hash=None,
    )
    db_session.add(row)
    db_session.flush()
    nulls_before = int(
        db_session.execute(
            text(
                "SELECT count(*) FROM integration.raw_records "
                "WHERE payload_hash IS NULL"
            )
        ).scalar_one()
    )
    counts = run_backfill(db_session, apply=False, batch_size=10)
    db_session.flush()
    db_session.refresh(row)
    nulls_after = int(
        db_session.execute(
            text(
                "SELECT count(*) FROM integration.raw_records "
                "WHERE payload_hash IS NULL"
            )
        ).scalar_one()
    )
    assert nulls_before >= 1
    assert counts["null_hash_rows"] == nulls_before
    assert counts["updated"] == 0
    assert nulls_after == nulls_before
    assert row.payload_hash is None


def test_backfill_confirm_refuses_when_resolved_url_is_prod_shaped(monkeypatch) -> None:
    from scripts.oneoff_backfill_raw_payload_hashes import main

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

def test_backfill_dry_run_does_not_select_payload(db_session) -> None:
    from sqlalchemy import event

    from scripts.oneoff_backfill_raw_payload_hashes import run_backfill

    row = RawRecord(
        endpoint="/finance/202309/payments",
        external_id="PAY_HASH_DRY_SQL",
        payload={"payment_id": "PAY_HASH_DRY_SQL"},
        payload_hash=None,
    )
    db_session.add(row)
    db_session.flush()
    statements: list[str] = []

    def record_query(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db_session.bind, "before_cursor_execute", record_query)
    try:
        counts = run_backfill(db_session, apply=False, batch_size=10)
    finally:
        event.remove(db_session.bind, "before_cursor_execute", record_query)
    assert counts["null_hash_rows"] >= 1
    assert counts["updated"] == 0
    related = [
        sql for sql in statements if "raw_records" in sql.lower()
    ]
    assert related, statements
    for sql in related:
        stripped = sql.replace("payload_hash", "")
        assert "payload" not in stripped.lower()
        assert "count" in sql.lower()


def test_backfill_confirm_commits_each_batch(db_session, monkeypatch) -> None:
    from sqlalchemy import text

    from scripts.oneoff_backfill_raw_payload_hashes import run_backfill

    own = []
    for i in range(5):
        rec = RawRecord(
            endpoint="/finance/202309/payments",
            external_id=f"PAY_HASH_COMMIT_{i}",
            payload={"payment_id": f"PAY_HASH_COMMIT_{i}"},
            payload_hash=None,
        )
        db_session.add(rec)
        own.append(rec)
    db_session.flush()
    nulls_before = int(
        db_session.execute(
            text(
                "SELECT count(*) FROM integration.raw_records "
                "WHERE payload_hash IS NULL"
            )
        ).scalar_one()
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
    expected_batches = (nulls_before + 1) // 2
    assert commits["n"] == expected_batches
    assert counts["null_hash_rows"] == nulls_before
    assert counts["updated"] == nulls_before
    for rec in own:
        db_session.refresh(rec)
        assert rec.payload_hash == _hash({"payment_id": rec.external_id})
