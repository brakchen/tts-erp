"""finance 202309 与 202501 payload 形态、交易订单解析、组件拆解与重开 statement 回归（由 test_finance_job.py 无损拆分而来）。"""


from __future__ import annotations

import pytest
from sqlalchemy import select

from tests._job_invocation import invoke_seeded_job
from tests.jobs_tiktok._finance_fixtures import (
    FakeProxy,
    _make_account,
    _make_sales_order,
    _payout_payload,
    _payout_payload_202309,
    _statement_payload,
    _statement_transaction_payload_202309,
    _test_account_statements,
    _test_account_transactions,
    _transaction_202501,
    _transaction_page,
)
from tts_erp_v2.db.models import (
    Payout,
    RawRecord,
    SettlementComponent,
    SettlementTransaction,
    SyncIssue,
)
from tts_erp_v2.jobs.tiktok import finance as finance_job
from tts_erp_v2.sync_worker.job_runner import run_with_sync_job

# ─── Regression: real 202309 payload shapes (audit 2026-09-05) ────
#
# Live /finance/202309/payments payloads carry amounts as NESTED
# ``{"value": ..., "currency": ...}`` objects; the pre-fix parser read
# ``raw.get("amount")`` / ``raw.get("currency")`` as flat scalars, so
# every finance.payouts row landed with amount=NULL currency=NULL.
# statement_transactions rows carry an upstream ``order_id`` that was
# never resolved → settlement_transactions.order_pk stayed NULL for the
# whole table (订单×结算无法对账).


def test_finance_payout_nested_amount_currency_persisted(db_session) -> None:
    """A real 202309 payments payload (nested money objects) must persist
    amount + currency on finance.payouts — regression for the audit that
    found all 30 prod rows with amount=NULL currency=NULL.
    """
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[
            {"code": 0, "data": {"payments": [_payout_payload_202309("PAY_N1")]}}
        ],
        statements_pages=[],
        transactions_pages=[],
    )
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    assert result.rows_inserted == 1
    payout = db_session.execute(
        select(Payout).where(Payout.external_payout_id == "PAY_N1")
    ).scalar_one()
    assert payout.amount == pytest.approx(3_928_553)
    assert payout.currency == "VND"
    assert payout.status == "PAID"


def test_finance_transaction_order_pk_resolved(db_session) -> None:
    """statement_transactions payloads carry upstream ``order_id``; the
    transaction row must link (order_pk) to the matching sales order.
    """
    account = _make_account(db_session)
    order = _make_sales_order(db_session, account, "TEST_TT_FIN_ORD1")
    proxy = FakeProxy(
        payouts_pages=[
            {"code": 0, "data": {"payments": [_payout_payload_202309("PAY_N2")]}}
        ],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [
                        _statement_payload(
                            "STM_N2", payment_id="PAY_N2", amount="374012", currency="VND"
                        )
                    ],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            _transaction_page(
                "STM_N2",
                _transaction_202501("TXN_N2", order_id=order.order_id, amount="374012"),
                currency="VND",
                amount="374012",
            )
        ],
    )
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    txn = db_session.execute(
        select(SettlementTransaction).where(
            SettlementTransaction.external_transaction_id == "TXN_N2"
        )
    ).scalar_one()
    assert txn.order_pk == order.id


def test_finance_transaction_unresolved_order_sync_issue(db_session) -> None:
    """order_id present but no matching sales order row → transaction is
    still ingested (order sync may lag) with order_pk NULL, and the gap
    is surfaced as a SyncIssue for later back-fill.
    """
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[
            {"code": 0, "data": {"payments": [_payout_payload_202309("PAY_N3")]}}
        ],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [
                        _statement_payload(
                            "STM_N3", payment_id="PAY_N3", amount="374012", currency="VND"
                        )
                    ],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            _transaction_page(
                "STM_N3",
                _transaction_202501("TXN_N3", order_id="TEST_TT_FIN_ORD_MISSING", amount="374012"),
                currency="VND",
                amount="374012",
            )
        ],
    )
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    txn = db_session.execute(
        select(SettlementTransaction).where(
            SettlementTransaction.external_transaction_id == "TXN_N3"
        )
    ).scalar_one()
    # Still ingested (order sync may simply lag a tick), link left NULL.
    assert txn.order_pk is None
    issues = (
        db_session.execute(
            select(SyncIssue).where(
                SyncIssue.job_name == "tiktok.finance",
                SyncIssue.issue_type == "TXN_ORDER_NOT_FOUND",
                SyncIssue.external_id == "TXN_N3",
            )
        )
        .scalars()
        .all()
    )
    assert len(issues) == 1
    assert issues[0].details["order_id"] == "TEST_TT_FIN_ORD_MISSING"


