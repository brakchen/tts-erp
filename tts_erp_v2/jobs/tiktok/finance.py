"""tiktok.finance — payouts + statements (split, independent cursors).

Lane 2 refactor (2026-08-31). Two sub-jobs share one
``run(session, *, proxy_call, shop_id)`` entry point but own
independent watermarks:

1. **payouts**        → ``finance.payouts``                       cursor=``tiktok.finance.payouts``
2. **statements**     → ``finance.settlement_statements`` + transactions + components
                                                            cursor=``tiktok.finance.statements``

Why statements is no longer nested inside the payout loop
---------------------------------------------------------
Pre-refactor, the statements pull was driven by ``for payout in
raw_payouts: ... GET /finance/202309/statements?payment_id=PAYOUT_X``.
Two defects collided:

* The proxy_call adapter was dropping body keys for GETs (fixed by
  Lane 1), so ``payment_id`` never reached the query string and
  every call returned the full statements list.
* The outer ``for payout`` loop then upserted every returned statement
  under *that* payout's FK. With 24 payouts × 45 real statements the
  table grew to 1080 rows (24× replication). The transactions layer
  compounded this: 441 distinct transactions → 10 584 rows because
  every replicated statement pulled the same transaction set.

Post-refactor, statements is a top-level pull resolved by the upstream
``payment_id`` field on the statement payload. Each statement attaches
to exactly one payout; late statements whose owning payout no longer
updates still get picked up because the statements cursor advances
independently.

Failure semantics
-----------------
Upstream 5xx on the statements / transactions walks are no longer
swallowed (no ``except UpstreamJobError: raw_statements=[]``).
``run_with_sync_job`` will mark the run 'failed' and the watermark
stays put so the next tick re-fetches.

Statements without a payment ID retain their raw transactions. Since the
cursor tracks issuance, a bounded pass also checks previously unresolved
statements for later payment changes independently of new issuance.

Upstream pagination — why page_size defaults to 100
--------------------------------------------------
``GET /finance/202309/payments`` **freezes its cursor** for every
page_size below 100: the endpoint hands back the *same* 244-char
``next_page_token`` on every page, and page 2 repeats page 1's rows.
Measured live on 2026-11-10 (both shops, read-only):

* page_size=50 → page 1: 50 payments + token; page 2 (that token): the same
  50 payments + the *same* token ⇒ the walk can never advance. The
  repeated-token guard turns this into one failed tick with the watermark
  untouched — correct, but the finance job never completes.
* page_size=100 → all 76 payments in one page, no token ⇒ the walk ends.

The endpoint's own error message gives the legal range:
``$this>=1 && $this<=100`` (500 / 1000 are rejected). 100 is therefore both
the workaround and the maximum the endpoint accepts.
``GET /finance/202309/statements`` paginates normally at any page_size ≥ 1
(it does not share the payments defect).

The 53 ``_COMPONENT_COLUMNS`` source keys mirror the upstream 202309
``statement_transactions`` payload field names (same list as the archived
``migrate_finance.py``); each is expanded to a ``settlement_components`` row
with ``component_code`` = field name stripped of ``_amount`` and uppercased
(e.g. ``settlement_amount`` → ``SETTLEMENT``, ``gross_sales_amount`` →
``GROSS_SALES``) — the v3 convention ``db/models/finance.py`` documents.
Explicit zero amounts are stored too (2026-09-07, spu-roi-v7-refactor §3.5
拍板：数据完整优先，废弃 v3 的 17x-bloat 零跳过规则）——上游 53 个
``*_amount`` 字段全部显式传输（``"0"`` 字符串），显式 0 = 「该维度结算过
但金额为 0」（如全额退款单 ``settlement_amount="0"``），与字段缺失
（None，仍跳过）语义不同；「无 SETTLEMENT 行」从此唯一 = 未结算。

Audit 2026-09-06: the pre-audit allowlist used lowercase stems (``fee``,
``refund``, …) that never match upstream ``*_amount`` keys, so ONLY
``settlement_amount`` was ever written (and under the raw lowercase name,
not the documented uppercase code). The fee/gross/refund breakdown lived
only in raw payloads.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, load_only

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
from tts_erp_v2.sync_worker.job_runner import JobResult

from . import finance_snapshots as snapshots

# Umbrella job_name: kept ONLY as the sync_jobs.job_name (so operators
# see one row per tick in the UI) and as the SyncIssue.job_name (so
# /v2/admin/sync-issues?job_name=tiktok.finance still works). It is NOT
# used as a sync_cursors.job_name — that lives under PAYOUTS_JOB_NAME /
# STATEMENTS_JOB_NAME.
JOB_NAME = "tiktok.finance"
PAYOUTS_JOB_NAME = "tiktok.finance.payouts"
STATEMENTS_JOB_NAME = "tiktok.finance.statements"
_RECHECK_SCOPE = "tiktok.finance.statement_recheck"
_RECHECK_LIMIT = 3
_RECHECK_PADDING = 86400

# TikTok 202309 finance endpoints (verified live 2026-08-30):
#   GET /finance/202309/payments                     → data.payments
#   GET /finance/202309/statements                   → data.statements
#   GET /finance/202309/statements/{id}/statement_transactions
#                                                    → data.statement_transactions
# The old v2 paths (/payments/list, /settlements/search) 404.
PAYOUTS_ENDPOINT = "/finance/202309/payments"
STATEMENTS_ENDPOINT = "/finance/202309/statements"
STATEMENT_TRANSACTIONS_TEMPLATE = (
    "/finance/202309/statements/{statement_id}/statement_transactions"
)

#: sort_field per endpoint (required — TikTok returns 36009004 otherwise).
_SORT_FIELDS = {
    PAYOUTS_ENDPOINT: "create_time",
    STATEMENTS_ENDPOINT: "statement_time",
}
_TXN_SORT_FIELD = "order_create_time"  # only allowed value for txns
ProxyCall = Callable[..., dict]


# The 58 component columns observed in legacy public.statement_transactions
# (kept in sync with scripts/migrate_v1_to_v2/migrate_finance.py). New
# columns require updating both files.
_COMPONENT_COLUMNS: tuple[str, ...] = (
    # Upstream 202309 statement_transactions numeric fields, 1:1 with the
    # archived migrate_finance.py list. ``component_code`` is derived as
    # ``field.removesuffix("_amount").upper()`` (see _write_components).
    "actual_return_shipping_fee_amount",
    "actual_shipping_fee_amount",
    "adjustment_amount",
    "affiliate_ads_commission_amount",
    "affiliate_commission_amount",
    "affiliate_commission_before_pit",
    "affiliate_partner_commission_amount",
    "after_seller_discounts_subtotal_amount",
    "customer_order_refund_amount",
    "customer_paid_shipping_fee_amount",
    "customer_paid_shipping_fee_refund_amount",
    "customer_payment_amount",
    "customer_refund_amount",
    "customer_shipping_fee_amount",
    "customer_shipping_fee_offset_amount",
    "fbm_shipping_cost_amount",
    "fbt_fulfillment_fee_amount",
    "fbt_fulfillment_fee_reimbursement_amount",
    "fbt_shipping_cost_amount",
    "fee_amount",
    "gross_sales_amount",
    "gross_sales_refund_amount",
    "isr_income_tax_amount",
    "iva_vat_amount",
    "net_sales_amount",
    "pit_amount",
    "platform_commission_amount",
    "platform_discount_amount",
    "platform_discount_refund_amount",
    "platform_refund_subsidy_amount",
    "platform_shipping_fee_discount_amount",
    "promo_shipping_incentive_amount",
    "referral_fee_amount",
    "refund_administration_fee_amount",
    "refund_shipping_cost_discount_amount",
    "retail_delivery_fee_amount",
    "retail_delivery_fee_payment_amount",
    "retail_delivery_fee_refund_amount",
    "return_shipping_fee_amount",
    "revenue_amount",
    "sales_tax_amount",
    "sales_tax_payment_amount",
    "sales_tax_refund_amount",
    "seller_discount_amount",
    "seller_discount_refund_amount",
    "settlement_amount",
    "shipping_cost_amount",
    "shipping_cost_discount_amount",
    "shipping_fee_amount",
    "shipping_fee_subsidy_amount",
    "shipping_insurance_fee_amount",
    "signature_confirmation_fee_amount",
    "transaction_fee_amount",
)


class UpstreamJobError(RuntimeError):
    pass


class InvalidTransactionPage(UpstreamJobError):
    """A successful response lacks a usable detail list."""


class ParseError(ValueError):
    pass


def _epoch_seconds_to_utc(seconds: int | None):
    if seconds is None or seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(_safe_int(seconds), tz=UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def _to_decimal(v) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except Exception:  # noqa: BLE001
        return None


def _money_of(
    value, *, fallback_currency: str | None = None
) -> tuple[Decimal | None, str | None]:
    """Coerce a TikTok 202309 money field to ``(amount, currency)``.

    Live 202309 ``/payments`` payloads carry amounts as NESTED objects
    ``{"value": "3928553", "currency": "VND"}`` — reading them as flat
    scalars silently drops the field (audit 2026-09-05: every
    ``finance.payouts`` row had amount=NULL currency=NULL). Older / legacy
    shapes (statements payloads, test fixtures) are flat scalars with a
    sibling top-level ``currency``. Handles both.
    """
    if isinstance(value, dict):
        return _to_decimal(value.get("value")), value.get(
            "currency"
        ) or fallback_currency
    return _to_decimal(value), fallback_currency


def _safe_int(value: Any, default: int = 0) -> int:
    """Coerce to int without raising; ``None``/garbage → ``default``."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _walk_pages(
    proxy_call,
    *,
    endpoint: str,
    base_body: dict,
    items_key: str,
    method: str = "GET",
):
    """Walk every page of a finance endpoint, **yielding items page by page**.

    TikTok 202309 finance endpoints are GETs returning a top-level list
    under ``data.<items_key>`` plus ``data.next_page_token``. sort_field
    is required per endpoint (36009004 otherwise); we inject the default.

    This is a generator, not a list builder: the caller consumes one page
    at a time, so the walk's memory cost is one page instead of the whole
    result set. The previous ``collected.extend(...)`` kept every item of
    every page alive until the walk ended — on a runaway window that is
    what pushed the worker into the cgroup OOM killer (anon-rss ~1.9 GB
    against MemoryMax=2G).

    Raises :class:`UpstreamJobError` on any non-zero ``code`` — callers
    must NOT swallow this. Per the Lane 2 contract, a failed pull MUST
    propagate to ``run_with_sync_job`` so the tick is marked 'failed'
    and the watermark stays put.

    Raises :class:`UpstreamJobError` when the upstream keeps handing back
    a ``next_page_token`` we already walked: a pagination loop is an
    upstream defect, and it must fail loudly (one failed tick) instead of
    running forever.
    """
    from .pagination import Page, walk_pages

    body = dict(base_body)
    if "sort_field" not in body:
        if "statement_transactions" in endpoint:
            body["sort_field"] = _TXN_SORT_FIELD
        elif endpoint in _SORT_FIELDS:
            body["sort_field"] = _SORT_FIELDS[endpoint]

    def fetch(next_token: str | None) -> Page:
        page_body = dict(body)
        if next_token:
            page_body["page_token"] = next_token
        resp = proxy_call(method, endpoint, body=page_body)
        code = resp.get("code", -1)
        if code != 0:
            raise UpstreamJobError(
                f"{endpoint} non-zero code={code} message={resp.get('message')!r}"
            )
        data = resp.get("data") or {}
        if items_key == "statement_transactions" and os.getenv("TTS_ERP_FINANCE_PARALLEL") == "1":
            if not isinstance(data, dict) or not isinstance(data.get(items_key), list):
                raise InvalidTransactionPage("Missing or invalid finance transaction list")
            if any(not isinstance(item, dict) for item in data[items_key]):
                raise InvalidTransactionPage("Invalid finance transaction row")
        return Page(data.get(items_key) or [], data.get("next_page_token") or None)

    yield from walk_pages(fetch, UpstreamJobError, endpoint)


