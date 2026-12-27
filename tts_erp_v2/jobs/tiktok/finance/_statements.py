"""statements 子作业：发行游标拉取、历史表头复查与逐笔交易／组件落库。"""


from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import (
    Payout,
    RawRecord,
    SalesOrder,
    SettlementStatement,
    SettlementTransaction,
    SyncIssue,
)
from tts_erp_v2.sync_worker.job_runner import JobResult

from .. import finance_snapshots as snapshots
from ._constants import (
    _RECHECK_LIMIT,
    _RECHECK_PADDING,
    _RECHECK_SCOPE,
    JOB_NAME,
    STATEMENT_TRANSACTIONS_TEMPLATE,
    STATEMENTS_ENDPOINT,
    STATEMENTS_JOB_NAME,
    InvalidTransactionPage,
    ParseError,
    ProxyCall,
)
from ._fetch import _walk_pages
from ._paid_alias import MISSING_IDS, reconcile, verified_aliases
from ._parse import _parse_statement, _parse_transaction, _safe_int
from ._persist import (
    _save_statement_header,
    _store_raw,
    _upsert_transaction,
    _write_components,
)
from ._v202501 import fetch_transactions

# ─── Sub-job: statements (top-level, not nested in payouts loop) ───


def _persist_statement_transactions(
    session: Session,
    *,
    raw_txns: Iterable[dict],
    account_id: int,
    stmt_id: int,
    external_statement_id: str,
    currency: str | None,
    include_components: bool,
) -> int:
    """Persist one statement's transactions.

    All pages have already been checked against the statement total.
    """
    failed = 0
    for raw_t in raw_txns:
        with session.begin():
            ext_txn_id = str(
                raw_t.get("transaction_id") or raw_t.get("id") or "<unknown>"
            )
            try:
                t_fields = _parse_transaction(raw_t)
            except ParseError as exc:
                failed += 1
                session.add(
                    SyncIssue(
                        job_name=JOB_NAME,
                        issue_type="PARSE_ERROR",
                        external_id=ext_txn_id,
                        details={"error": str(exc), "section": "transactions"},
                    )
                )
                continue

            # Link the transaction to its sales order when the upstream
            # payload carries ``order_id`` (real 202309 transactions do).
            # Pre-fix this was never resolved → the whole
            # ``settlement_transactions`` table sat with order_pk NULL and
            # 订单×结算 couldn't be reconciled (audit 2026-09-05). Orders
            # that haven't synced yet (or that we never store) are left
            # NULL and surfaced as a SyncIssue so the gap stays visible.
            order_id_ext = raw_t.get("order_id")
            if order_id_ext:
                order_pk = session.execute(
                    select(SalesOrder.id).where(
                        SalesOrder.shop_pk == account_id,
                        SalesOrder.order_id == str(order_id_ext),
                    )
                ).scalar_one_or_none()
                t_fields["order_pk"] = order_pk
                if order_pk is None:
                    failed += 1
                    session.add(
                        SyncIssue(
                            job_name=JOB_NAME,
                            issue_type="TXN_ORDER_NOT_FOUND",
                            external_id=ext_txn_id,
                            details={
                                "section": "transactions",
                                "order_id": str(order_id_ext),
                            },
                        )
                    )

            raw_t_row = _store_raw(
                session,
                endpoint=STATEMENT_TRANSACTIONS_TEMPLATE.format(
                    statement_id=external_statement_id
                ),
                external_id=t_fields["external_transaction_id"],
                payload=raw_t,
            )
            txn_id = _upsert_transaction(
                session,
                stmt_id=stmt_id,
                fields=t_fields,
                raw_record_id=raw_t_row.id,
            )
            if include_components:
                _, component_failures = _write_components(
                    session,
                    transaction_id=txn_id,
                    raw=raw_t,
                    default_currency=currency,
                )
                failed += component_failures

    return failed


