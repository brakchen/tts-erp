"""finance raw_records 去重 / payload_hash 与 payout 游标回退（由 test_finance_job.py 无损拆分而来）。"""


from __future__ import annotations

import pytest
from sqlalchemy import select

from tests._job_invocation import invoke_seeded_job
from tests.jobs_tiktok._finance_fixtures import (
    FakeProxy,
    _cursor_value,
    _make_account,
    _payout_payload_202309,
    _statement_payload,
    _statement_transaction_payload_202309,
)
from tts_erp_v2.db.models import (
    Payout,
    RawRecord,
)
from tts_erp_v2.jobs.tiktok import finance as finance_job
from tts_erp_v2.sync_worker.job_runner import run_with_sync_job

# ─── Regression: raw_records dedup / payload_hash + payouts cursor ──
# (audit 2026-09-06, ops pass). Real 202309 /payments payloads carry no
# ``update_time``, so the payouts watermark never advanced → every tick
# re-pulled all payments and APPENDED a duplicate raw_records row each
# time (raw bloat; payload_hash left NULL — every sibling job hashes).


def test_finance_raw_records_deduped_and_hashed(db_session) -> None:
    """Re-fetching an identical payload must NOT append another raw row:
    dedup on (endpoint, external_id, payload) reuses the first copy and
    fills payload_hash (sha256 of canonical sorted-keys JSON, same
    convention as jobs/tiktok/orders.py)."""
    import hashlib
    import json

    account = _make_account(db_session)
    pay_payload = _payout_payload_202309("PAY_R1", amount="123456")
    # finance_next snapshot transactions carry the statement's currency (FK
    # (statement_version_id, currency)); the 202309 transaction helper is VND.
    stmt_payload = {**_statement_payload("STM_R1", payment_id="PAY_R1"), "currency": "VND"}

    def _proxy() -> FakeProxy:
        return FakeProxy(
            payouts_pages=[{"code": 0, "data": {"payments": [pay_payload]}}],
            statements_pages=[
                {
                    "code": 0,
                    "data": {
                        "statements": [stmt_payload],
                        "next_page_token": "",
                    },
                }
            ],
            transactions_pages=[
                {
                    "code": 0,
                    "data": {
                        "statement_transactions": [
                            _statement_transaction_payload_202309(
                                "TXN_R1", order_id="TEST_TT_FIN_ORD_R1"
                            )
                        ],
                        "next_page_token": "",
                    },
                }
            ],
        )

    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": _proxy(), "shop_id": account.shop_id},
    )

    def _raw_rows(endpoint_like: str, ext: str) -> list:
        return list(
            db_session.execute(
                select(RawRecord).where(
                    RawRecord.endpoint.like(endpoint_like),
                    RawRecord.endpoint.not_like("finance_next/%"),
                    RawRecord.external_id == ext,
                )
            ).scalars()
        )

    # Tick 2: identical payloads re-fetched (payouts have no cursor yet).
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": _proxy(), "shop_id": account.shop_id},
    )

    payout_rows = _raw_rows("%/payments", "PAY_R1")
    stmt_rows = _raw_rows("%/statements", "STM_R1")
    txn_rows = _raw_rows("%statement_transactions%", "TXN_R1")
    # Dedup: one row per payload, not one per tick.
    assert len(payout_rows) == 1, f"payout raw rows after 2 ticks: {len(payout_rows)}"
    assert len(stmt_rows) == 1
    assert len(txn_rows) == 1
    # payload_hash populated with the canonical sha256 (orders.py style).
    expected_pay = hashlib.sha256(
        json.dumps(pay_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    assert payout_rows[0].payload_hash == expected_pay
    # Business row still points at the (single) raw row.
    payout = db_session.execute(
        select(Payout).where(Payout.external_payout_id == "PAY_R1")
    ).scalar_one()
    assert payout.amount == pytest.approx(123_456)
    assert payout.raw_record_id == payout_rows[0].id
    # Always-on dual write keeps its own deduped raw rows under finance_next/.
    for like in ("finance_next/%/statements", "finance_next/%statement_transactions%"):
        rows = list(
            db_session.execute(
                select(RawRecord).where(
                    RawRecord.endpoint.like(like),
                    RawRecord.external_id.in_(("STM_R1", "TXN_R1")),
                )
            ).scalars()
        )
        assert len(rows) == 1


def test_store_raw_dedups_by_hash_when_payload_emptied(db_session) -> None:
    """After payload wipe, dedup must still reuse the hashed row.

    jsonb equality would fail once payload is emptied; hash-only lookup
    must not load or compare the jsonb column.
    """
    import hashlib
    import json

    from sqlalchemy import event

    payload = {"payment_id": "PAY_EMPTY", "amount": "1"}
    expected = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    first = RawRecord(
        endpoint=finance_job.PAYOUTS_ENDPOINT,
        external_id="PAY_EMPTY",
        payload={},
        payload_hash=expected,
    )
    db_session.add(first)
    db_session.flush()

    statements: list[str] = []

    def record_query(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db_session.bind, "before_cursor_execute", record_query)
    try:
        reused = finance_job._store_raw(
            db_session,
            endpoint=finance_job.PAYOUTS_ENDPOINT,
            external_id="PAY_EMPTY",
            payload=payload,
        )
    finally:
        event.remove(db_session.bind, "before_cursor_execute", record_query)

    assert reused.id == first.id
    rows = list(
        db_session.execute(
            select(RawRecord).where(
                RawRecord.endpoint == finance_job.PAYOUTS_ENDPOINT,
                RawRecord.external_id == "PAY_EMPTY",
            )
        ).scalars()
    )
    assert len(rows) == 1
    lookup_sql = [sql for sql in statements if "integration.raw_records" in sql.lower() or "raw_records" in sql.lower()]
    assert lookup_sql, statements
    # The lookup must not compare or select the jsonb payload column.
    # payload_hash is a varchar and is expected in the SQL.
    for sql in lookup_sql:
        assert "payload_hash" in sql
        # Strip the hash column name so a bare "payload" token would still fail.
        stripped = sql.replace("payload_hash", "")
        assert "payload" not in stripped.lower()


def test_store_raw_does_not_match_prehash_rows_by_jsonb(db_session) -> None:
    """NULL payload_hash rows are no longer matched by jsonb equality.

    Fill them with scripts/oneoff_backfill_raw_payload_hashes.py before
    relying on hash-only dedup in production.
    """
    payload = {"payment_id": "PAY_PREHASH", "amount": "2"}
    first = RawRecord(
        endpoint=finance_job.PAYOUTS_ENDPOINT,
        external_id="PAY_PREHASH",
        payload=payload,
        payload_hash=None,
    )
    db_session.add(first)
    db_session.flush()
    second = finance_job._store_raw(
        db_session,
        endpoint=finance_job.PAYOUTS_ENDPOINT,
        external_id="PAY_PREHASH",
        payload=payload,
    )
    assert second.id != first.id
    assert second.payload_hash is not None
    rows = list(
        db_session.execute(
            select(RawRecord).where(
                RawRecord.endpoint == finance_job.PAYOUTS_ENDPOINT,
                RawRecord.external_id == "PAY_PREHASH",
            )
        ).scalars()
    )
    assert len(rows) == 2


def test_finance_payout_cursor_falls_back_to_create_time(db_session) -> None:

    """Real 202309 /payments payloads have no ``update_time``; the payouts
    watermark must advance off ``create_time`` so the sub-job stops
    re-pulling everything every tick (and writing a cursor row)."""
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[
            {
                "code": 0,
                "data": {"payments": [_payout_payload_202309("PAY_R2", amount="555")]},
            }
        ],
        statements_pages=[],  # no statements — isolate the payouts cursor
        transactions_pages=[],
    )
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    cursor = _cursor_value(
        db_session,
        job_name="tiktok.finance.payouts",
        scope=account.shop_id,
    )
    # create_time = 1_700_001_000 (seconds) → epoch ms.
    assert cursor == 1_700_001_000_000