def _parse_payout(raw: dict) -> dict:
    pid = raw.get("payment_id") or raw.get("id")
    if not pid:
        raise ParseError("payment_id missing")
    # Live 202309 payments: ``amount`` == ``settlement_amount`` ==
    # ``payment_amount_before_exchange`` (exchange_rate="1" for VND
    # stores), all nested objects. Prefer the top-level ``amount`` and
    # fall back to ``settlement_amount`` for payloads that omit it.
    amount, currency = _money_of(
        raw.get("amount"), fallback_currency=raw.get("currency")
    )
    if amount is None:
        amount, currency = _money_of(
            raw.get("settlement_amount"), fallback_currency=raw.get("currency")
        )
    return {
        "external_payout_id": str(pid),
        "status": raw.get("payment_status") or raw.get("status"),
        "currency": currency,
        "amount": amount,
        "source_created_at": _epoch_seconds_to_utc(raw.get("create_time")),
        "source_updated_at": _epoch_seconds_to_utc(raw.get("update_time")),
    }


def _parse_statement(raw: dict, payout_id: int) -> dict:
    sid = raw.get("id") or raw.get("statement_id")
    if not sid:
        raise ParseError("statement_id missing")
    period = raw.get("period") or {}
    return {
        "payout_id": payout_id,
        "external_statement_id": str(sid),
        "statement_time": _epoch_seconds_to_utc(raw.get("statement_time")),
        "period_start": period.get("start_date"),
        "period_end": period.get("end_date"),
        "currency": raw.get("currency"),
    }


