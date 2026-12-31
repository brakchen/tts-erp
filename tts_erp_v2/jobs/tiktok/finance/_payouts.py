"""payouts 子作业：按 tiktok.finance.payouts 游标增量拉取并落库。"""


from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from tts_erp_v2.db.models import (
    SyncIssue,
)
from tts_erp_v2.sync_worker.job_runner import JobResult

from .. import finance_snapshots as snapshots
from ._constants import (
    JOB_NAME,
    PAYOUTS_ENDPOINT,
    PAYOUTS_JOB_NAME,
    ParseError,
    ProxyCall,
)
from ._fetch import _walk_window_pages
from ._parse import _parse_payout, _safe_int
from ._persist import _store_raw, _upsert_payout

# ─── Sub-job: payouts ──────────────────────────────────────────────


def _sync_payouts(
    session: Session,
    *,
    proxy_call: ProxyCall,
    account_id: int,
    scope: str,
    page_size: int,
) -> JobResult:
    """Pull payouts under cursor ``tiktok.finance.payouts``."""
    from tts_erp_v2.sync_worker import watermarks

    with session.begin():
        watermark_raw = watermarks.get_cursor(
            session, job_name=PAYOUTS_JOB_NAME, scope=scope
        )
        # The payouts sub-job always writes an epoch_ms int (see set_cursor
        # call below), but get_cursor's return type is int|str|None to
        # accommodate the logistics token-cursor. Narrow to int up-front.
        watermark_ms: int | None = (
            watermark_raw if isinstance(watermark_raw, int) else None
        )
        # /finance/202309/payments ignores update_time_ge and freezes its
        # next_page_token once a shop holds a full page of payments, so the
        # incremental window is cut on create_time — the filter it honours.
        base_body: dict[str, Any] = {"page_size": page_size}
        since_seconds = watermark_ms // 1000 if watermark_ms else None

    # Walk the payouts pages. Upstream failures propagate (no silent
    # swallow) so run_with_sync_job marks the tick 'failed' and the
    # watermark stays put.
    # Streamed: one page of payouts is alive at a time, never the whole set.
    raw_payouts = _walk_window_pages(
        proxy_call,
        endpoint=PAYOUTS_ENDPOINT,
        base_body=base_body,
        items_key="payments",
        time_key="create_time",
        since_seconds=since_seconds,
    )

    total = 0
    inserted = 0
    failed = 0
    max_cursor_ms: int | None = watermark_ms

    for raw_p in raw_payouts:
        observed = datetime.now(UTC)
        with session.begin():
            total += 1
            ext_payout_id = str(
                raw_p.get("payment_id") or raw_p.get("id") or "<unknown>"
            )
            try:
                p_fields = _parse_payout(raw_p)
            except ParseError as exc:
                failed += 1
                session.add(
                    SyncIssue(
                        job_name=JOB_NAME,
                        issue_type="PARSE_ERROR",
                        external_id=ext_payout_id,
                        details={"error": str(exc), "section": "payouts"},
                    )
                )
                continue

            raw_row = _store_raw(
                session,
                endpoint=PAYOUTS_ENDPOINT,
                external_id=p_fields["external_payout_id"],
                payload=raw_p,
            )
            _upsert_payout(
                session,
                account_id=account_id,
                fields=p_fields,
                raw_record_id=raw_row.id,
            )

            if not snapshots.capture(
                session, account_id, ext_payout_id, snapshots.payout, raw_p, raw_row.id, observed
            ):
                failed += 1
            inserted += 1
            # Live 202309 /payments payloads carry NO ``update_time`` (audit
            # 2026-09-06) → source_updated_at is always None and the watermark
            # never advanced, so every tick re-pulled ALL payments from epoch
            # (idempotent, but raw_records grew a duplicate per tick). Payments
            # are created once and never change after PAID, so the cursor is
            # ``create_time`` — the same field the fetch window cuts on. A
            # cursor taken from any other field would sit past create_time rows
            # that had not arrived yet and skip them for good.
            cursor_time = p_fields["source_created_at"]
            if cursor_time is not None:
                cursor_ms = _safe_int(cursor_time.timestamp() * 1000)
                if cursor_ms and (max_cursor_ms is None or cursor_ms > max_cursor_ms):
                    max_cursor_ms = cursor_ms

    with session.begin():
        if (
            not failed
            and max_cursor_ms is not None
            and (watermark_ms is None or max_cursor_ms > watermark_ms)
        ):
            watermarks.set_cursor(
                session,
                job_name=PAYOUTS_JOB_NAME,
                scope=scope,
                cursor_epoch_ms=max_cursor_ms,
            )

    return JobResult(
        rows_total=total,
        rows_inserted=inserted,
        rows_failed=failed,
        cursor=max_cursor_ms,
    )