def test_finance_components_full_breakdown_uppercase_codes(db_session) -> None:
    """A nested 202501 transaction payload must expand each supported
    ``*_amount`` field into a component with the v3 uppercase code
    (``gross_sales_amount`` → ``GROSS_SALES``, etc.), not just the net
    ``settlement_amount`` under its raw lowercase name. Explicit zeros are
    stored too (2026-09-07 D2, spu-roi-v7-refactor §3.5).

    Regression (audit 2026-09-06): the old allowlist used lowercase stems
    (``fee``/``refund``/``platform_commission``…) that never match upstream
    keys, so the fee/gross/refund breakdown only ever lived in raw payloads.
    """
    account = _make_account(db_session)
    order = _make_sales_order(db_session, account, "TEST_TXN_BR1_ORDER")
    tx = {
        **_transaction_202501(
            "TXN_BR1", order_id=order.order_id, amount="374012", fee_amount="-165465"
        ),
        "revenue_breakdown": {
            "subtotal_before_discount_amount": "899128",
            "seller_discount_amount": "-359651",
        },
        "fee_tax_breakdown": {"fee": {"platform_commission_amount": "-80922"}},
        "supplementary_component": {
            "customer_payment_amount": "539477",
            "customer_refund_amount": "0",  # 显式零也落库（2026-09-07 D2）
        },
    }
    proxy = FakeProxy(
        payouts_pages=[
            {"code": 0, "data": {"payments": [_payout_payload_202309("PAY_BR1")]}}
        ],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [
                        _statement_payload(
                            "STM_BR1", payment_id="PAY_BR1", amount="374012", currency="VND"
                        )
                    ],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            _transaction_page("STM_BR1", tx, currency="VND", amount="374012")
        ],
    )
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    txn = db_session.execute(
        select(SettlementTransaction).where(
            SettlementTransaction.external_transaction_id == "TXN_BR1"
        )
    ).scalar_one()
    comps = {
        c.component_code: c
        for c in db_session.execute(
            select(SettlementComponent).where(
                SettlementComponent.transaction_id == txn.id
            )
        ).scalars()
    }
    assert set(comps) == {
        "GROSS_SALES",
        "CUSTOMER_PAYMENT",
        "PLATFORM_COMMISSION",
        "SELLER_DISCOUNT",
        "FEE",
        "SETTLEMENT",
        "CUSTOMER_REFUND",  # 显式 0 行（D2）
    }
    assert comps["GROSS_SALES"].amount == pytest.approx(899_128)
    assert comps["PLATFORM_COMMISSION"].amount == pytest.approx(-80_922)
    assert comps["FEE"].amount == -165_465
    assert comps["CUSTOMER_PAYMENT"].amount == 539_477
    assert comps["SELLER_DISCOUNT"].amount == -359_651
    assert comps["SETTLEMENT"].amount == pytest.approx(374_012)
    assert comps["CUSTOMER_REFUND"].amount == 0
    assert all(c.currency == "VND" for c in comps.values())
    # source_order tracks the upstream field index (traceability contract).
    orders = [c.source_order for c in comps.values()]
    assert all(o is not None for o in orders)


def test_finance_transaction_time_from_order_create_time(db_session) -> None:
    """202501 transaction payloads carry no ``transaction_time``; the time
    must fall back to ``order_create_time`` (also the endpoint's required
    sort_field) so settlement_transactions.transaction_time is never NULL.

    Regression (audit 2026-09-06): pre-fix every row landed NULL (545/545
    in prod) because the parser only read the absent ``transaction_time``.
    """
    from datetime import UTC, datetime

    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[
            {"code": 0, "data": {"payments": [_payout_payload_202309("PAY_BR2")]}}
        ],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [
                        _statement_payload(
                            "STM_BR2", payment_id="PAY_BR2", amount="100", currency="VND"
                        )
                    ],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            _transaction_page(
                "STM_BR2",
                {**_transaction_202501("TXN_BR2"), "order_create_time": 1_700_010_000},
                currency="VND",
            )
        ],
    )
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    txn = db_session.execute(
        select(SettlementTransaction).where(
            SettlementTransaction.external_transaction_id == "TXN_BR2"
        )
    ).scalar_one()
    assert txn.transaction_time == datetime.fromtimestamp(1_700_010_000, tz=UTC)