def _parse_transaction(raw: dict) -> dict:
    tid = raw.get("transaction_id") or raw.get("id")
    if not tid:
        raise ParseError("transaction_id missing")
    # 202309 transaction payloads carry NO ``transaction_time``; the
    # authoritative timestamp is ``order_create_time`` (also the endpoint's
    # required sort_field). The archived migration mapped it the same way;
    # pre-audit the column stayed NULL for every row.
    return {
        "external_transaction_id": str(tid),
        "transaction_time": _epoch_seconds_to_utc(
            raw.get("transaction_time") or raw.get("order_create_time")
        ),
    }


def _upsert_payout(
    session, *, account_id: int, fields: dict, raw_record_id: int
) -> int:
    insert_values = {
        "shop_pk": account_id,
        **fields,
        "raw_record_id": raw_record_id,
    }
    update_cols = {k: insert_values[k] for k in fields}
    update_cols["raw_record_id"] = raw_record_id
    # RETURNING replaces the read-back SELECT: this upsert always touches
    # exactly one row (INSERT or DO UPDATE, no WHERE clause), so the id
    # returned by the statement is the id the SELECT used to read back.
    stmt = (
        pg_insert(Payout)
        .values(**insert_values)
        .on_conflict_do_update(
            index_elements=["shop_pk", "external_payout_id"],
            set_=update_cols,
        )
        .returning(Payout.id)
    )
    return session.execute(stmt).scalar_one()


