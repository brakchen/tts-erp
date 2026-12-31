"""finance job 主流程：payouts / statements / transactions 摄取、独立游标与上游失败回归（由 test_finance_job.py 无损拆分而来）。"""


from __future__ import annotations

import pytest
from sqlalchemy import select

from tests._job_invocation import invoke_seeded_job
from tests.jobs_tiktok._finance_fixtures import (
    FakeProxy,
    _cursor_value,
    _make_account,
    _payout_payload,
    _payout_payload_202309,
    _statement_payload,
    _test_account_statements,
    _test_account_transactions,
    _transaction_202501,
    _transaction_page,
)
from tts_erp_v2.db.models import (
    Payout,
    SettlementComponent,
    SettlementStatement,
    SettlementTransaction,
    SyncCursor,
    SyncIssue,
    SyncJob,
)
from tts_erp_v2.jobs.tiktok import finance as finance_job
from tts_erp_v2.sync_worker.job_runner import run_with_sync_job

# ─── Existing happy-path coverage (updated to new endpoints) ───────


def test_finance_payouts_statements_transactions_components(db_session) -> None:
    from scripts.oneoff_seed_finance_next import seed
    from tts_erp_v2.analytics.finance.acceptance import audit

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
            _transaction_page("STM1", _transaction_202501("TX1", fee_amount="2.50"))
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
    assert {c.component_code: c.amount for c in components} == {
        "FEE": pytest.approx(2.50),
        "SETTLEMENT": 100,
    }
    assert audit(db_session, (account.id,))["counts"] == {
        "payouts": 1, "statements": 1, "transactions": 1, "components": 2
    }
    assert seed(db_session, apply=True)["candidate_statements"] == 0


def test_finance_zero_amount_component_written(db_session) -> None:
    """2026-09-07（D2 拍板，spu-roi-v7-refactor §3.5）：显式零值落库。

    上游 53 个 *_amount 字段全部显式传输（0 = "0" 字符串）：显式零 =
    「该维度结算过但金额为 0」（如全额退款单 settlement_amount="0"），
    与字段缺失（None，仍跳过）语义不同。废弃 v3 的 17x-bloat 零跳过规则。
    本例显式提供 fee_tax_amount="0" 和结算金额，缺失字段不得造行。"""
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
            _transaction_page("STM2", _transaction_202501("TX2", fee_amount="0"))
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
    assert {c.component_code: c.amount for c in components} == {"FEE": 0, "SETTLEMENT": 100}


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
            _transaction_page("STM3", _transaction_202501("TX3", fee_amount="1.00"))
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
    # payouts advances on ``create_time`` (the window it walks); statements
    # advances on ``statement_time``. The fixture payout carries
    # update_time=1_700_001_000, create_time=1_700_000_000.
    assert payouts_cursor == 1_700_000_000_000
    assert stmts_cursor == 1_700_001_000_000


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
            _transaction_page("STM_A", _transaction_202501("TX_A", fee_amount="1.00"))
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
                    "statements": [_statement_payload("STM_X", payment_id=None, amount="0")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[_transaction_page("STM_X", amount="0")],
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
    # The failed fetch must not publish the header or advance the cursor.
    assert _cursor_value(db_session, job_name="tiktok.finance.statements", scope=account.shop_id) is None
    assert _test_account_statements(db_session, account) == []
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
            _transaction_page("STM_L", _transaction_202501("TX_L", fee_amount="1.00"))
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
    # payouts cuts on the payload create_time (update_time - 1000 in the
    # fixture); statements cuts on statement_time.
    assert payouts_cursor_after_tick1 == 1_700_000_000_000
    assert stmts_cursor_after_tick1 == 1_700_001_000_000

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
            _transaction_page("STM_L_LATE", _transaction_202501("TX_L_LATE", fee_amount="0.50"))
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
                    "statements": [_statement_payload("STM_G", payment_id="PAY_GHOST", amount="0")],
                    "next_page_token": "",
                },
            }
        ],
        transactions_pages=[_transaction_page("STM_G", amount="0")],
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
            _transaction_page("STM_N", _transaction_202501("TX_N", fee_amount="1.00"))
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


def test_finance_payouts_walk_create_time_windows_past_frozen_token(db_session) -> None:
    """A frozen ``next_page_token`` on /payments must not sink the tick.

    Live 2026-12-31: a shop holding a full page of payments (100) got the
    same page back with the same next_page_token on every request, so the
    token walk raised ``next_page_token repeated (upstream loop)`` and that
    shop stopped syncing finance entirely (which in turn froze the intraday
    forecast batches). The walk now steps a ``create_time`` window backwards
    instead of following the token: page 2 is requested with
    ``create_time_lt`` and every row lands once.
    """
    account = _make_account(db_session)
    proxy = FakeProxy(
        payouts_pages=[
            {
                "code": 0,
                "data": {
                    "payments": [
                        {**_payout_payload_202309("PAY_W1"), "create_time": 1_700_002_000},
                        {**_payout_payload_202309("PAY_W2"), "create_time": 1_700_001_000},
                    ],
                    "next_page_token": "frozen",
                },
            },
            {"code": 0, "data": {"payments": []}},
        ],
        statements_pages=[],  # no statements — isolate the payouts walk
        transactions_pages=[],
    )
    invoke_seeded_job(
        run_with_sync_job,
        db_session,
        job_name="tiktok.finance",
        credential_id=account.credential_id,
        inner=finance_job.run,
        inner_kwargs={"proxy_call": proxy, "shop_id": account.shop_id},
    )
    payouts_seen = {
        row.external_payout_id
        for row in db_session.execute(
            select(Payout).where(Payout.shop_pk == account.id)
        ).scalars()
    }
    assert payouts_seen == {"PAY_W1", "PAY_W2"}
    assert (
        _cursor_value(
            db_session, job_name="tiktok.finance.payouts", scope=account.shop_id
        )
        == 1_700_002_000_000
    )
    payout_calls = [
        body or {}
        for _, path, body in proxy.calls
        if path == finance_job.PAYOUTS_ENDPOINT
    ]
    assert len(payout_calls) == 2
    assert payout_calls[0].get("create_time_ge") is None
    assert payout_calls[1].get("create_time_lt") == 1_700_001_001
    assert all("update_time_ge" not in body for body in payout_calls)
