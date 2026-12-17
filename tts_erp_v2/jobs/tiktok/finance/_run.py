"""作业入口 run：解析店铺后依次运行 payouts 与 statements 子作业。"""


from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import (
    ChannelAccount,
)
from tts_erp_v2.sync_worker.job_runner import JobResult

from ._constants import ProxyCall, UpstreamJobError
from ._payouts import _sync_payouts
from ._statements import _sync_statements

# ─── Orchestrator ──────────────────────────────────────────────────


def run(
    session: Session,
    *,
    proxy_call: ProxyCall,
    shop_id: str,
    page_size: int = 100,
    scope: str | None = None,
) -> JobResult:
    """Top-level entry. Runs both sub-jobs on a single open session.

    Order matters: payouts first, so statements can resolve their
    ``payout_id`` via ``payment_id`` in the same tick (otherwise we'd
    log ``STATEMENT_PAYOUT_UNRESOLVED`` for every statement on the
    first run after a fresh credentials row appears).

    Payouts and statements use complete source-fact transactions. Each
    transaction's components are atomic; no write unit includes HTTP calls.
    A sub-job advances its watermark only after all required facts complete.

    ``page_size`` defaults to **100**: it is the upstream maximum for the
    finance endpoints, and the only value for which
    ``/finance/202309/payments`` paginates at all — below 100 the endpoint
    hands back a frozen ``next_page_token`` (see the module docstring for
    the measured numbers).
    """
    cursor_scope = scope or shop_id
    with session.begin():
        account = session.execute(
            select(ChannelAccount).where(
                ChannelAccount.platform == "tiktok",
                ChannelAccount.shop_id == shop_id,
            )
        ).scalar_one_or_none()
        if account is None:
            raise UpstreamJobError(f"shops row missing for tiktok shop_id={shop_id!r}")

        account_id = account.id

    payouts_result = _sync_payouts(
        session,
        proxy_call=proxy_call,
        account_id=account_id,
        scope=cursor_scope,
        page_size=page_size,
    )
    statements_result = _sync_statements(
        session,
        proxy_call=proxy_call,
        account_id=account_id,
        scope=cursor_scope,
        page_size=page_size,
    )

    return JobResult(
        rows_total=payouts_result.rows_total + statements_result.rows_total,
        rows_inserted=payouts_result.rows_inserted + statements_result.rows_inserted,
        rows_failed=payouts_result.rows_failed + statements_result.rows_failed,
        # Top-level cursor is None — each sub-job owns its own row in
        # integration.sync_cursors under PAYOUTS_JOB_NAME / STATEMENTS_JOB_NAME.
        cursor=None,
    )