def _upsert_statement(session, *, fields: dict, raw_record_id: int) -> int:
    insert_values = {**fields, "raw_record_id": raw_record_id}
    update_cols = {k: insert_values[k] for k in fields if k != "payout_id"}
    # A processing statement can acquire its first payout after issuance.
    if fields.get("payout_id") is not None:
        update_cols["payout_id"] = func.coalesce(
            SettlementStatement.payout_id, fields["payout_id"]
        )
    update_cols["raw_record_id"] = raw_record_id
    # V3 §14.3：冲突键改 external_statement_id（上游全局唯一）。
    # 原 (payout_id, external_statement_id) 复合键在 payout_id=NULL
    # 的新分支上不匹配（NULL 集合 distinct），会报表层 `no unique or
    # exclusion constraint matching` 报错。
    stmt = (
        pg_insert(SettlementStatement)
        .values(**insert_values)
        .on_conflict_do_update(
            index_elements=["external_statement_id"],
            set_=update_cols,
        )
        .returning(SettlementStatement.id)
    )
    return session.execute(stmt).scalar_one()


def _upsert_transaction(
    session, *, stmt_id: int, fields: dict, raw_record_id: int
) -> int:
    insert_values = {
        "settlement_statement_id": stmt_id,
        **fields,
        "raw_record_id": raw_record_id,
    }
    update_cols = {k: insert_values[k] for k in fields}
    update_cols["raw_record_id"] = raw_record_id
    stmt = (
        pg_insert(SettlementTransaction)
        .values(**insert_values)
        .on_conflict_do_update(
            index_elements=["settlement_statement_id", "external_transaction_id"],
            set_=update_cols,
        )
        .returning(SettlementTransaction.id)
    )
    return session.execute(stmt).scalar_one()


