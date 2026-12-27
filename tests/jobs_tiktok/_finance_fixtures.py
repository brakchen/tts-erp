"""test_finance_job 共享的测试夹具与 payload 构造函数（由 test_finance_job.py 无损拆分而来）。"""


from __future__ import annotations

from decimal import Decimal

from sqlalchemy import or_, select

from tts_erp_v2.db.models import (
    ChannelAccount,
    Credentials,
    Payout,
    SalesOrder,
    SettlementStatement,
    SettlementTransaction,
    SyncCursor,
)

# ─── Test helpers ───────────────────────────────────────────────────


class FakeProxy:
    """Routes by endpoint path. Three independent feeds, one per sub-job.

    The fake records every call so tests can assert which body keys were
    sent on which call (e.g. that statements DO get a ``statement_time``
    filter even when payouts haven't moved).
    """

    def __init__(
        self,
        *,
        payouts_pages,
        statements_pages,
        transactions_pages,
    ):
        self.payouts_pages = list(payouts_pages)
        self.statements_pages = list(statements_pages)
        self.transactions_pages = list(transactions_pages)
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(self, method: str, path: str, body=None):
        self.calls.append((method, path, body))
        if "/finance/202309/payments" in path and "statements" not in path:
            return (
                self.payouts_pages.pop(0)
                if self.payouts_pages
                else {"code": 0, "data": {"payments": []}}
            )
        if path.rstrip("/").endswith("/finance/202309/statements"):
            return (
                self.statements_pages.pop(0)
                if self.statements_pages
                else {"code": 0, "data": {"statements": []}}
            )
        if path.startswith("/finance/202501/statements/") and path.endswith("/statement_transactions"):
            assert method == "GET" and body["sort_field"] == "order_create_time"
            return self.transactions_pages.pop(0)
        return {"code": 404, "message": f"unmocked path: {path}"}


def _make_account(session) -> ChannelAccount:
    cred = Credentials(
        provider="tiktok",
        external_account_id="TEST_TT_FIN_SHOP",
        ciphertext=b"\x00" * 32,
    )
    session.add(cred)
    session.flush()
    acct = ChannelAccount(
        platform="tiktok",
        shop_id="TEST_TT_FIN_SHOP",
        credential_id=cred.id,
        status="active",
    )
    session.add(acct)
    session.flush()
    return acct


def _payout_payload(pid: str, *, update_time: int = 1_700_001_000):
    return {
        "payment_id": pid,
        "payment_status": "SETTLED",
        "currency": "USD",
        "amount": "100.00",
        "update_time": update_time,
        "create_time": update_time - 1000,
    }


def _statement_payload(
    sid: str,
    *,
    payment_id: str | None = None,
    statement_time: int = 1_700_001_000,
    amount: str = "100",
    currency: str = "USD",
):
    out = {
        "id": sid,
        "statement_time": statement_time,
        "currency": currency,
        "settlement_amount": amount,
        "period": {"start_date": "2026-08-01", "end_date": "2026-08-31"},
    }
    if payment_id is not None:
        out["payment_id"] = payment_id
    return out


def _transaction_202501(
    tid: str,
    *,
    amount: str = "100",
    order_id: str | None = None,
    fee_amount: str | None = None,
) -> dict:
    row = {
        "id": tid,
        "type": "ORDER" if order_id else "ADJUSTMENT",
        "settlement_amount": amount,
        "order_create_time": 1_700_001_000,
    }
    if order_id:
        row["order_id"] = order_id
    if fee_amount is not None:
        row["fee_tax_amount"] = fee_amount
    return row


def _transaction_page(
    sid: str, *rows: dict, currency: str = "USD", amount: str = "100"
) -> dict:
    """202501 detail endpoint. Metadata is independent of rows so tests can send bad totals."""
    return {
        "code": 0,
        "data": {
            "id": sid,
            "currency": currency,
            "status": "SETTLED",
            "total_count": len(rows),
            "total_settlement_amount": amount,
            "transactions": list(rows),
            "next_page_token": "",
        },
    }