def _recheck_feed(
    session: Session,
    *,
    proxy_call: ProxyCall,
    account_id: int,
    scope: str,
    watermark_ms: int,
    page_size: int,
) -> Iterable[tuple[dict, int | None]]:
    """Stream changed headers from before the original issuance cursor.

    Statement time does not change when a payment finishes. Rotate through
    known open headers using a separate position, never rewinding the issuance
    cursor. An absent or unchanged response needs no transaction walk.
    """
    from tts_erp_v2.sync_worker import watermarks

    # A statement issued without a payment ID can still be attributed through
    # its transactions. An existing payout always takes precedence.
    st = SettlementStatement
    txn = SettlementTransaction
    owned_transaction = (
        select(txn.id)
        .join(SalesOrder, SalesOrder.id == txn.order_pk)
        .where(txn.settlement_statement_id == st.id, SalesOrder.shop_pk == account_id)
        .exists()
    )
    status = RawRecord.payload["payment_status"].astext
    with session.begin():
        position = _safe_int(
            watermarks.get_cursor(session, job_name=_RECHECK_SCOPE, scope=scope)
        )
        targets = session.execute(
            select(st.id, st.external_statement_id, st.statement_time, status)
            .select_from(st)
            .join(RawRecord, RawRecord.id == st.raw_record_id)
            .outerjoin(Payout, Payout.id == st.payout_id)
            .where(
                st.statement_time < datetime.fromtimestamp(watermark_ms // 1000, UTC),
                RawRecord.endpoint == STATEMENTS_ENDPOINT,
                RawRecord.external_id == st.external_statement_id,
                status.in_(("PROCESSING", "FAILED")),
                st.id.not_in(verified_aliases(account_id)),
                or_(
                    Payout.shop_pk == account_id,
                    st.payout_id.is_(None) & owned_transaction,
                ),
            )
            .order_by(case((st.id > position, 0), else_=1), st.id)
            .limit(_RECHECK_LIMIT)
        ).all()
    windows = {}
    for pk, external_id, timestamp, previous in targets:
        windows.setdefault(int(timestamp.timestamp()), {})[external_id] = (pk, previous)
    for second, wanted in windows.items():
        # A one-second query can return an empty page even for a known ID.
        # Pad both boundaries but retain exact ID and timestamp matching below.
        for raw in _walk_pages(
            proxy_call,
            endpoint=STATEMENTS_ENDPOINT,
            base_body={
                "page_size": page_size,
                "statement_time_ge": max(0, second - _RECHECK_PADDING),
                "statement_time_lt": second + _RECHECK_PADDING,
            },
            items_key="statements",
        ):
            key = str(raw.get("id") or raw.get("statement_id") or "")
            if key not in wanted or _safe_int(raw.get("statement_time")) != second:
                continue
            payment = raw.get("payment_status")
            if payment not in ("PAID", "FAILED", "PROCESSING"):
                continue
            pk, previous = wanted.pop(key)
            if payment != previous:
                yield raw, pk
            if not wanted:
                break
        if wanted:
            with session.begin():
                for missing_id in wanted:
                    session.add(
                        SyncIssue(
                            job_name=JOB_NAME,
                            issue_type="STATEMENT_RECHECK_MISSING",
                            external_id=missing_id,
                            details={"section": "statement_recheck", "statement_time": second},
                        )
                    )
    if targets:
        # A scan position, not a completion watermark: unresolved IDs remain
        # eligible after wraparound, even when the upstream omits one of them.
        with session.begin():
            watermarks.set_cursor(
                session,
                job_name=_RECHECK_SCOPE,
                scope=scope,
                cursor_value=str(targets[-1][0]),
            )


def _sync_statements(
    session: Session,
    *,
    proxy_call: ProxyCall,
    account_id: int,
    scope: str,
    page_size: int,
) -> JobResult:
    from tts_erp_v2.sync_worker import watermarks

    with session.begin():
        watermark_raw = watermarks.get_cursor(
            session, job_name=STATEMENTS_JOB_NAME, scope=scope
        )
    watermark_ms = watermark_raw if isinstance(watermark_raw, int) else None
    body = {"page_size": page_size}
    if watermark_ms:
        body["statement_time_ge"] = watermark_ms // 1000
    issued = _walk_pages(
        proxy_call, endpoint=STATEMENTS_ENDPOINT, base_body=body, items_key="statements"
    )
    result = _apply_statements(
        session,
        proxy_call=proxy_call,
        account_id=account_id,
        page_size=page_size,
        statements=((raw, None) for raw in issued),
        watermark_ms=watermark_ms,
    )
    # Commit the issuance cursor before any historical HTTP calls. Older
    # statements keep their own scan position and remain open on failure.
    if (
        not result.rows_failed
        and isinstance(result.cursor, int)
        and (watermark_ms is None or result.cursor > watermark_ms)
    ):
        with session.begin():
            watermarks.set_cursor(
                session,
                job_name=STATEMENTS_JOB_NAME,
                scope=scope,
                cursor_epoch_ms=result.cursor,
            )
    if not watermark_ms:
        return result
    rechecks = _recheck_feed(
        session,
        proxy_call=proxy_call,
        account_id=account_id,
        scope=scope,
        watermark_ms=watermark_ms,
        page_size=page_size,
    )
    refreshed = _apply_statements(
        session,
        proxy_call=proxy_call,
        account_id=account_id,
        page_size=page_size,
        statements=rechecks,
        watermark_ms=None,
    )
    # The issuance watermark is durable, but the forecast must still see
    # incomplete payment evidence while the old header remains open.
    if refreshed.rows_failed:
        with session.begin():
            session.add(
                SyncIssue(
                    job_name=JOB_NAME,
                    issue_type="STATEMENT_RECHECK_DEFERRED",
                    external_id=scope,
                    details={
                        "section": "statement_recheck",
                        "failed_rows": refreshed.rows_failed,
                        "statements": refreshed.rows_total,
                        "refreshed": refreshed.rows_inserted,
                    },
                )
            )
    return JobResult(
        rows_total=result.rows_total + refreshed.rows_total,
        rows_inserted=result.rows_inserted + refreshed.rows_inserted,
        rows_failed=result.rows_failed + refreshed.rows_failed,
        cursor=result.cursor,
    )


def _apply_statements(
    session: Session,
    *,
    proxy_call: ProxyCall,
    account_id: int,
    page_size: int,
    statements: Iterable[tuple[dict, int | None]],
    watermark_ms: int | None,
) -> JobResult:
    inserted = failed = 0
    statements_total = 0
    max_statement_ms = watermark_ms
    for raw_s, prior_id in statements:
        statements_total += 1
        external_id = str(raw_s.get("id") or raw_s.get("statement_id") or "<unknown>")
        observed = datetime.now(UTC)
        payment_id = raw_s.get("payment_id")
        with session.begin():
            payout_id = None
            if payment_id:
                payout_id = session.scalar(
                    select(Payout.id).where(
                        Payout.shop_pk == account_id,
                        Payout.external_payout_id == str(payment_id),
                    )
                )
                if payout_id is None:
                    failed += 1
                    session.add(
                        SyncIssue(
                            job_name=JOB_NAME,
                            issue_type="STATEMENT_PAYOUT_UNRESOLVED",
                            external_id=external_id,
                            details={
                                "section": "statements",
                                "reason": "no payouts row for payment_id",
                                "payment_id": str(payment_id),
                            },
                        )
                    )
            else:
                session.add(
                    SyncIssue(
                        job_name=JOB_NAME,
                        issue_type="STATEMENT_PAYMENT_ID_MISSING",
                        external_id=external_id,
                        details={
                            "section": "statements",
                            "reason": "payment_id missing in payload",
                        },
                    )
                )
            try:
                fields = _parse_statement(raw_s, payout_id=payout_id)
            except ParseError as exc:
                failed += 1
                session.add(
                    SyncIssue(
                        job_name=JOB_NAME,
                        issue_type="PARSE_ERROR",
                        external_id=external_id,
                        details={"error": str(exc), "section": "statements"},
                    )
                )
                continue
            unmatched = bool(payment_id and payout_id is None)
            upstream_id = fields["external_statement_id"]
        # Fetch all pages outside any transaction. Even a new PAID header must
        # not become visible if its detail is missing or its total is wrong.
        try:
            raw_txns = fetch_transactions(
                proxy_call, statement=raw_s, page_size=page_size
            )
        except InvalidTransactionPage as exc:
            with session.begin():
                session.add(SyncIssue(
                    job_name=JOB_NAME,
                    issue_type="INVALID_TRANSACTION_PAGE",
                    external_id=external_id,
                    details={"shop_pk": account_id, "reason": str(exc)[:240]},
                ))
            if prior_id is None:
                raise
            # A bad historical recheck must not block the next open statement.
            failed += 1
            continue

        seen_ids = {_parse_transaction(t)["external_transaction_id"] for t in raw_txns}
        with session.begin():
            if not unmatched:
                fields["external_statement_id"] = snapshots.canonical_statement_id(
                    session, account_id, raw_s, seen_ids
                )
            if prior_id is not None and fields["external_statement_id"] != upstream_id:
                prior_id = None
            # A replay at the issuance boundary has no prior_id. The legacy
            # writer upserts by transaction ID and never deletes old rows, so
            # a balanced replacement with different IDs would double count.
            if not unmatched:
                expected_ids = set(session.scalars(
                    select(SettlementTransaction.external_transaction_id)
                    .join(
                        SettlementStatement,
                        SettlementTransaction.settlement_statement_id == SettlementStatement.id,
                    )
                    .where(
                        SettlementStatement.external_statement_id == fields["external_statement_id"]
                    )
                ))
                if not expected_ids.issubset(seen_ids):
                    if prior_id is not None and reconcile(
                        session, account_id, prior_id, payout_id, raw_s, raw_txns, expected_ids
                    ):
                        continue
                    session.add(SyncIssue(
                        job_name=JOB_NAME,
                        issue_type="INVALID_TRANSACTION_PAGE",
                        external_id=external_id,
                        details={
                            "shop_pk": account_id,
                            "reason": MISSING_IDS,
                            "missing_count": len(expected_ids - seen_ids),
                        },
                    ))
                    failed += 1
                    continue
            if not snapshots.capture(
                session, account_id, external_id, snapshots.statement, raw_s, raw_txns, observed
            ):
                failed += 1
                continue
            stmt_id = None if unmatched else prior_id or _save_statement_header(session, fields, raw_s)
        if stmt_id is None:
            continue
        child_failures = _persist_statement_transactions(
            session,
            raw_txns=raw_txns,
            account_id=account_id,
            stmt_id=stmt_id,
            # Legacy evidence is resolved by canonical statement ID. The
            # shop-scoped snapshot retains the upstream ID for traceability.
            external_statement_id=fields["external_statement_id"],
            currency=fields.get("currency"),
            include_components=bool(payment_id),
        )
        failed += child_failures
        if prior_id is not None:
            # Keep the old header eligible on failed child refresh. Publishing
            # PAID first would permanently hide it from future rechecks.
            if child_failures:
                continue
            with session.begin():
                _save_statement_header(session, fields, raw_s)
        inserted += 1
        if fields["statement_time"] is not None:
            value = _safe_int(fields["statement_time"].timestamp() * 1000)
            if value and (max_statement_ms is None or value > max_statement_ms):
                max_statement_ms = value
    return JobResult(
        rows_total=statements_total,
        rows_inserted=inserted,
        rows_failed=failed,
        cursor=max_statement_ms,
    )
