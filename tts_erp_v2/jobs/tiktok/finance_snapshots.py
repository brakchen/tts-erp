"""Append complete, shop-scoped snapshots independently of legacy KPI eligibility."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text

from tts_erp_v2.db.models import SyncIssue


def _amount(value):
    if value is None or value == "":
        return None
    n = Decimal(str(value))
    if not n.is_finite() or abs(n) >= 10**16 or n.quantize(Decimal("0.0001")) != n:
        raise ValueError("invalid finance amount")
    return n


def _time(value):
    return datetime.fromtimestamp(int(value), UTC) if value and int(value) > 0 else None


def _insert(session, table, data):
    names = ",".join(data)
    values = ",".join(":" + k for k in data)
    return session.scalar(
        text(
            f"INSERT INTO finance_next.{table} ({names}) VALUES ({values}) RETURNING id"
        ),
        data,
    )


def _revision(session, table, key, shop, external, payload, observed, *, seed=False):
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:scope,0))"),
        {"scope": f"finance_next:{table}:{shop}:{external}"},
    )
    last = session.execute(
        text(f"""SELECT id,revision,source_digest,observed_at FROM finance_next.{table}
        WHERE shop_pk=:shop AND {key}=:ext ORDER BY revision DESC LIMIT 1"""),
        {"shop": shop, "ext": external},
    ).first()
    if last and (seed or last.source_digest == digest or last.observed_at > observed):
        return None, last
    return dict(
        shop_pk=shop,
        **{key: external},
        revision=last.revision + 1 if last else 1,
        source_digest=digest,
        observed_at=observed,
    ), last


_IDENTITY_AMOUNT_FIELDS = (
    "settlement_amount",
    "revenue_amount",
    "fee_amount",
    "adjustment_amount",
    "net_sales_amount",
    "shipping_cost_amount",
)


def _statement_identity(raw):
    return {
        "statement_time": _time(raw.get("statement_time")),
        "currency": raw.get("currency"),
        **{field: _amount(raw.get(field)) for field in _IDENTITY_AMOUNT_FIELDS},
    }


def statement_alias(session, shop, raw, tx=None) -> str | None:
    """Return the stored statement id when upstream lists one settlement twice.

    TikTok can list the same settlement under two statement ids (for example
    a re-issued paid statement). Same shop, statement time, currency, money
    split and a compatible payment reference is the same settlement, and its
    payload belongs to the statement already on file.
    """
    try:
        identity = _statement_identity(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if (
        identity["statement_time"] is None
        or identity["currency"] is None
        or identity["settlement_amount"] is None
    ):
        return None
    payment = str(raw["payment_id"]) if raw.get("payment_id") else None
    rows = session.execute(
        text("""WITH latest AS (
        SELECT DISTINCT ON (external_statement_id) id,external_statement_id,statement_time,
               currency,settlement_amount,revenue_amount,fee_amount,adjustment_amount,
               net_sales_amount,shipping_cost_amount,external_payout_id
        FROM finance_next.settlement_statements
        WHERE shop_pk=:shop
        ORDER BY external_statement_id,revision DESC
    )
    SELECT id,external_statement_id,external_payout_id FROM latest
    WHERE statement_time=:statement_time AND currency=:currency
      AND settlement_amount IS NOT DISTINCT FROM :settlement_amount
      AND revenue_amount IS NOT DISTINCT FROM :revenue_amount
      AND fee_amount IS NOT DISTINCT FROM :fee_amount
      AND adjustment_amount IS NOT DISTINCT FROM :adjustment_amount
      AND net_sales_amount IS NOT DISTINCT FROM :net_sales_amount
      AND shipping_cost_amount IS NOT DISTINCT FROM :shipping_cost_amount
    ORDER BY external_statement_id"""),
        {"shop": shop, **identity},
    ).all()
    for row in rows:
        if row.external_payout_id and payment and row.external_payout_id != payment:
            continue
        if tx:
            prior = set(
                session.execute(
                    text("""SELECT external_transaction_id
                    FROM finance_next.settlement_transactions
                    WHERE statement_version_id=:id"""),
                    {"id": row.id},
                ).scalars()
            )
            if prior and prior != set(tx):
                continue
        return row.external_statement_id
    return None


def canonical_statement_id(session, shop, raw, tx=None) -> str:
    """Return the statement id this payload is published under."""
    ext = str(raw.get("id") or raw["statement_id"])
    known = session.scalar(
        text("""SELECT 1 FROM finance_next.settlement_statements
        WHERE shop_pk=:shop AND external_statement_id=:ext LIMIT 1"""),
        {"shop": shop, "ext": ext},
    )
    if known:
        return ext
    return statement_alias(session, shop, raw, tx) or ext


def payout(session, shop, raw, raw_id, observed, *, seed=False):
    external = str(raw.get("payment_id") or raw["id"])
    data, _ = _revision(
        session,
        "payouts",
        "external_payout_id",
        shop,
        external,
        raw,
        observed,
        seed=seed,
    )
    if not data:
        return
    data.update(
        status=raw.get("payment_status") or raw.get("status") or "UNKNOWN",
        raw_record_id=raw_id,
        source_created_at=_time(raw.get("create_time")),
        source_updated_at=_time(raw.get("update_time")),
        paid_at=_time(raw.get("paid_time")),
        exchange_rate=raw.get("exchange_rate") or None,
    )
    for field, prefix in (
        ("amount", ""),
        ("settlement_amount", "settlement_"),
        ("reserve_amount", "reserve_"),
        ("payment_amount_before_exchange", "before_exchange_"),
    ):
        value = raw.get(field)
        currency = raw.get("currency")
        if isinstance(value, dict):
            currency = value.get("currency") or currency
            value = value.get("value")
        amount = _amount(value)
        data[prefix + "amount"] = amount
        data[prefix + "currency"] = currency if amount is not None else None
    _insert(session, "payouts", data)


def statement(
    session, shop, raw, children, observed, *, evidence="SYNC_SCOPE", raw_ids=None
):
    from . import finance as source

    namespace = f"finance_next/{shop}"
    ext = str(raw.get("id") or raw["statement_id"])
    tx = {}
    for row in children:
        key = source._parse_transaction(row)["external_transaction_id"]
        if tx.setdefault(key, row) != row:
            raise ValueError("conflicting duplicate transaction")
    canonical = canonical_statement_id(session, shop, raw, tx)
    # The digest carries the canonical id only: one settlement may be listed
    # under a second id, and alternating payloads must not add a revision per
    # tick. A payload already stored under its own id keeps its old digest.
    content = {
        key: value for key, value in raw.items() if key not in ("id", "statement_id")
    }
    content["id"] = canonical
    data, last = _revision(
        session,
        "settlement_statements",
        "external_statement_id",
        shop,
        canonical,
        [content, tx, raw_ids is None],
        observed,
        seed=raw_ids is not None,
    )
    if not data:
        return
    if last:
        prior = set(
            session.scalars(
                text("""SELECT external_transaction_id FROM finance_next.settlement_transactions
             WHERE statement_version_id=:id"""),
                {"id": last.id},
            )
        )
        if prior.difference(tx):
            if canonical != ext and not tx:
                # A detail-less duplicate repeats the header only; keep the
                # stored transactions instead of deferring a broken snapshot.
                return
            raise ValueError("incomplete statement refresh")
    currency = raw.get("currency")
    period = raw.get("period") or {}
    data.update(
        statement_time=_time(raw.get("statement_time")),
        payment_time=_time(raw.get("payment_time")),
        payment_status=raw.get("payment_status"),
        external_payout_id=str(raw["payment_id"]) if raw.get("payment_id") else None,
        currency=currency,
        detail_count=len(tx),
        details_verified=raw_ids is None,
        shop_evidence=evidence,
        period_start=period.get("start_date"),
        period_end=period.get("end_date"),
        raw_record_id=raw_ids[0]
        if raw_ids
        else source._store_raw(
            session,
            endpoint=namespace + source.STATEMENTS_ENDPOINT,
            external_id=ext,
            payload=raw,
        ).id,
    )
    for k in (
        "settlement",
        "fee",
        "adjustment",
        "net_sales",
        "shipping_cost",
        "revenue",
    ):
        data[k + "_amount"] = _amount(raw.get(k + "_amount"))
    sid = _insert(session, "settlement_statements", data)
    endpoint = source.STATEMENT_TRANSACTIONS_TEMPLATE.format(statement_id=ext)
    for key, row in tx.items():
        unit = row.get("currency") or currency
        tid = _insert(
            session,
            "settlement_transactions",
            {
                "statement_version_id": sid,
                "external_transaction_id": key,
                "transaction_type": row.get("type") or "UNKNOWN",
                "external_order_id": row.get("order_id") or None,
                "adjustment_order_id": row.get("adjustment_order_id") or None,
                "adjustment_id": row.get("adjustment_id") or None,
                "currency": unit,
                "transaction_time": _time(row.get("transaction_time")),
                "order_created_at": _time(row.get("order_create_time")),
                "raw_record_id": raw_ids[1][key]
                if raw_ids
                else source._store_raw(
                    session, endpoint=namespace + endpoint, external_id=key, payload=row
                ).id,
            },
        )
        parts = []
        for col in source._COMPONENT_COLUMNS:
            value = _amount(row.get(col))
            if value is not None:
                parts.append(
                    {
                        "tid": tid,
                        "code": col.removesuffix("_amount").upper(),
                        "amount": value,
                        "currency": row.get(col + "_currency") or unit,
                    }
                )
        if parts:
            session.execute(
                text("""INSERT INTO finance_next.settlement_components
             (transaction_id,component_code,amount,currency) VALUES (:tid,:code,:amount,:currency)"""),
                parts,
            )


def capture(session, shop, external, writer, *args):
    try:
        with session.begin_nested():
            writer(session, shop, *args)
    except Exception as exc:  # noqa: BLE001 - isolate snapshot failures from legacy writes
        session.add(
            SyncIssue(
                job_name="tiktok.finance",
                issue_type="FINANCE_SNAPSHOT_DEFERRED",
                external_id=external,
                details={
                    "shop_pk": shop,
                    "kind": writer.__name__,
                    "error": type(exc).__name__,
                },
            )
        )
        return False
    return True