def _store_raw(
    session: Session,
    *,
    endpoint: str,
    external_id: str | None,
    payload: dict,
) -> RawRecord:
    """Insert OR reuse the raw_records row for one fetched item.

    Dedup contract (audit 2026-09-06, ops pass): some finance sub-jobs
    re-fetch the same items on every tick - the payouts watermark never
    advanced (202309 payloads carry no ``update_time``) and the
    statements cursor re-fetches its boundary items (``statement_time_ge``
    is >=, so the newest day's statement + transactions repeat each tick)
    - so blindly appending a RawRecord per fetch grew the table without
    bound. For statements and their transactions, reuse only consecutive
    identical versions: PAID -> PROCESSING -> PAID needs a new capture
    timestamp for the second PAID. Payouts retain first-copy deduplication.

    Dedup is only ``(endpoint, external_id, payload_hash)``. The hash is
    sha256 of the canonical sorted-keys JSON — same convention as
    jobs/tiktok/orders.py::_store_raw and jobs/runner.py::record_raw_payload.
    Do not load or compare ``payload`` jsonb: after a later payload wipe,
    jsonb equality would miss the existing row. Pre-hash rows
    (``payload_hash`` NULL) are filled by
    ``scripts/oneoff_backfill_raw_payload_hashes.py``, not in this path.
    """
    payload_bytes = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode(
        "utf-8"
    )
    payload_hash = hashlib.sha256(payload_bytes).hexdigest()
    lookup = (
        select(RawRecord)
        .options(
            load_only(
                RawRecord.id,
                RawRecord.endpoint,
                RawRecord.external_id,
                RawRecord.payload_hash,
            )
        )
        .where(
            RawRecord.endpoint == endpoint,
            RawRecord.external_id == external_id,
        )
    )
    if endpoint.startswith(("finance_next/", STATEMENTS_ENDPOINT + "/")) or endpoint == STATEMENTS_ENDPOINT:
        lookup = lookup.order_by(RawRecord.captured_at.desc(), RawRecord.id.desc())
    else:
        lookup = lookup.where(RawRecord.payload_hash == payload_hash).order_by(
            RawRecord.id
        )
    existing = session.execute(lookup.limit(1)).scalar_one_or_none()
    if existing is not None and existing.payload_hash == payload_hash:
        return existing
    row = RawRecord(
        endpoint=endpoint,
        external_id=external_id,
        payload=payload,
        payload_hash=payload_hash,
    )
    session.add(row)
    session.flush()
    return row


