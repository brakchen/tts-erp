"""原始记录去重与 payout／statement／transaction／component 的幂等落库，以及结算表头写入。"""


from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, load_only

from tts_erp_v2.db.models import (
    Payout,
    RawRecord,
    SettlementComponent,
    SettlementStatement,
    SettlementTransaction,
    SyncIssue,
)

from ._constants import _COMPONENT_COLUMNS, JOB_NAME, STATEMENTS_ENDPOINT
from ._parse import _to_decimal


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
    if endpoint.startswith(("finance_next/", STATEMENTS_ENDPOINT + "/", "/finance/202501/statements/")) or endpoint == STATEMENTS_ENDPOINT:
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


def _save_statement_header(session: Session, fields: dict, raw: dict) -> int:
    raw_row = _store_raw(
        session,
        endpoint=STATEMENTS_ENDPOINT,
        external_id=fields["external_statement_id"],
        payload=raw,
    )
    return _upsert_statement(session, fields=fields, raw_record_id=raw_row.id)
