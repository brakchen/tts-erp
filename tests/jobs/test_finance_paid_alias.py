"""A paid statement may still have an older, unlinked legacy alias."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from tests.jobs.test_finance_forecast_refresh import (
    OLD,
    SCOPE,
    WINDOW,
    _header,
    _page,
    _shop,
    _state,
    _tick,
)
from tests.jobs_tiktok._finance_fixtures import (
    _statement_transaction_payload_202309,
    _transaction_202501,
    _transaction_page,
)
from tts_erp_v2.db.models import SalesOrder, SyncIssue, SyncJob
from tts_erp_v2.jobs.tiktok import finance
from tts_erp_v2.sync_worker import watermarks

pytestmark = [pytest.mark.domain_finance, pytest.mark.layer_integration]
SOURCE = "TEST_UNLINKED_HEADER"
PAID = "TEST_CANONICAL_PAID"
REASON = "Existing transaction IDs missing from refresh"
LEGACY = "/finance/202309/statements/{statement_id}/statement_transactions"


def _issue(shop, reason=REASON, count=2):
    return SyncIssue(
        job_name="tiktok.finance",
        issue_type="INVALID_TRANSACTION_PAGE",
        external_id=SOURCE,
        details={"shop_pk": shop, "reason": reason, "missing_count": count},
    )


def _deferred(scope, at):
    return SyncIssue(
        job_name="tiktok.finance",
        issue_type="STATEMENT_RECHECK_DEFERRED",
        external_id=scope,
        detected_at=at,
        details={
            "section": "statement_recheck",
            "failed_rows": 1,
            "statements": 1,
            "refreshed": 0,
        },
    )


def _legacy(session, key, header, payout, old, orders):
    fields = finance._parse_statement(header, payout)
    # The paid row is keyed by the canonical ID but its evidence names SOURCE.
    fields["external_statement_id"] = key
    stmt_id = finance._save_statement_header(session, fields, header)
    for tx, order in zip(old, orders, strict=True):
        raw = finance._store_raw(
            session,
            endpoint=LEGACY.format(statement_id=key),
            external_id=tx["id"],
            payload=tx,
        )
        tid = finance._upsert_transaction(
            session,
            stmt_id=stmt_id,
            fields={**finance._parse_transaction(tx), "order_pk": order.id},
            raw_record_id=raw.id,
        )
        if payout:
            finance._write_components(session, transaction_id=tid, raw=tx)


def _seed_alias(session, monkeypatch, case):
    owner = _shop(session, SCOPE)
    other = _shop(session, "TEST_FOREIGN_SHOP")
    watermarks.set_cursor(
        session,
        job_name=finance.STATEMENTS_JOB_NAME,
        scope=SCOPE,
        cursor_epoch_ms=WINDOW * 1000,
    )
    orders = [
        SalesOrder(shop_pk=owner[0], order_id=f"TEST_SALE_{j}", currency="VND")
        for j in (1, 2)
    ]
    session.add_all(orders)
    session.flush()
    old = [
        _statement_transaction_payload_202309(
            f"TEST_OLD_{j}", order_id=order.order_id, settlement_amount=amount
        )
        for j, (order, amount) in enumerate(zip(orders, ("60", "40"), strict=True))
    ]
    processing = _header(SOURCE, OLD, "PROCESSING")
    del processing["payment_id"]
    paid = {**_header(SOURCE, OLD), "payment_time": OLD + 86400}
    _legacy(session, SOURCE, processing, None, old, orders)
    _legacy(session, PAID, paid, owner[1], old, orders)
    shop = other[0] if case == "foreign_snapshot" else owner[0]
    now = datetime.now(UTC)
    with monkeypatch.context() as patch:
        patch.setattr(finance, "STATEMENT_TRANSACTIONS_TEMPLATE", LEGACY)
        finance.snapshots.statement(
            session, shop, {**processing, "id": PAID}, old, now - timedelta(hours=1)
        )
        evidence = {**paid, "id": PAID} if case == "unproven_alias" else paid
        finance.snapshots.statement(session, shop, evidence, old, now)
    assert session.execute(
        text("""
        SELECT external_statement_id, payment_status, details_verified, detail_count
          FROM finance_next.settlement_statements
         WHERE shop_pk=:shop AND external_statement_id IN (:src, :paid)
         ORDER BY revision DESC
        """),
        {"shop": shop, "src": SOURCE, "paid": PAID},
    ).all() == [(PAID, "PAID", True, 2), (PAID, "PROCESSING", True, 2)]
    # Only the first of the four rejected attempts belongs to this run.
    at = now - timedelta(minutes=10)
    session.add(
        SyncJob(
            job_name="tiktok.finance",
            status="succeeded",
            started_at=at - timedelta(seconds=5),
            finished_at=at + timedelta(seconds=5),
            rows_total=1,
            rows_failed=1,
            extra={"shop_id": SCOPE},
        )
    )
    retries = [_issue(owner[0]) for _ in range(4)]
    for j, retry in enumerate(retries):
        retry.detected_at = at + timedelta(minutes=2 * j)
    deferred_at = at + timedelta(seconds=1)
    matched = retries + [_deferred(SCOPE, deferred_at)]
    unrelated = [
        _issue(other[0]),
        _issue(owner[0], reason="Statement and transaction sum mismatch"),
        _issue(owner[0], count=1),
        _deferred("TEST_FOREIGN_SHOP", deferred_at),
        _deferred(SCOPE, deferred_at + timedelta(minutes=1)),
    ]
    session.add_all(matched + unrelated)
    session.flush()
    return owner, paid, old, [x.id for x in matched], [x.id for x in unrelated]


def _ledger(session):
    # Check full row contents, including the raw evidence foreign keys.
    return [
        session.scalar(
            text(
                f"SELECT jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) FROM {schema}.{table} t"
            )
        )
        for schema in ("finance", "finance_next")
        for table in (
            "settlement_statements",
            "settlement_transactions",
            "settlement_components",
        )
    ]


def _resolved(session, ids):
    rows = session.scalars(
        select(SyncIssue.resolved_at).where(SyncIssue.id.in_(ids))
    ).all()
    assert len(rows) == len(ids)
    return sum(t is not None for t in rows)


@pytest.mark.parametrize(
    "case",
    [
        "same",
        "partial_ids",
        "other_order",
        "offsetting",
        "foreign_snapshot",
        "unproven_alias",
    ],
)
def test_paid_alias_requires_complete_same_shop_evidence(db_session, monkeypatch, case):
    with db_session.begin():
        owner, header, old, matched, unrelated = _seed_alias(
            db_session, monkeypatch, case
        )
        before = _ledger(db_session)
    rows = [
        _transaction_202501("TEST_NEW_1", order_id="TEST_SALE_1", amount="60"),
        _transaction_202501("TEST_NEW_2", order_id="TEST_SALE_2", amount="40"),
    ]
    if case == "partial_ids":
        rows[0]["id"] = "TEST_OLD_0"
    if case == "other_order":
        rows[0]["order_id"] = "TEST_CHANGED_ORDER"
    if case == "offsetting":
        rows[0]["settlement_amount"], rows[1]["settlement_amount"] = "61", "39"
    rechecks = []

    def proxy(method, path, *, body):
        assert method == "GET" and not db_session.in_transaction()
        if path == finance.STATEMENTS_ENDPOINT:
            if "statement_time_lt" not in body:
                return _page(statements=[])
            rechecks.append("header")
            return _page(statements=[header])
        assert path == finance.STATEMENT_TRANSACTIONS_TEMPLATE.format(
            statement_id=SOURCE
        )
        rechecks.append("transactions")
        return _transaction_page(SOURCE, *reversed(rows), currency="VND")

    first = _tick(db_session, owner, proxy)
    assert rechecks == ["header", "transactions"]
    assert first.rows_failed == (0 if case == "same" else 1)
    with db_session.begin():
        assert _ledger(db_session) == before
        assert _state(db_session, SOURCE) == "PROCESSING"
        assert _state(db_session, PAID) == "PAID"
        assert _resolved(db_session, matched) == (5 if case == "same" else 0)
        assert _resolved(db_session, unrelated) == 0
    rechecks.clear()
    second = _tick(db_session, owner, proxy)
    if case == "same":
        assert second.rows_total == 0 and not rechecks
    else:
        assert second.rows_failed == 1
        assert rechecks == ["header", "transactions"]
    with db_session.begin():
        assert _ledger(db_session) == before
        assert _resolved(db_session, matched) == (5 if case == "same" else 0)
        assert _resolved(db_session, unrelated) == 0

    if case == "same":
        # A new payment revision invalidates the prior verification receipt.
        with db_session.begin():
            finance.snapshots.statement(
                db_session,
                owner[0],
                {**header, "id": PAID, "payment_status": "FAILED"},
                old,
                datetime.now(UTC),
            )
            revised = _ledger(db_session)
            assert revised != before
        third = _tick(db_session, owner, proxy)
        assert rechecks == ["header", "transactions"]
        assert third.rows_failed == 1
        with db_session.begin():
            assert _ledger(db_session) == revised
            assert _resolved(db_session, unrelated) == 0