def _write_components(
    session, *, transaction_id: int, raw: dict, default_currency: str | None = None
) -> tuple[int, int]:
    """Write all present settlement_components rows. Returns count written.

    Explicit zeros are stored (2026-09-07, spu-roi-v7-refactor §3.5); only
    absent / non-numeric fields are skipped.

    ``component_code`` = upstream field name stripped of the ``_amount``
    suffix and uppercased (``gross_sales_amount`` -> ``GROSS_SALES``), the
    convention shared with the archived migrate_finance.py and with
    ``db/models/finance.py``. ``source_order`` keeps the upstream field
    index for traceability.

    Perf: the present components are written with ONE multi-values INSERT
    instead of one statement per upstream column (54 columns -> 1 round
    trip per transaction).
    """
    failed = 0
    values: list[dict[str, Any]] = []
    for source_order, col in enumerate(_COMPONENT_COLUMNS):
        amount = _to_decimal(raw.get(col))
        # 2026-09-07（spu-roi-v7-refactor §3.5）：显式 0 落库，仅缺失跳过
        if amount is None:
            continue
        code = col.removesuffix("_amount").upper()
        currency = raw.get(f"{col}_currency") or raw.get("currency") or default_currency
        if not currency:
            failed += 1
            # Without a currency we can't write a valid component row
            # (NOT NULL constraint). Surface as a sync_issue rather than
            # crashing the page.
            session.add(
                SyncIssue(
                    job_name=JOB_NAME,
                    issue_type="MISSING_CURRENCY",
                    external_id=col,
                    details={"component": col, "transaction_id": transaction_id},
                )
            )
            continue
        values.append(
            {
                "transaction_id": transaction_id,
                "component_code": code,
                "amount": amount,
                "currency": currency,
                "source_order": source_order,
            }
        )
    if values:
        # One multi-values INSERT instead of one statement per upstream
        # column. The conflict key stays (transaction_id, component_code)
        # and every row of the batch carries a distinct component_code, so
        # two rows can never hit the same key (PostgreSQL would refuse
        # "ON CONFLICT DO UPDATE command cannot affect row a second
        # time"). The overwritten column set stays {amount, currency,
        # source_order}; the values now come from the batch's own EXCLUDED
        # row instead of the Python-side literal.
        insert_stmt = pg_insert(SettlementComponent).values(values)
        session.execute(
            insert_stmt.on_conflict_do_update(
                index_elements=["transaction_id", "component_code"],
                set_={
                    "amount": insert_stmt.excluded.amount,
                    "currency": insert_stmt.excluded.currency,
                    "source_order": insert_stmt.excluded.source_order,
                },
            )
        )
    return len(values), failed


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
        base_body: dict[str, Any] = {"page_size": page_size}
        if watermark_ms:
            base_body["update_time_ge"] = watermark_ms // 1000

    # Walk the payouts pages. Upstream failures propagate (no silent
    # swallow) so run_with_sync_job marks the tick 'failed' and the
    # watermark stays put.
    # Streamed: one page of payouts is alive at a time, never the whole set.
    raw_payouts = _walk_pages(
        proxy_call,
        endpoint=PAYOUTS_ENDPOINT,
        base_body=base_body,
        items_key="payments",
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

            if os.getenv("TTS_ERP_FINANCE_PARALLEL") == "1" and not snapshots.capture(
                session, account_id, ext_payout_id, snapshots.payout, raw_p, raw_row.id, observed
            ):
                failed += 1
            inserted += 1
            # Live 202309 /payments payloads carry NO ``update_time`` (audit
            # 2026-09-06) → source_updated_at is always None and the watermark
            # never advanced, so every tick re-pulled ALL payments from epoch
            # (idempotent, but raw_records grew a duplicate per tick). Payments
            # are created once and never change after PAID, so fall back to
            # ``create_time`` as the cursor source; once a cursor exists the
            # sub-job sends ``update_time_ge`` exactly as before.
            cursor_time = p_fields["source_updated_at"] or p_fields["source_created_at"]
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

    ``raw_txns`` is consumed lazily (the caller's page generator), so a
    statement with many transactions never has to fit in memory at once.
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


def _save_statement_header(session: Session, fields: dict, raw: dict) -> int:
    raw_row = _store_raw(
        session,
        endpoint=STATEMENTS_ENDPOINT,
        external_id=fields["external_statement_id"],
        payload=raw,
    )
    return _upsert_statement(session, fields=fields, raw_record_id=raw_row.id)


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
        parallel = os.getenv("TTS_ERP_FINANCE_PARALLEL") == "1"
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
                    if not parallel:
                        continue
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
            if not unmatched:
                # One settlement can arrive under a second upstream id; every
                # write stays on the statement stored under the id seen first.
                fields["external_statement_id"] = snapshots.canonical_statement_id(
                    session, account_id, raw_s
                )
            if prior_id is not None and fields["external_statement_id"] != upstream_id:
                # A recheck target under another id cannot reuse that row.
                prior_id = None
            stmt_id = None if unmatched else prior_id or _save_statement_header(session, fields, raw_s)
        # Statement headers and each transaction (raw + components) are atomic
        # source facts. No business row lock is held across child pagination.
        raw_txns = _walk_pages(
            proxy_call,
            endpoint=STATEMENT_TRANSACTIONS_TEMPLATE.format(statement_id=upstream_id),
            base_body={"page_size": page_size},
            items_key="statement_transactions",
        )
        if prior_id is not None:
            # Do not publish PAID from an empty or incomplete detail refresh.
            with session.begin():
                expected_ids = set(session.scalars(
                    select(SettlementTransaction.external_transaction_id).where(
                        SettlementTransaction.settlement_statement_id == prior_id
                    )
                ))
            try:
                raw_txns = list(raw_txns)
            except InvalidTransactionPage:
                # Leave this header open but let the recheck feed checkpoint.
                failed += 1
                with session.begin():
                    session.add(SyncIssue(
                        job_name=JOB_NAME,
                        issue_type="INVALID_TRANSACTION_PAGE",
                        external_id=external_id,
                        details={"shop_pk": account_id},
                    ))
                continue
            seen_ids = {str(t.get("transaction_id") or t.get("id") or "") for t in raw_txns}
            if not raw_txns or not expected_ids.issubset(seen_ids):
                failed += 1
                continue
        if parallel:
            raw_txns = list(raw_txns)
            with session.begin():
                if not snapshots.capture(
                    session, account_id, external_id, snapshots.statement, raw_s, raw_txns, observed
                ):
                    failed += 1
        if stmt_id is None:
            continue
        child_failures = _persist_statement_transactions(
            session,
            raw_txns=raw_txns,
            account_id=account_id,
            stmt_id=stmt_id,
            external_statement_id=upstream_id,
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


__all__ = [
    "JOB_NAME",
    "PAYOUTS_ENDPOINT",
    "PAYOUTS_JOB_NAME",
    "STATEMENTS_ENDPOINT",
    "STATEMENTS_JOB_NAME",
    "STATEMENT_TRANSACTIONS_TEMPLATE",
    "_COMPONENT_COLUMNS",
    "ParseError",
    "ProxyCall",
    "UpstreamJobError",
    "run",
]