def test_finance_reissued_statement_id_updates_one_statement(db_session) -> None:
    """Upstream listing one settlement under a second statement id.

    2026-12-15/16 regression: the same settlement arrived under two upstream
    ids; both were stored as separate statements and the finance overview
    counted the money twice. A payload that matches the stored statement's
    shop, statement time, currency and money split is a revision of it.
    """
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.queries import Scope, query
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    now = datetime.now(UTC)
    first = {
        **_statement_payload("TEST_FIRST_ID"),
        "currency": "VND",
        "payment_status": "PROCESSING",
        "settlement_amount": "25596276",
        "revenue_amount": "37227955",
        "fee_amount": "-9892079",
        "adjustment_amount": "17600",
        "net_sales_amount": "37227955",
        "shipping_cost_amount": "-1757200",
    }
    tx = _statement_transaction_payload_202309("TEST_TX", settlement_amount="25596276")
    writer.statement(db_session, shop, first, [tx], now - timedelta(minutes=1))
    reissued = {**first, "id": "TEST_SECOND_ID", "payment_status": "PAID",
                "payment_id": "TEST_PAY"}
    writer.statement(db_session, shop, reissued, [tx], now)
    writer.statement(db_session, shop, reissued, [tx], now)
    rows = db_session.execute(
        text(
            "SELECT external_statement_id, revision, payment_status, external_payout_id, detail_count "
            "FROM finance_next.settlement_statements WHERE shop_pk=:pk ORDER BY id"
        ),
        {"pk": shop},
    ).all()
    assert [row.external_statement_id for row in rows] == ["TEST_FIRST_ID", "TEST_FIRST_ID"]
    assert [row.revision for row in rows] == [1, 2]
    assert rows[-1].payment_status == "PAID"
    assert rows[-1].external_payout_id == "TEST_PAY"
    assert rows[-1].detail_count == 1
    scope = Scope((shop,), db_session.scalar(text("SELECT clock_timestamp()")))
    assert len(list(query(db_session, "statements", scope))) == 1


def test_finance_reissued_statement_keeps_details_from_second_id(db_session) -> None:
    """A header-only first id and a detail-bearing second id are one statement."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    now = datetime.now(UTC)
    header = {
        **_statement_payload("TEST_FIRST_ID", payment_id="TEST_PAY"),
        "currency": "VND",
        "payment_status": "PAID",
        "settlement_amount": "3181787",
        "revenue_amount": "4685307",
        "fee_amount": "-1422520",
        "adjustment_amount": "0",
        "net_sales_amount": "4685307",
        "shipping_cost_amount": "-81000",
    }
    writer.statement(db_session, shop, header, [], now - timedelta(minutes=1))
    reissued = {**header, "id": "TEST_SECOND_ID"}
    items = [
        _statement_transaction_payload_202309("TEST_TX_A", settlement_amount="2000000"),
        _statement_transaction_payload_202309("TEST_TX_B", settlement_amount="1181787"),
    ]
    writer.statement(db_session, shop, reissued, items, now)
    writer.statement(db_session, shop, reissued, items, now)
    # A later header-only duplicate must keep the details already stored.
    writer.statement(db_session, shop, {**header, "id": "TEST_SECOND_ID"}, [], now)
    rows = db_session.execute(
        text(
            "SELECT external_statement_id, detail_count FROM finance_next.settlement_statements "
            "WHERE shop_pk=:pk ORDER BY id"
        ),
        {"pk": shop},
    ).all()
    assert [row.external_statement_id for row in rows] == ["TEST_FIRST_ID", "TEST_FIRST_ID"]
    assert [row.detail_count for row in rows] == [0, 2]
    assert db_session.scalar(
        text(
            "SELECT count(*) FROM finance_next.settlement_transactions t "
            "JOIN finance_next.settlement_statements s ON s.id=t.statement_version_id "
            "WHERE s.shop_pk=:pk"
        ),
        {"pk": shop},
    ) == 2
    assert db_session.scalar(
        text(
            "SELECT count(*) FROM integration.sync_issues "
            "WHERE issue_type='FINANCE_SNAPSHOT_DEFERRED' AND external_id='TEST_SECOND_ID'"
        )
    ) == 0


def test_finance_job_stores_reissued_statement_once(db_session) -> None:
    """The job writes one statement (both schemas) for two upstream ids."""
    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.queries import Scope, query

    account = _make_account(db_session)
    bill = {
        **_statement_payload("TEST_STMT_FIRST", payment_id="PAY_R1"),
        "payment_status": "PAID",
        "settlement_amount": "100",
        "revenue_amount": "120",
        "fee_amount": "-20",
        "adjustment_amount": "0",
        "net_sales_amount": "120",
        "shipping_cost_amount": "0",
    }
    tx = _transaction_202501("TEST_TX_R1", fee_amount="-20")
    proxy = FakeProxy(
        payouts_pages=[{"code": 0, "data": {"payments": [_payout_payload("PAY_R1")]}}],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [bill, {**bill, "id": "TEST_STMT_SECOND"}],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            _transaction_page("TEST_STMT_FIRST", tx),
            _transaction_page("TEST_STMT_SECOND", tx),
        ],
    )
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    assert db_session.scalar(
        text(
            "SELECT count(DISTINCT external_statement_id) FROM finance_next.settlement_statements "
            "WHERE shop_pk=:pk"
        ),
        {"pk": account.id},
    ) == 1
    assert len(_test_account_statements(db_session, account)) == 1
    (transaction,) = _test_account_transactions(db_session, account)
    raw = db_session.get(RawRecord, transaction.raw_record_id)
    assert raw.endpoint == "/finance/202501/statements/TEST_STMT_FIRST/statement_transactions"
    scope = Scope((account.id,), db_session.scalar(text("SELECT clock_timestamp()")))
    assert len(list(query(db_session, "statements", scope))) == 1
