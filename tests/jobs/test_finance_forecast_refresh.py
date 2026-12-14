"""Revisit old unsettled statements without broadening the issuance cursor."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from tts_erp_v2.db.models import (
    ChannelAccount,
    Payout,
    RawRecord,
    SalesOrder,
    SettlementComponent,
    SettlementStatement,
    SettlementTransaction,
    SyncIssue,
)
from tts_erp_v2.jobs.tiktok import finance
from tts_erp_v2.sync_worker import watermarks

pytestmark = [pytest.mark.domain_finance, pytest.mark.layer_integration]
SCOPE = "TEST_REFRESH"
WINDOW = 1_800_000_000
OLD = WINDOW - 90 * 86400


def _shop(session, name):
    shop = ChannelAccount(shop_id=name, platform="tiktok", region="VN")
    session.add(shop)
    session.flush()
    payout = Payout(shop_pk=shop.id, external_payout_id=name + "_PAY")
    session.add(payout)
    session.flush()
    return shop.id, payout.id


@pytest.fixture
def owner(db_session):
    with db_session.begin():
        owner = _shop(db_session, SCOPE)
        watermarks.set_cursor(
            db_session,
            job_name=finance.STATEMENTS_JOB_NAME,
            scope=SCOPE,
            cursor_epoch_ms=WINDOW * 1000,
        )
    return owner


def _header(key, stamp, status="PAID"):
    return {
        "id": key,
        "currency": "VND",
        "statement_time": stamp,
        "payment_id": SCOPE + "_PAY",
        "payment_status": status,
    }


def _seed(session, payout, key, stamp=OLD, status="PROCESSING"):
    raw = _header(key, stamp, status)
    if payout is None:
        del raw["payment_id"]
    return finance._save_statement_header(
        session, finance._parse_statement(raw, payout), raw
    )


def _state(session, key):
    return session.scalar(
        select(RawRecord.payload["payment_status"].astext)
        .join(SettlementStatement, SettlementStatement.raw_record_id == RawRecord.id)
        .where(SettlementStatement.external_statement_id == key)
    )


def _tick(session, owner, call):
    return finance._sync_statements(
        session, proxy_call=call, account_id=owner[0], scope=SCOPE, page_size=100
    )


def _page(**data):
    return {"code": 0, "data": data}


def test_refresh_older_processing_bill_only_for_own_shop_and_ids(db_session, owner):
    with db_session.begin():
        _, other = _shop(db_session, "TEST_OTHER")
        _seed(db_session, other, "TEST_FOREIGN", OLD - 1)
        _seed(db_session, owner[1], "TEST_PAID", OLD - 2, "PAID")
        _seed(db_session, owner[1], "TEST_BOUNDARY", WINDOW)
        stmt_id = _seed(db_session, None, "TEST_OPEN")
        sale = SalesOrder(shop_pk=owner[0], order_id="TEST_SALE", currency="VND")
        db_session.add(sale)
        db_session.flush()
        db_session.add(
            SettlementTransaction(
                settlement_statement_id=stmt_id,
                external_transaction_id="TEST_TX",
                order_pk=sale.id,
            )
        )
    calls = []

    def proxy(method, path, *, body):
        assert method == "GET" and not db_session.in_transaction()
        calls.append(path)
        if path == finance.STATEMENTS_ENDPOINT:
            if "statement_time_lt" not in body:
                assert body["statement_time_ge"] == WINDOW
                return _page(statements=[])
            assert (body["statement_time_ge"], body["statement_time_lt"]) == (
                OLD - 86400,
                OLD + 86400,
            )
            if "page_token" not in body:
                return _page(
                    statements=[_header("TEST_STRAY", OLD), _header("TEST_OPEN", OLD + 1)],
                    next_page_token="TEST_MORE",
                )
            return _page(statements=[_header("TEST_OPEN", OLD)] * 2)
        assert path == finance.STATEMENT_TRANSACTIONS_TEMPLATE.format(
            statement_id="TEST_OPEN"
        )
        return _page(
            statement_transactions=[
                {
                    "transaction_id": "TEST_TX",
                    "order_id": "TEST_SALE",
                    "settlement_amount": "90000",
                    "currency": "VND",
                }
            ]
        )

    first = _tick(db_session, owner, proxy)
    assert first.rows_inserted == 1 and first.rows_failed == 0
    assert first.cursor == WINDOW * 1000 and len(calls) == 4
    assert _tick(db_session, owner, proxy).rows_total == 0
    assert len(calls) == 5
    assert _state(db_session, "TEST_OPEN") == "PAID"
    assert db_session.get(SettlementStatement, stmt_id).payout_id == owner[1]
    assert _state(db_session, "TEST_STRAY") is None
    assert _state(db_session, "TEST_FOREIGN") == "PROCESSING"
    assert (
        db_session.scalar(
            select(SettlementComponent.amount)
            .join(
                SettlementTransaction,
                SettlementTransaction.id == SettlementComponent.transaction_id,
            )
            .where(
                SettlementTransaction.settlement_statement_id == stmt_id,
                SettlementComponent.component_code == "SETTLEMENT",
            )
        )
        == 90000
    )
    assert (
        watermarks.get_cursor(
            db_session, job_name=finance.STATEMENTS_JOB_NAME, scope=SCOPE
        )
        == WINDOW * 1000
    )


def test_refresh_is_bounded_and_rotates_without_reloading_unchanged_transactions(
    db_session, owner
):
    n = finance._RECHECK_LIMIT
    with db_session.begin():
        for i in range(n + 1):
            _seed(db_session, owner[1], f"TEST_OPEN_{i}", OLD + i)
    scanned = []

    def proxy(method, path, *, body):
        assert not db_session.in_transaction()
        assert path == finance.STATEMENTS_ENDPOINT
        if "statement_time_lt" not in body:
            return _page(statements=[])
        stamp = body["statement_time_ge"] + 86400
        scanned.append(stamp)
        return _page(
            statements=[_header(f"TEST_OPEN_{stamp - OLD}", stamp, "PROCESSING")]
        )

    assert _tick(db_session, owner, proxy).rows_total == 0
    assert scanned == list(range(OLD, OLD + n))
    assert _tick(db_session, owner, proxy).rows_total == 0
    assert len(scanned) == 2 * n and scanned[n] == OLD + n


def test_missing_header_or_empty_refresh_keeps_open(db_session, owner):
    with db_session.begin():
        _seed(db_session, owner[1], "TEST_MISSING")
        _seed(db_session, owner[1], "TEST_EMPTY")

    def proxy(method, path, *, body):
        if path == finance.STATEMENTS_ENDPOINT:
            if "statement_time_lt" in body:
                return _page(statements=[_header("TEST_EMPTY", OLD)])
            return _page(statements=[])
        return _page(statement_transactions=[])

    assert _tick(db_session, owner, proxy).rows_failed == 1
    assert _state(db_session, "TEST_EMPTY") == "PROCESSING"
    assert _state(db_session, "TEST_MISSING") == "PROCESSING"
    assert db_session.scalar(
        select(SyncIssue.external_id).where(
            SyncIssue.issue_type == "STATEMENT_RECHECK_MISSING"
        )
    ) == "TEST_MISSING"


def test_old_order_gap_cannot_stall_new_issuance(db_session, owner):
    with db_session.begin():
        _seed(db_session, owner[1], "TEST_OLDER")

    def proxy(method, path, *, body):
        assert not db_session.in_transaction()
        if path == finance.STATEMENTS_ENDPOINT:
            if "statement_time_lt" in body:
                return _page(statements=[_header("TEST_OLDER", OLD)])
            return _page(statements=[_header("TEST_ISSUED", WINDOW + 60)])
        tx = {"id": "TEST_TX_NEW", "settlement_amount": "100"}
        if "TEST_OLDER" in path:
            tx.update(id="TEST_TX_OLD", order_id="TEST_UNKNOWN")
        return _page(statement_transactions=[tx])

    result = _tick(db_session, owner, proxy)
    assert result.rows_failed == 1 and result.rows_inserted == 1
    assert result.rows_total == 2
    assert _state(db_session, "TEST_OLDER") == "PROCESSING"
    assert _state(db_session, "TEST_ISSUED") == "PAID"
    assert (
        watermarks.get_cursor(
            db_session, job_name=finance.STATEMENTS_JOB_NAME, scope=SCOPE
        )
        == (WINDOW + 60) * 1000
    )
    issue = db_session.scalar(
        select(SyncIssue).where(SyncIssue.issue_type == "STATEMENT_RECHECK_DEFERRED")
    )
    assert issue.details["failed_rows"] == 1


def test_failed_old_transaction_does_not_publish_paid_or_lose_retry(db_session, owner):
    with db_session.begin():
        _seed(db_session, owner[1], "TEST_FAILED", OLD, "FAILED")
    outage = True

    def proxy(method, path, *, body):
        assert not db_session.in_transaction()
        if path == finance.STATEMENTS_ENDPOINT:
            if "statement_time_lt" in body:
                return _page(statements=[_header("TEST_FAILED", OLD)])
            return _page(statements=[])
        if outage:
            return {"code": 500, "message": "TEST_DOWN"}
        return _page(
            statement_transactions=[{"id": "TEST_TX2", "settlement_amount": "2000"}]
        )

    with pytest.raises(finance.UpstreamJobError):
        _tick(db_session, owner, proxy)
    with db_session.begin():
        assert _state(db_session, "TEST_FAILED") == "FAILED"
    outage = False
    assert _tick(db_session, owner, proxy).rows_inserted == 1
    assert _state(db_session, "TEST_FAILED") == "PAID"