def _transaction_payload(tid: str, *, fee_amount: str | None = "1.50"):
    """202309 statement_transactions shape: flat ``*_amount`` fields."""
    tx = {"transaction_id": tid, "transaction_time": 1_700_001_000}
    if fee_amount is not None:
        tx["fee_amount"] = fee_amount
    return tx


def _payout_payload_202309(pid: str, *, amount: str = "3928553"):
    """Real 202309 /payments payload: top-level ``id`` + NESTED money.

    Live shape (2026-09-05): ``amount`` / ``settlement_amount`` are
    ``{"value": "...", "currency": "VND"}`` objects, NOT flat scalars.
    This is the shape the pre-fix ``_parse_payout`` silently dropped
    (``raw.get("amount")`` → dict → ``None``).
    """
    return {
        "id": pid,
        "amount": {"value": amount, "currency": "VND"},
        "status": "PAID",
        "create_time": 1_700_001_000,
        "paid_time": 1_700_001_100,
        "exchange_rate": "1",
        "settlement_amount": {"value": amount, "currency": "VND"},
        "payment_amount_before_exchange": {"value": amount, "currency": "VND"},
    }


def _statement_transaction_payload_202309(
    tid: str, *, order_id: str | None = None, settlement_amount: str = "374012"
):
    """Real 202309 statement_transactions payload: flat money fields +
    optional upstream ``order_id`` linking the line to a sales order.
    """
    tx = {
        "id": tid,
        "type": "ORDER",
        "currency": "VND",
        "settlement_amount": settlement_amount,
        "order_create_time": 1_700_001_000,
    }
    if order_id is not None:
        tx["order_id"] = order_id
    return tx


def _make_sales_order(session, account: ChannelAccount, order_id: str) -> SalesOrder:
    order = SalesOrder(
        shop_pk=account.id,
        order_id=order_id,
        status="COMPLETED",
        currency="VND",
        payment_amount=Decimal("539477.0000"),
        total_amount=Decimal("539477.0000"),
    )
    session.add(order)
    session.flush()
    return order


def _cursor_value(session, *, job_name: str, scope: str) -> int | None:
    row = session.execute(
        select(SyncCursor).where(
            SyncCursor.job_name == job_name,
            SyncCursor.scope == scope,
        )
    ).scalar_one_or_none()
    return row.cursor_epoch_ms if row else None


def _test_account_statements(
    session, account: ChannelAccount
) -> list[SettlementStatement]:
    """Return SettlementStatements whose payout belongs to ``account``
    OR whose ``payout_id IS NULL`` (V3 §14.3：payment_id 缺失的 statement
    以 NULL payout_id 入库，join Payout 会漏掉）。

    The shared ``db_session`` fixture joins an outer rollback
    transaction, so reads see committed production data (1080 replicated
    SettlementStatement rows from the audit we're fixing). Tests must
    scope all ``finance.*`` row assertions to the per-test
    ChannelAccount to avoid leaking prod rows into ``[]`` checks.
    """
    return list(
        session.execute(
            select(SettlementStatement)
            .outerjoin(Payout, SettlementStatement.payout_id == Payout.id)
            .where(or_(Payout.shop_pk == account.id, SettlementStatement.payout_id.is_(None)))
        )
        .scalars()
        .all()
    )


def _test_account_transactions(
    session, account: ChannelAccount
) -> list[SettlementTransaction]:
    """Return SettlementTransactions under test-account statements.

    See ``_test_account_statements`` for the scoping rationale.
    """
    return list(
        session.execute(
            select(SettlementTransaction)
            .join(
                SettlementStatement,
                SettlementTransaction.settlement_statement_id == SettlementStatement.id,
            )
            .join(Payout, SettlementStatement.payout_id == Payout.id)
            .where(Payout.shop_pk == account.id)
        )
        .scalars()
        .all()
    )
