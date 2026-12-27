"""Revisit old unsettled statements without broadening the issuance cursor."""

from __future__ import annotations

import pytest
from sqlalchemy import select, text

from tests.jobs_tiktok._finance_fixtures import _transaction_202501, _transaction_page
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


def _header(key, stamp, status="PAID", *, amount="100"):
    return {
        "id": key,
        "currency": "VND",
        "statement_time": stamp,
        "settlement_amount": amount,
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
            return _page(statements=[_header("TEST_OPEN", OLD, amount="90000")] * 2)
        assert path == finance.STATEMENT_TRANSACTIONS_TEMPLATE.format(
            statement_id="TEST_OPEN"
        )
        return _transaction_page(
            "TEST_OPEN",
            _transaction_202501("TEST_TX", order_id="TEST_SALE", amount="90000"),
            currency="VND",
            amount="90000",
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
        return _transaction_page("TEST_EMPTY", currency="VND")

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
        if "TEST_OLDER" in path:
            return _transaction_page(
                "TEST_OLDER",
                _transaction_202501("TEST_TX_OLD", order_id="TEST_UNKNOWN"),
                currency="VND",
            )
        return _transaction_page(
            "TEST_ISSUED", _transaction_202501("TEST_TX_NEW"), currency="VND"
        )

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
                return _page(statements=[_header("TEST_FAILED", OLD, amount="2000")])
            return _page(statements=[])
        if outage:
            return {"code": 500, "message": "TEST_DOWN"}
        return _transaction_page(
            "TEST_FAILED",
            _transaction_202501("TEST_TX2", amount="2000"),
            currency="VND",
            amount="2000",
        )

    with pytest.raises(finance.UpstreamJobError):
        _tick(db_session, owner, proxy)
    with db_session.begin():
        assert _state(db_session, "TEST_FAILED") == "FAILED"
    outage = False
    assert _tick(db_session, owner, proxy).rows_inserted == 1
    assert _state(db_session, "TEST_FAILED") == "PAID"


def test_invalid_last_page_keeps_issuance_unpublished_then_reruns_once(
    db_session, owner
) -> None:
    """No prefix or PAID header from an unbalanced bill may be visible in either ledger."""
    sid = "TEST_BALANCE"
    correction = "-24"
    stamp = WINDOW + 60

    def proxy(method: str, path: str, *, body: dict) -> dict:
        assert method == "GET" and not db_session.in_transaction()
        if path == "/finance/202309/statements":
            return _page(statements=[_header(sid, stamp)])
        assert path == f"/finance/202501/statements/{sid}/statement_transactions"
        if "page_token" not in body:
            page = _transaction_page(
                sid, _transaction_202501("TEST_CREDIT", amount="125"), currency="VND"
            )
            page["data"]["next_page_token"] = "TEST_NEXT"
        else:
            assert body["page_token"] == "TEST_NEXT"
            page = _transaction_page(
                sid,
                _transaction_202501("TEST_DEBIT", amount=correction),
                currency="VND",
            )
        page["data"]["total_count"] = 2
        return page

    def cursor() -> int | None:
        return watermarks.get_cursor(
            db_session, job_name=finance.STATEMENTS_JOB_NAME, scope=SCOPE
        )

    def snapshot() -> tuple:
        return tuple(
            db_session.execute(
                text("""
                SELECT count(DISTINCT s.id), count(t.id), sum(c.amount)
                FROM finance_next.settlement_statements s
                LEFT JOIN finance_next.settlement_transactions t ON t.statement_version_id=s.id
                LEFT JOIN finance_next.settlement_components c
                    ON c.transaction_id=t.id AND c.component_code='SETTLEMENT'
                WHERE s.shop_pk=:pk AND s.external_statement_id=:sid
            """),
                {"pk": owner[0], "sid": sid},
            ).one()
        )

    with pytest.raises(finance.InvalidTransactionPage, match="sum mismatch"):
        _tick(db_session, owner, proxy)
    with db_session.begin():
        assert cursor() == WINDOW * 1000
        assert (
            db_session.scalar(
                select(SettlementStatement.id).where(
                    SettlementStatement.external_statement_id == sid
                )
            )
            is None
        )
        assert snapshot() == (0, 0, None)
        assert (
            db_session.scalar(
                select(SyncIssue.external_id).where(
                    SyncIssue.external_id == sid,
                    SyncIssue.issue_type == "INVALID_TRANSACTION_PAGE",
                )
            )
            == sid
        )

    correction = "-25"
    for _ in range(2):
        assert _tick(db_session, owner, proxy).rows_failed == 0
        with db_session.begin():
            assert cursor() == stamp * 1000
            assert _state(db_session, sid) == "PAID"
            assert snapshot() == (1, 2, 100)
            amounts = db_session.scalars(
                select(SettlementComponent.amount)
                .join(
                    SettlementTransaction,
                    SettlementTransaction.id == SettlementComponent.transaction_id,
                )
                .join(
                    SettlementStatement,
                    SettlementStatement.id
                    == SettlementTransaction.settlement_statement_id,
                )
                .where(
                    SettlementStatement.external_statement_id == sid,
                    SettlementComponent.component_code == "SETTLEMENT",
                )
            )
            assert sorted(amounts) == [-25, 125]


def test_replay_cannot_replace_202309_transaction_id_with_balanced_202501_row(
    db_session, owner, monkeypatch
) -> None:
    """A changed ID would double the old ledger even though both totals balance."""
    from datetime import UTC, datetime

    from tests.jobs_tiktok._finance_fixtures import (
        _statement_transaction_payload_202309,
    )

    sid = "TEST_REPLAY_BILL"
    stamp = WINDOW + 60
    original = _statement_transaction_payload_202309(
        "TEST_OLD_TX", order_id="TEST_REPLAY_ORDER", settlement_amount="100"
    )
    old_path = "/finance/202309/statements/{statement_id}/statement_transactions"
    with monkeypatch.context() as legacy, db_session.begin():
        legacy.setattr(finance, "STATEMENT_TRANSACTIONS_TEMPLATE", old_path)
        order = SalesOrder(
            shop_pk=owner[0], order_id=original["order_id"], currency="VND"
        )
        db_session.add(order)
        stmt_id = _seed(db_session, owner[1], sid, stamp)
        old_raw = finance._store_raw(
            db_session,
            endpoint=old_path.format(statement_id=sid),
            external_id=original["id"],
            payload=original,
        )
        tx_id = finance._upsert_transaction(
            db_session,
            stmt_id=stmt_id,
            fields={**finance._parse_transaction(original), "order_pk": order.id},
            raw_record_id=old_raw.id,
        )
        finance._write_components(db_session, transaction_id=tx_id, raw=original)
        finance.snapshots.statement(
            db_session,
            owner[0],
            _header(sid, stamp, "PROCESSING"),
            [original],
            datetime.now(UTC),
        )

    def proxy(method: str, path: str, *, body: dict) -> dict:
        assert method == "GET" and not db_session.in_transaction()
        if path == "/finance/202309/statements":
            assert "statement_time_lt" not in body
            return _page(statements=[_header(sid, stamp)])
        assert path == f"/finance/202501/statements/{sid}/statement_transactions"
        return _transaction_page(
            sid,
            _transaction_202501("TEST_NEW_TX", order_id=original["order_id"]),
            currency="VND",
        )

    result = _tick(db_session, owner, proxy)
    assert (result.rows_failed, result.rows_inserted) == (1, 0)
    assert (
        watermarks.get_cursor(
            db_session, job_name=finance.STATEMENTS_JOB_NAME, scope=SCOPE
        )
        == WINDOW * 1000
    )
    assert (
        db_session.scalar(
            select(SyncIssue.issue_type).where(SyncIssue.external_id == sid)
        )
        == "INVALID_TRANSACTION_PAGE"
    )
    assert _state(db_session, sid) == "PROCESSING"
    assert db_session.execute(
        select(
            SettlementTransaction.external_transaction_id, SettlementComponent.amount
        )
        .join(
            SettlementComponent,
            SettlementComponent.transaction_id == SettlementTransaction.id,
        )
        .where(
            SettlementTransaction.settlement_statement_id == stmt_id,
            SettlementComponent.component_code == "SETTLEMENT",
        )
    ).all() == [("TEST_OLD_TX", 100)]
    assert db_session.execute(
        text("""
            SELECT s.payment_status, t.external_transaction_id, c.amount
            FROM finance_next.settlement_statements s
            JOIN finance_next.settlement_transactions t ON t.statement_version_id=s.id
            JOIN finance_next.settlement_components c ON c.transaction_id=t.id
            WHERE s.shop_pk=:pk AND s.external_statement_id=:sid AND c.component_code='SETTLEMENT'
        """),
        {"pk": owner[0], "sid": sid},
    ).all() == [("PROCESSING", "TEST_OLD_TX", 100)]
