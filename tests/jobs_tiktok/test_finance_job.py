"""TDD tests for jobs.tiktok.finance — payouts + statements + components.

Contract under test (Lane 2 refactor, 2026-08-31)
------------------------------------------------
* ``payouts`` and ``statements`` are TWO independent sub-jobs sharing
  one ``run(session, *, proxy_call, shop_id)`` entry point. They
  maintain SEPARATE watermarks under ``tiktok.finance.payouts`` and
  ``tiktok.finance.statements`` respectively.
* ``statements`` is no longer nested inside the payout loop. Each
  statement row is upserted once, with ``payout_id`` resolved via the
  upstream ``payment_id`` field — never fanned out by iterating
  payouts. This fixes the 24× replication bug (1080 statements vs 45
  real).
* Statements whose upstream payload lacks ``payment_id`` are surfaced
  as ``SyncIssue(issue_type='STATEMENT_PAYMENT_ID_MISSING')`` and
  skipped — the cursor does NOT advance past them.
* Upstream failures on the statements / transactions walk are
  re-raised (no silent ``raw_statements=[]`` / ``raw_txns=[]``).
  ``run_with_sync_job`` will mark the run 'failed' and the watermark
  stays put.
* Late statements (whose owning payout no longer updates) still get
  picked up because the statements cursor advances independently.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import or_, select

from tests._job_invocation import invoke_seeded_job
from tts_erp_v2.db.models import (
    ChannelAccount,
    Credentials,
    Payout,
    RawRecord,
    SalesOrder,
    SettlementComponent,
    SettlementStatement,
    SettlementTransaction,
    SyncCursor,
    SyncIssue,
    SyncJob,
)
from tts_erp_v2.jobs.tiktok import finance as finance_job
from tts_erp_v2.sync_worker.job_runner import run_with_sync_job

pytestmark = [pytest.mark.domain_finance, pytest.mark.layer_integration]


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
        if "/statement_transactions" in path:
            return (
                self.transactions_pages.pop(0)
                if self.transactions_pages
                else {"code": 0, "data": {"statement_transactions": []}}
            )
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
    sid: str, *, payment_id: str | None = None, statement_time: int = 1_700_001_000
):
    out = {
        "id": sid,
        "statement_time": statement_time,
        "currency": "USD",
        "period": {"start_date": "2026-08-01", "end_date": "2026-08-31"},
    }
    if payment_id is not None:
        out["payment_id"] = payment_id
    return out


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


# ─── Existing happy-path coverage (updated to new endpoints) ───────


@pytest.mark.parametrize("parallel", [False, True])
def test_finance_payouts_statements_transactions_components(db_session, monkeypatch, parallel) -> None:
    from scripts.oneoff_seed_finance_next import seed
    from tts_erp_v2.analytics.finance.acceptance import audit

    monkeypatch.setenv("TTS_ERP_FINANCE_PARALLEL", "1" if parallel else "0")
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[{"code": 0, "data": {"payments": [_payout_payload("PAY1")]}}],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [_statement_payload("STM1", payment_id="PAY1")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            {
                "code": 0,
                "data": {
                    "statement_transactions": [
                        _transaction_payload("TX1", fee_amount="2.50")
                    ],
                    "next_page_token": "",
                },
            }
        ],
    )
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    assert (
        result.rows_inserted == 2
    )  # 1 payout + 1 statement (orchestrator sums sub-jobs)
    payout = db_session.execute(
        select(Payout).where(Payout.external_payout_id == "PAY1")
    ).scalar_one()
    assert payout.external_payout_id == "PAY1"
    stmt = db_session.execute(
        select(SettlementStatement).where(
            SettlementStatement.external_statement_id == "STM1"
        )
    ).scalar_one()
    assert stmt.external_statement_id == "STM1"
    txn = db_session.execute(
        select(SettlementTransaction).where(
            SettlementTransaction.external_transaction_id == "TX1"
        )
    ).scalar_one()
    assert txn.external_transaction_id == "TX1"
    components = (
        db_session.execute(
            select(SettlementComponent).where(
                SettlementComponent.transaction_id == txn.id
            )
        )
        .scalars()
        .all()
    )
    assert len(components) == 1
    assert components[0].component_code == "FEE"
    assert components[0].amount == pytest.approx(2.50)
    counts = audit(db_session, (account.id,))["counts"]
    assert counts["statements"] == int(parallel)
    if not parallel:
        assert seed(db_session)["candidate_statements"] == 1
        assert audit(db_session, (account.id,))["counts"] == counts
        seed(db_session, apply=True)
        from tts_erp_v2.analytics.finance.queries import Scope, query
        assert query(db_session, "statement_check", Scope((account.id,))).one().check_state == "UNVERIFIED"
    assert seed(db_session, apply=True)["candidate_statements"] == 0
    assert audit(db_session, (account.id,))["counts"] == {
        "payouts": 1, "statements": 1, "transactions": int(parallel), "components": int(parallel)
    }


def test_finance_zero_amount_component_written(db_session) -> None:
    """2026-09-07（D2 拍板，spu-roi-v7-refactor §3.5）：显式零值落库。

    上游 53 个 *_amount 字段全部显式传输（0 = "0" 字符串）：显式零 =
    「该维度结算过但金额为 0」（如全额退款单 settlement_amount="0"），
    与字段缺失（None，仍跳过）语义不同。废弃 v3 的 17x-bloat 零跳过规则。
    本 payload 只带 fee_amount="0"：FEE=0 必须落库，其余 52 个缺失字段
    不得造行。"""
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[{"code": 0, "data": {"payments": [_payout_payload("PAY2")]}}],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [_statement_payload("STM2", payment_id="PAY2")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            {
                "code": 0,
                "data": {
                    "statement_transactions": [
                        _transaction_payload("TX2", fee_amount="0")
                    ],
                    "next_page_token": "",
                },
            }
        ],
    )
    _, result = invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    assert (
        result.rows_inserted == 2
    )  # 1 payout + 1 statement (orchestrator sums sub-jobs)
    txn = db_session.execute(
        select(SettlementTransaction).where(
            SettlementTransaction.external_transaction_id == "TX2"
        )
    ).scalar_one()
    components = (
        db_session.execute(
            select(SettlementComponent).where(
                SettlementComponent.transaction_id == txn.id
            )
        )
        .scalars()
        .all()
    )
    assert len(components) == 1  # FEE=0 落库；其余缺失字段不造行
    assert components[0].component_code == "FEE"
    assert components[0].amount == 0


# ─── Lane 2 regression tests ──────────────────────────────────────


def test_finance_statements_have_own_cursor(db_session) -> None:
    """The two sub-jobs write to distinct ``sync_cursors`` rows."""
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[{"code": 0, "data": {"payments": [_payout_payload("PAY3")]}}],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [_statement_payload("STM3", payment_id="PAY3")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            {
                "code": 0,
                "data": {
                    "statement_transactions": [
                        _transaction_payload("TX3", fee_amount="1.00")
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
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    payouts_cursor = _cursor_value(
        db_session, job_name="tiktok.finance.payouts", scope=account.shop_id
    )
    stmts_cursor = _cursor_value(
        db_session,
        job_name="tiktok.finance.statements",
        scope=account.shop_id,
    )
    assert payouts_cursor is not None and payouts_cursor > 0
    assert stmts_cursor is not None and stmts_cursor > 0
    # Both cursors must use the same (statement_time / update_time) source
    # so a 2nd run with no new data is a no-op for both.
    assert payouts_cursor == stmts_cursor


def test_finance_statement_attaches_only_to_own_payout(db_session) -> None:
    """One statement with payment_id=PAY-A must attach to PAY-A only.

    Locks the 24× replication bug: pre-refactor, every payout iterated
    ``/finance/202309/statements`` (GET with body=payment_id dropped by
    proxy_call) → same statement upserted once per payout → 24× fan-out.
    Post-refactor, statements is a top-level pull that resolves its own
    payout_id via the upstream ``payment_id`` field.
    """
    account = _make_account(db_session)
    # Three payouts, only one shares a payment_id with the statement.
    proxy = FakeProxy(
        payouts_pages=[
            {
                "code": 0,
                "data": {
                    "payments": [
                        _payout_payload("PAY_A", update_time=1_700_001_000),
                        _payout_payload("PAY_B", update_time=1_700_001_100),
                        _payout_payload("PAY_C", update_time=1_700_001_200),
                    ],
                },
            }
        ],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [_statement_payload("STM_A", payment_id="PAY_A")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            {
                "code": 0,
                "data": {
                    "statement_transactions": [
                        _transaction_payload("TX_A", fee_amount="1.00")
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
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    payout_a = db_session.execute(
        select(Payout).where(Payout.external_payout_id == "PAY_A")
    ).scalar_one()
    payout_b = db_session.execute(
        select(Payout).where(Payout.external_payout_id == "PAY_B")
    ).scalar_one()
    payout_c = db_session.execute(
        select(Payout).where(Payout.external_payout_id == "PAY_C")
    ).scalar_one()
    # ONE settlement_statement row, attached to PAY_A. Scoped to the test
    # account so production's 1080 replicated rows don't pollute the count.
    stmts = _test_account_statements(db_session, account)
    assert len(stmts) == 1, f"expected 1 statement (got {len(stmts)} — replication bug)"
    assert stmts[0].external_statement_id == "STM_A"
    assert stmts[0].payout_id == payout_a.id
    # No statement ever touched PAY_B / PAY_C.
    assert payout_b.id != stmts[0].payout_id
    assert payout_c.id != stmts[0].payout_id


def test_finance_statement_without_payment_id_ingested_with_null_payout(db_session) -> None:
    """A statement payload lacking ``payment_id`` must be ingested
    with ``payout_id=NULL`` (NOT silently skipped) and a
    ``SyncIssue(STATEMENT_PAYMENT_ID_MISSING)`` recorded. Pre-fix
    (V3 §14.3 之前) 这类 statement 被 continue 跳过→其 transactions 也
    不抓→连带丢 31 个订单的结算数据（生产审计 2026-09-28）。
    """
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[{"code": 0, "data": {"payments": [_payout_payload("PAY_X")]}}],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [_statement_payload("STM_X", payment_id=None)],
                    "next_page_token": "",
                },
            }
        ],
        # 不回 transactions：验证 statement 能入库不依赖 transactions（·
        # 修复后即使 transactions 抓取失败，statement 本体也已在）。
        transactions_pages=[],
    )
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    # Statement 必须入库，且 payout_id 为 NULL
    rows = _test_account_statements(db_session, account)
    assert len(rows) == 1
    assert rows[0].external_statement_id == "STM_X"
    assert rows[0].payout_id is None  # NULL FK
    # SyncIssue 仍然记——人可追“这个 statement 为什么孤儿”
    issues = (
        db_session.execute(
            select(SyncIssue).where(
                SyncIssue.issue_type == "STATEMENT_PAYMENT_ID_MISSING",
                SyncIssue.job_name == "tiktok.finance",
                SyncIssue.external_id == "STM_X",
            )
        )
        .scalars()
        .all()
    )
    assert len(issues) == 1
    # Cursor 推进：statement 本身入库了（V3 §14.1 修复后 watermark 只
    # 按成功入库推进）。“光让 cursor 卡住 → 可能永久退出不了该 case”
    # 的问题由 §14.2 的 stale-issue auto-resolve 兑底。
    stmts_cursor = _cursor_value(
        db_session,
        job_name="tiktok.finance.statements",
        scope=account.shop_id,
    )
    assert stmts_cursor is not None, (
        "statements cursor did not advance for a statement ingeste'd with payout_id=NULL"
    )


def test_finance_upstream_failure_on_statements_raises(db_session) -> None:
    """Statements 5xx must NOT be silently swallowed as ``[]``.

    Pre-refactor: ``except UpstreamJobError: raw_statements=[]`` meant
    a 500 on the statements endpoint advanced the payouts cursor but
    never pulled statements → silent data loss. Post-refactor: the
    exception propagates and ``run_with_sync_job`` marks the run failed.
    """
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[{"code": 0, "data": {"payments": [_payout_payload("PAY_E")]}}],
        statements_pages=[
            {"code": 50000, "message": "internal_error", "data": {}},
        ],
        transactions_pages=[],
    )
    with pytest.raises(finance_job.UpstreamJobError):
        invoke_seeded_job(run_with_sync_job,
            db_session,
            job_name="tiktok.finance",
            credential_id=account.credential_id,
            inner=finance_job.run,
            inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
        )
    # sync_jobs row was committed before the re-raise — fetch it now.
    sync_row = db_session.execute(
        select(SyncJob)
        .where(
            SyncJob.job_name == "tiktok.finance",
            SyncJob.credential_id == account.credential_id,
        )
        .order_by(SyncJob.started_at.desc())
        .limit(1)
    ).scalar_one()
    assert sync_row.status == "failed"
    # The payout WAS ingested (it lives in its own sub-tick), but the
    # statements cursor must not have advanced.
    payout = db_session.execute(
        select(Payout).where(Payout.external_payout_id == "PAY_E")
    ).scalar_one()
    assert payout.id is not None
    assert (
        _cursor_value(
            db_session,
            job_name="tiktok.finance.statements",
            scope=account.shop_id,
        )
        is None
    )


def test_finance_upstream_failure_on_transactions_raises(db_session) -> None:
    """Transactions 5xx must NOT be silently swallowed as ``[]`` either."""
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[{"code": 0, "data": {"payments": [_payout_payload("PAY_F")]}}],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [_statement_payload("STM_F", payment_id="PAY_F")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            {"code": 50000, "message": "internal_error", "data": {}},
        ],
    )
    with pytest.raises(finance_job.UpstreamJobError):
        invoke_seeded_job(run_with_sync_job,
            db_session,
            job_name="tiktok.finance",
            credential_id=account.credential_id,
            inner=finance_job.run,
            inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
        )
    # sync_jobs row was committed before the re-raise — fetch it now.
    sync_row = db_session.execute(
        select(SyncJob)
        .where(
            SyncJob.job_name == "tiktok.finance",
            SyncJob.credential_id == account.credential_id,
        )
        .order_by(SyncJob.started_at.desc())
        .limit(1)
    ).scalar_one()
    assert sync_row.status == "failed"
    # Statement was ingested, transaction was NOT.
    assert (
        db_session.execute(
            select(SettlementStatement).where(
                SettlementStatement.external_statement_id == "STM_F"
            )
        )
        .scalar_one()
        .id
        is not None
    )
    assert _test_account_transactions(db_session, account) == []


def test_finance_late_statement_advances_independently(db_session) -> None:
    """A statement whose owning payout NO LONGER UPDATES still gets pulled.

    Locks the watermark-split requirement: pre-refactor, statements
    shared the payouts ``update_time`` cursor. Once a payout settled
    and stopped bumping ``update_time``, its late-arriving statement
    would be skipped forever. Post-refactor, ``tiktok.finance.statements``
    has its own cursor advancing on ``statement_time``.
    """
    account = _make_account(db_session)
    # Tick 1: payouts has PAY_L, statements has STM_L with payment_id=PAY_L
    # (both at t=1_700_001_000).
    proxy1 = FakeProxy(
        payouts_pages=[
            {
                "code": 0,
                "data": {
                    "payments": [_payout_payload("PAY_L", update_time=1_700_001_000)]
                },
            }
        ],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [
                        _statement_payload(
                            "STM_L", payment_id="PAY_L", statement_time=1_700_001_000
                        )
                    ],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            {
                "code": 0,
                "data": {
                    "statement_transactions": [
                        _transaction_payload("TX_L", fee_amount="1.00")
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
        inner_kwargs={"proxy_call": proxy1, "shop_id": account.shop_id},
    )
    payouts_cursor_after_tick1 = _cursor_value(
        db_session, job_name="tiktok.finance.payouts", scope=account.shop_id
    )
    stmts_cursor_after_tick1 = _cursor_value(
        db_session,
        job_name="tiktok.finance.statements",
        scope=account.shop_id,
    )
    assert payouts_cursor_after_tick1 == stmts_cursor_after_tick1 == 1_700_001_000_000

    # Tick 2: payouts EMPTY (no updates), but a NEW statement arrives
    # for the same payout (statement_time=1_700_005_000 — late).
    proxy2 = FakeProxy(
        payouts_pages=[
            {"code": 0, "data": {"payments": []}},
        ],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [
                        _statement_payload(
                            "STM_L_LATE",
                            payment_id="PAY_L",
                            statement_time=1_700_005_000,
                        )
                    ],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            {
                "code": 0,
                "data": {
                    "statement_transactions": [
                        _transaction_payload("TX_L_LATE", fee_amount="0.50")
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
        inner_kwargs={"proxy_call": proxy2, "shop_id": account.shop_id},
    )
    # The new statement was ingested — the payouts cursor staying put
    # didn't matter, because statements has its own cursor.
    late = db_session.execute(
        select(SettlementStatement).where(
            SettlementStatement.external_statement_id == "STM_L_LATE"
        )
    ).scalar_one()
    assert late.id is not None
    # Payouts cursor unchanged (no new payout updates).
    payouts_cursor_after_tick2 = _cursor_value(
        db_session,
        job_name="tiktok.finance.payouts",
        scope=account.shop_id,
    )
    assert payouts_cursor_after_tick2 == payouts_cursor_after_tick1
    # Statements cursor advanced to the late statement_time.
    stmts_cursor_after_tick2 = _cursor_value(
        db_session,
        job_name="tiktok.finance.statements",
        scope=account.shop_id,
    )
    assert stmts_cursor_after_tick2 is not None
    assert payouts_cursor_after_tick1 is not None
    assert stmts_cursor_after_tick2 > payouts_cursor_after_tick1


def test_finance_statement_without_known_payout_raises_sync_issue(db_session) -> None:
    """Statement's ``payment_id`` references a payout NOT in the DB
    (e.g. payout sync hasn't run yet, or payout was deleted). Must NOT
    silently attach (FK would 500) — surface as a SyncIssue.
    """
    account = _make_account(db_session)
    # No payouts returned at all, but a statement references PAY_GHOST.
    proxy = FakeProxy(
        payouts_pages=[{"code": 0, "data": {"payments": []}}],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [_statement_payload("STM_G", payment_id="PAY_GHOST")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[],
    )
    invoke_seeded_job(run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    issues = (
        db_session.execute(
            select(SyncIssue).where(
                SyncIssue.issue_type == "STATEMENT_PAYOUT_UNRESOLVED"
            )
        )
        .scalars()
        .all()
    )
    assert len(issues) == 1
    assert issues[0].external_id == "STM_G"
    assert issues[0].details["payment_id"] == "PAY_GHOST"
    # Statement NOT ingested. Scoped to the test account (see helper).
    assert _test_account_statements(db_session, account) == []


def test_finance_old_legacy_cursor_name_not_written(db_session) -> None:
    """No row in sync_cursors under the legacy ``tiktok.finance`` name.

    (The old code shared one cursor across payouts + statements. After
    the split, the umbrella ``tiktok.finance`` job_name no longer writes
    a cursor — it just registers ``sync_jobs`` rows.)
    """
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[{"code": 0, "data": {"payments": [_payout_payload("PAY_N")]}}],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [_statement_payload("STM_N", payment_id="PAY_N")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            {
                "code": 0,
                "data": {
                    "statement_transactions": [
                        _transaction_payload("TX_N", fee_amount="1.00")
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
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    legacy = (
        db_session.execute(
            select(SyncCursor).where(SyncCursor.job_name == "tiktok.finance")
        )
        .scalars()
        .all()
    )
    assert legacy == []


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
                    "statements": [_statement_payload("STM_N2", payment_id="PAY_N2")],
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
                            "TXN_N2", order_id=order.order_id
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
                    "statements": [_statement_payload("STM_N3", payment_id="PAY_N3")],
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
                            "TXN_N3", order_id="TEST_TT_FIN_ORD_MISSING"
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
    """A real 202309 transaction payload must expand EVERY present
    ``*_amount`` field into a component with the v3 uppercase code
    (``gross_sales_amount`` → ``GROSS_SALES``, etc.), not just the net
    ``settlement_amount`` under its raw lowercase name. Explicit zeros are
    stored too (2026-09-07 D2, spu-roi-v7-refactor §3.5).

    Regression (audit 2026-09-06): the old allowlist used lowercase stems
    (``fee``/``refund``/``platform_commission``…) that never match upstream
    keys, so the fee/gross/refund breakdown only ever lived in raw payloads.
    """
    account = _make_account(db_session)
    tx = {
        "transaction_id": "TXN_BR1",
        "type": "ORDER",
        "currency": "VND",
        "gross_sales_amount": "899128",
        "customer_payment_amount": "539477",
        "platform_commission_amount": "-80922",
        "seller_discount_amount": "-359651",
        "fee_amount": "-165465",
        "settlement_amount": "374012",
        "customer_refund_amount": "0",  # 显式零也落库（2026-09-07 D2）
    }
    proxy = FakeProxy(
        payouts_pages=[
            {"code": 0, "data": {"payments": [_payout_payload_202309("PAY_BR1")]}}
        ],
        statements_pages=[
            {
                "code": 0,
                "data": {
                    "statements": [_statement_payload("STM_BR1", payment_id="PAY_BR1")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            {"code": 0, "data": {"statement_transactions": [tx], "next_page_token": ""}}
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
    assert comps["SETTLEMENT"].amount == pytest.approx(374_012)
    assert comps["CUSTOMER_REFUND"].amount == 0
    assert all(c.currency == "VND" for c in comps.values())
    # source_order tracks the upstream field index (traceability contract).
    orders = [c.source_order for c in comps.values()]
    assert all(o is not None for o in orders)


def test_finance_transaction_time_from_order_create_time(db_session) -> None:
    """202309 transaction payloads carry no ``transaction_time``; the time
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
                    "statements": [_statement_payload("STM_BR2", payment_id="PAY_BR2")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[
            {
                "code": 0,
                "data": {
                    "statement_transactions": [
                        {
                            "transaction_id": "TXN_BR2",
                            "currency": "VND",
                            "order_create_time": 1_700_010_000,
                        }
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
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    txn = db_session.execute(
        select(SettlementTransaction).where(
            SettlementTransaction.external_transaction_id == "TXN_BR2"
        )
    ).scalar_one()
    assert txn.transaction_time == datetime.fromtimestamp(1_700_010_000, tz=UTC)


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
    stmt_payload = _statement_payload("STM_R1", payment_id="PAY_R1")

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


def test_parallel_snapshot_replay(db_session):
    from datetime import UTC, datetime

    from tts_erp_v2.analytics.finance.acceptance import audit
    from tts_erp_v2.analytics.finance.queries import Scope, query
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    scope = Scope((shop,))
    header = {**_statement_payload("TEST_NEXT"), "payment_status": "PROCESSING"}
    item = {"order_create_time": 1700000000, "id":"TEST_TX", "type":"ORDER", "order_id":"TEST_ORDER", "settlement_amount":"0"}
    def publish():
        writer.statement(db_session, shop, header, [item], datetime.now(UTC))
    publish()
    publish()
    assert query(db_session,"statements",scope).one().revision == 1
    assert query(db_session,"orders",scope).one().processing_net == 0
    header.update(payment_status="PAID", payment_id="TEST_PAYOUT")
    item["settlement_amount"]="-11"
    publish()
    assert query(db_session,"statements",scope).one().link_state == "WAITING"
    assert query(db_session,"orders",scope).one().paid_net == -11
    from sqlalchemy import text
    assert not db_session.scalar(text("""
        SELECT count(*) FROM integration.raw_records WHERE external_id IN ('TEST_NEXT','TEST_TX')
        AND endpoint LIKE '/finance/%'"""))
    dated = Scope((shop,), start=datetime(2023, 1, 1, tzinfo=UTC))
    assert query(db_session, "orders", dated).one().paid_net == -11
    assert not writer.capture(db_session, shop, "TEST_NEXT", writer.statement, header, [], datetime.now(UTC))
    assert query(db_session,"statements",scope).one().revision == 2
    assert audit(db_session,(shop,))["counts"]["components"] == 1


def test_finance_center_read_models(db_session):
    from datetime import UTC, date, datetime

    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.center import Reader
    from tts_erp_v2.api.v2 import finance_models as m
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    for index, net in enumerate(("190", "110")):
        header = _statement_payload(
            f"TEST_B{index}", payment_id="TEST_PAY", statement_time=1700001000 - index * 86400
        )
        header.update(payment_status="PAID", settlement_amount=net)
        item = {"order_create_time": 1700000000, "id": f"TEST_TX{index}", "type": "ORDER",
                "order_id": "TEST_ORDER", "settlement_amount": net}
        writer.statement(db_session, shop, header, [item], datetime.now(UTC))
    raw_id = db_session.scalar(text(
        "SELECT raw_record_id FROM finance_next.settlement_statements WHERE shop_pk=:pk LIMIT 1"
    ), {"pk": shop})
    money = {"value": "280", "currency": "USD"}
    writer.payout(db_session, shop, {"id": "TEST_PAY", "amount": money, "status": "PAID",
                  "settlement_amount": money, "paid_time": 1700001100}, raw_id, datetime.now(UTC))
    q = {"start": date(2023, 11, 15), "end": date(2023, 11, 15), "resource": "overview",
         "lo": datetime(2023, 11, 14, 17, tzinfo=UTC), "hi": datetime(2023, 11, 15, 17, tzinfo=UTC),
         "currency": "USD", "as_of": db_session.scalar(text("SELECT clock_timestamp()"))}
    # Domain arrays must decode as text[] through the application driver.
    codes = db_session.execute(text(
        "SELECT array_agg(distinct cast(settlement_currency as text)) FROM finance_next.payouts WHERE shop_pk=:pk"
    ), {"pk": shop}).scalar_one()
    assert codes == ["USD"]
    shops = {shop: m.Shop(shopPk=str(shop), label="TEST_store")}
    reader = Reader(db_session, shops, q, 1)
    meta, _ = reader.metadata()
    meta["coverage"] = "OBSERVED"
    result = m.Overview(meta=meta, **reader.overview())
    assert result.totals.billedAmount == "190.0000"
    assert result.totals.signedDelta == "20.0000"
    for kind, model in (("payouts", m.PayoutList), ("statements", m.StatementList),
                        ("transactions", m.TransactionList), ("components", m.ComponentList),
                        ("orders", m.OrderList)):
        assert model(meta=meta, **reader.listing(kind)).total == 1
    q.update(payout_id="TEST_PAY", statement_id="TEST_B0", transaction_id="TEST_TX0",
             order_id="TEST_ORDER", q="TEST_ORDER")
    for kind, model in (("payout", m.PayoutDetail), ("statement", m.StatementDetail),
                        ("transaction", m.TransactionDetail), ("order", m.OrderDetail)):
        model(meta=meta, **reader.detail(kind))
    assert m.HitList(meta=meta, **reader.lookup()).total == 1

    # A wider interval with an additional empty shop keeps one grouped query.
    from datetime import timedelta
    from unittest.mock import patch

    from fastapi import HTTPException

    wide = {**q, "start": q["start"] - timedelta(days=92), "lo": q["lo"] - timedelta(days=92)}
    stores = {**shops, 9223372036854775807: m.Shop(shopPk="9223372036854775807", label="TEST_empty")}
    aggregate = Reader(db_session, stores, wide, 1)
    with patch.object(aggregate, "rows", wraps=aggregate.rows) as execute:
        overview = aggregate.overview()
        assert execute.call_count == 1
    assert len(overview["days"]) == 93
    assert len(overview["byShop"]) == 2
    assert overview["totals"]["signedDelta"] == "20.0000"
    assert overview["totals"]["billedAmount"] == "300.0000"
    all_dates = Reader(db_session, shops, {
        "resource": "overview", "as_of": q["as_of"], "currency": "USD", "all_time": True,
    }, 1)
    history = all_dates.overview()
    assert history["totals"] == overview["totals"]
    assert len(history["days"]) == 2
    assert all_dates.metadata()[0]["bills"] == 2
    assert all_dates.listing("statements")["total"] == 2
    detail_params = {"as_of": q["as_of"], "resource": "payout", "payout_id": "TEST_PAY", "limit": 1}
    first = Reader(db_session, shops, detail_params, 1).detail("payout")
    assert first["total"] == 2
    assert first["item"]["billNet"] == "300.0000"
    more = {**detail_params, "cursor": first["nextCursor"]}
    last = Reader(db_session, shops, more, 1).detail("payout")
    assert last["nextCursor"] is None
    assert first["items"][0]["statementId"] != last["items"][0]["statementId"]
    assert last["item"] == first["item"]
    with pytest.raises(HTTPException) as stale:
        Reader(db_session, shops, more, 2)
    assert stale.value.status_code == 409


def test_finance_center_parent_scopes(db_session):
    from datetime import UTC, datetime

    from fastapi import HTTPException
    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.center import Reader
    from tts_erp_v2.api.v2.finance_models import Shop
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    stores = {shop: Shop(shopPk=str(shop), label="TEST_store")}
    now = datetime.now(UTC)
    for index, (payout_id, net) in enumerate(
        (("TEST_PAY_A", "100"), ("TEST_PAY_A", "200"), ("TEST_PAY_B", "300"))
    ):
        header = _statement_payload(f"TEST_SCOPE_B{index}", payment_id=payout_id)
        header.update(payment_status="PAID", settlement_amount=net)
        item = {
            "order_create_time": 1700000000 + index,
            "id": f"TEST_SCOPE_TX{index}",
            "type": "ORDER",
            "order_id": f"TEST_SCOPE_ORDER{index}",
            "settlement_amount": net,
            "fee_amount": f"-{index + 1}",
        }
        writer.statement(db_session, shop, header, [item], now)
    raw_ids = list(
        db_session.scalars(
            text(
                "SELECT raw_record_id FROM finance_next.settlement_statements "
                "WHERE shop_pk=:pk ORDER BY external_statement_id"
            ),
            {"pk": shop},
        )
    )
    for payout_id, amount, raw_id in zip(
        ("TEST_PAY_A", "TEST_PAY_B"), ("300", "300"), raw_ids[:2], strict=True
    ):
        money = {"value": amount, "currency": "USD"}
        writer.payout(
            db_session,
            shop,
            {
                "id": payout_id,
                "amount": money,
                "status": "PAID",
                "settlement_amount": money,
                "paid_time": 1700001100,
            },
            raw_id,
            now,
        )
    as_of = db_session.scalar(text("SELECT clock_timestamp()"))

    def listing(resource: str, **parent):
        return Reader(
            db_session,
            stores,
            {
                "resource": resource,
                "as_of": as_of,
                "currency": "USD",
                "all_time": True,
                **parent,
            },
            1,
        )

    payout = listing("statements", payout_id="TEST_PAY_A")
    assert payout.metadata()[0]["bills"] == 2
    assert payout.listing("statements")["total"] == 2
    assert listing("transactions", payout_id="TEST_PAY_A").listing("transactions")["total"] == 2
    assert listing("orders", payout_id="TEST_PAY_A").listing("orders")["total"] == 2
    components = listing("components", payout_id="TEST_PAY_A").listing("components")
    settlement = next(row for row in components["totals"] if row["code"] == "SETTLEMENT")
    assert settlement["paid"] == "300.0000"

    statement = listing("transactions", statement_id="TEST_SCOPE_B1")
    assert statement.metadata()[0]["bills"] == 1
    assert statement.listing("transactions")["total"] == 1
    assert listing("orders", statement_id="TEST_SCOPE_B1").listing("orders")["total"] == 1
    components = listing("components", statement_id="TEST_SCOPE_B1").listing("components")
    settlement = next(row for row in components["totals"] if row["code"] == "SETTLEMENT")
    assert settlement["paid"] == "200.0000"

    assert listing("statements", payout_id="TEST_PAY_A", status="PAID").listing(
        "statements"
    )["total"] == 2
    assert listing("statements", payout_id="TEST_PAY_A", status="PROCESSING").listing(
        "statements"
    )["total"] == 0
    assert listing(
        "transactions",
        payout_id="TEST_PAY_A",
        component_code="SETTLEMENT",
        nonzero=True,
    ).listing("transactions")["total"] == 2

    first = Reader(
        db_session,
        stores,
        {
            "resource": "statements",
            "as_of": as_of,
            "currency": "USD",
            "all_time": True,
            "payout_id": "TEST_PAY_A",
            "limit": 1,
        },
        1,
    )
    cursor = first.listing("statements")["nextCursor"]
    assert cursor
    paged = Reader(
        db_session,
        stores,
        {**first.q, "cursor": cursor},
        1,
    )
    assert paged.listing("statements")["total"] == 2
    with pytest.raises(HTTPException) as stale:
        Reader(
            db_session,
            stores,
            {**first.q, "payout_id": "TEST_PAY_B", "cursor": cursor},
            1,
        )
    assert stale.value.status_code == 409


def test_parallel_requires_transaction_list(monkeypatch):
    monkeypatch.setenv("TTS_ERP_FINANCE_PARALLEL", "1")
    pages = iter([{"code": 0, "data": {"statement_transactions": [{"id": "TEST_TX"}],
                                      "next_page_token": "more"}},
                  {"code": 0, "data": {}}])
    with pytest.raises(finance_job.UpstreamJobError, match="transaction list"):
        list(finance_job._walk_pages(
            lambda *a, **kw: next(pages),
            endpoint=finance_job.STATEMENT_TRANSACTIONS_TEMPLATE.format(statement_id="TEST_BILL"),
            base_body={}, items_key="statement_transactions",
        ))


def test_parallel_bad_recheck_does_not_block_next(db_session, monkeypatch):
    monkeypatch.setenv("TTS_ERP_FINANCE_PARALLEL", "1")
    shop = _make_account(db_session).id
    headers = [_statement_payload(f"TEST_SCAN_{i}") for i in range(2)]
    ids = [finance_job._save_statement_header(
        db_session, finance_job._parse_statement(h, None), h
    ) for h in headers]
    db_session.commit()
    pages = iter([{"code": 0, "data": {}}, {"code": 0, "data": {
        "statement_transactions": [_transaction_payload("TEST_SECOND")]
    }}])
    result = finance_job._apply_statements(
        db_session, proxy_call=lambda *a, **kw: next(pages), account_id=shop, page_size=100,
        statements=zip(headers, ids, strict=True), watermark_ms=None,
    )
    assert (result.rows_failed, result.rows_inserted) == (1, 1)


def test_next_profit_readers(db_session, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from tts_erp_v2.analytics.finance import source
    from tts_erp_v2.analytics.forecast_audit import receipt, settlement
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    monkeypatch.setattr(settlement, "FINANCE_NEXT_READ", True)
    monkeypatch.setattr(receipt, "FINANCE_NEXT_READ", True)
    shop = _make_account(db_session)
    order = _make_sales_order(db_session, shop, "TEST_READ_ORDER")
    header = {**_statement_payload("TEST_READ"), "currency": "VND", "payment_status": "PROCESSING"}
    row = {"id": "TEST_READ_TX", "type": "ORDER", "order_id": order.order_id,
           "settlement_amount": "100", "fee_amount": "-20", "currency": "VND"}
    now = datetime.now(UTC)
    query = text(f"SELECT id FROM {source._NEXT_TX} st WHERE order_pk=:pk")
    writer.statement(db_session, shop.id, header, [row], now)
    assert db_session.scalar(query, {"pk": order.id}) is None
    header["payment_status"] = "PAID"
    writer.statement(db_session, shop.id, header, [row], now)
    assert db_session.scalar(query, {"pk": order.id})
    cutoff = now + timedelta(days=1)
    assert not settlement.load_ledger(db_session, [order.id], now - timedelta(days=1))
    bill = settlement.load_ledger(db_session, [order.id], cutoff)[order.id]
    assert bill.paid and bill.net_vnd == 100
    assert db_session.execute(source.evidence(bill.transaction_pks)).one()[1] == order.id
    assert next(iter(receipt._payments(db_session, (order.id,), cutoff)))[2] == 100
    original = next(receipt._payments(db_session, (order.id,), cutoff))[1]
    charge = {**row, "id": "TEST_ADJUST", "settlement_amount": "-110"}
    writer.statement(db_session, shop.id, header, [row, charge], now)
    revised = settlement.load_ledger(db_session, [order.id], cutoff)[order.id]
    assert revised.net_vnd == -10
    monkeypatch.setattr(source, "FINANCE_NEXT_READ", True)
    assert source.added_charge(db_session, bill.transaction_pks, revised.transaction_pks)
    assert next(receipt._payments(db_session, (order.id,), cutoff))[1] == original

@pytest.mark.parametrize("promote", [False, True])
def test_finance_split_shipping_statements(db_session, promote):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.center import Reader
    from tts_erp_v2.api.v2.finance_models import Shop
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    stores = {shop: Shop(shopPk=str(shop), label="TEST_shop")}
    now = datetime.now(UTC)
    bill = _statement_payload("TEST_DETAIL")
    bill.update(
        revenue_amount="120", net_sales_amount="120", settlement_amount="100",
        adjustment_amount="0", fee_amount="-20", shipping_cost_amount="0",
        payment_status="PROCESSING" if promote else "PAID",
    )
    if not promote:
        bill["payment_id"] = "TEST_PAY"
    tx = {"id": "TEST_TX", "type": "ORDER", "order_id": "TEST_ORDER",
          "order_create_time": 1700000000, "settlement_amount": "100"}
    writer.statement(db_session, shop, bill, [tx], now - timedelta(minutes=1))
    raw_id = db_session.scalar(text(
        "SELECT raw_record_id FROM finance_next.settlement_statements WHERE shop_pk=:pk"
    ), {"pk": shop})
    money = {"value": "100", "currency": "USD"}
    writer.payout(db_session, shop, {"id": "TEST_PAY", "amount": money, "status": "PAID",
                  "settlement_amount": money, "paid_time": 1700001100}, raw_id, now)

    def reader(**params):
        return Reader(db_session, stores, {
            "resource": "overview", "currency": "USD", "all_time": True,
            "as_of": db_session.scalar(text("SELECT clock_timestamp()")), **params,
        }, 1)

    before = reader()
    split = dict(bill, id="TEST_SPLIT", payment_id="TEST_PAY", payment_status="PAID",
                 fee_amount="-15", shipping_cost_amount="-5")
    writer.statement(db_session, shop, split, [], now)
    assert before.listing("statements")["items"][0]["aliasId"] is None
    current = reader()
    assert current.metadata()[0]["bills"] == 1
    assert current.overview()["totals"]["billedAmount"] == "100.0000"
    assert reader(payout_id="TEST_PAY").detail("payout")["total"] == 1
    assert reader(payout_id="TEST_PAY").detail("payout")["item"]["check"] == "MATCH"
    assert current.listing("orders")["items"][0]["paidNet"] == "100.0000"
    for key in ("TEST_DETAIL", "TEST_SPLIT"):
        selected = reader(q=key, statement_id=key)
        assert selected.lookup()["total"] == 1
        for kind in ("statements", "payouts", "transactions"):
            assert selected.listing(kind)["total"] == 1
        detail = selected.detail("statement")
        assert detail["item"]["aliasId"] == "TEST_SPLIT"
        assert detail["item"]["statementId"] == "TEST_DETAIL"
        assert detail["total"] == 1
        assert detail["items"][0]["status"] == "PAID"

    if not promote:
        # Distinct bills are possible even with the same shipping signature.
        double = dict(money, value="200")
        writer.payout(db_session, shop, {"id": "TEST_PAY", "amount": double, "status": "PAID",
                      "settlement_amount": double, "paid_time": 1700001100}, raw_id, now)
        assert reader().listing("statements")["total"] == 2
        assert reader(payout_id="TEST_PAY").detail("payout")["item"]["check"] == "MATCH"
        return

    # A detail with the wrong transaction sum must not block the valid pair.
    writer.statement(db_session, shop, dict(bill, id="TEST_BAD"),
                     [dict(tx, id="TEST_BAD_TX", settlement_amount="90")], now - timedelta(minutes=1))
    assert reader().listing("statements")["total"] == 2
    # A different breakdown with the same date and net is not a format change.
    writer.statement(db_session, shop, dict(split, id="TEST_OTHER", fee_amount="-14", payment_id="TEST_OTHER_PAY"), [], now)
    assert reader().listing("statements")["total"] == 3
    # An unobserved payout is not evidence for a payment status promotion.
    writer.statement(db_session, shop, dict(split, id="TEST_UNKNOWN", payment_id="TEST_MISSING"), [], now)
    assert reader().listing("statements")["total"] == 4
    assert reader(statement_id="TEST_DETAIL").detail("statement")["item"]["status"] == "PAID"
    # A second upstream id for the same settlement is merged on write.
    writer.statement(db_session, shop, dict(split, id="TEST_AMBIGUOUS"), [], now)
    assert reader().listing("statements")["total"] == 4


@pytest.mark.parametrize("status", ["PAID", "PROCESSING"])
def test_finance_shipping_pair_without_reference(db_session, status):
    from datetime import UTC, datetime

    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.queries import Scope, query
    from tts_erp_v2.jobs.tiktok import finance_snapshots as writer

    shop = _make_account(db_session).id
    now = datetime.now(UTC)
    bill = dict(_statement_payload("TEST_ORIGINAL"), payment_status=status,
                revenue_amount="0", net_sales_amount="0", adjustment_amount="0",
                settlement_amount="-5", fee_amount="-5", shipping_cost_amount="0")
    tx = dict(_transaction_payload("TEST_TX"), settlement_amount="-5", type="ORDER")
    writer.statement(db_session, shop, bill, [tx], now)
    split = dict(bill, id="TEST_SHIPPING", fee_amount="0", shipping_cost_amount="-5")
    writer.statement(db_session, shop, split, [], now)
    scope = Scope((shop,), db_session.scalar(text("SELECT clock_timestamp()")))
    row = query(db_session, "statements", scope).one()
    assert row["external_statement_id"] == "TEST_ORIGINAL"
    assert row["alias_id"] == "TEST_SHIPPING"
    assert row["payment_status"] == status
    assert row["link_state"] == "NO_REFERENCE"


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


def test_finance_job_stores_reissued_statement_once(db_session, monkeypatch) -> None:
    """The job writes one statement (both schemas) for two upstream ids."""
    from sqlalchemy import text

    from tts_erp_v2.analytics.finance.queries import Scope, query

    monkeypatch.setenv("TTS_ERP_FINANCE_PARALLEL", "1")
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
    tx = {**_transaction_payload("TEST_TX_R1"), "settlement_amount": "100", "type": "ORDER"}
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
            {
                "code": 0,
                "data": {"statement_transactions": [tx], "next_page_token": ""},
            },
            {
                "code": 0,
                "data": {"statement_transactions": [tx], "next_page_token": ""},
            },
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
    assert len(_test_account_transactions(db_session, account)) == 1
    scope = Scope((account.id,), db_session.scalar(text("SELECT clock_timestamp()")))
    assert len(list(query(db_session, "statements", scope))) == 1
