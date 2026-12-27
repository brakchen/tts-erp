"""Reconcile a stale, unpaid alias only against an already published payment."""

from datetime import UTC, datetime
from decimal import InvalidOperation

from sqlalchemy import BigInteger, text, update

from tts_erp_v2.db.models import SyncIssue

from ..finance_snapshots import _amount
from ._constants import JOB_NAME
from ._persist import _store_raw

MISSING_IDS = "Existing transaction IDs missing from refresh"


def _endpoint(shop):
    return f"finance_next/{shop}/verified_paid_alias"


def verified_aliases(shop):
    """An immutable receipt only covers that legacy header and paid version."""
    return (
        text("""
        SELECT old.id
        FROM integration.raw_records receipt
        JOIN finance.settlement_statements old
          ON old.external_statement_id=receipt.external_id
         AND old.raw_record_id::text=receipt.payload->>'source_raw_id'
         AND old.payout_id IS NULL
        JOIN finance_next.settlement_statements v
          ON v.id::text=receipt.payload->>'paid_version_id'
         AND v.shop_pk=:alias_shop AND v.details_verified AND v.payment_status='PAID'
        WHERE receipt.endpoint=:alias_endpoint
          AND NOT EXISTS (
            SELECT 1 FROM finance_next.settlement_statements newer
            WHERE newer.shop_pk=v.shop_pk AND
             (newer.external_statement_id=old.external_statement_id OR
              (newer.external_statement_id=v.external_statement_id AND newer.revision>v.revision))
          )
    """)
        .bindparams(alias_shop=shop, alias_endpoint=_endpoint(shop))
        .columns(id=BigInteger)
    )


def _orders(rows, currency):
    """Reject ambiguous mappings, even if the total still balances."""
    result = {}
    for row in rows:
        key = row.get("order_id") if row else None
        if (
            not key
            or key in result
            or row.get("type") != "ORDER"
            or row.get("currency") != currency
            or row.get("adjustment_id")
            or row.get("adjustment_order_id")
            or row.get("settlement_amount") is None
        ):
            return None
        result[key] = (
            row.get("order_create_time"),
            *(
                _amount(row.get(field + "_amount"))
                for field in (
                    "settlement",
                    "revenue",
                    "shipping_cost",
                    "fee",
                    "adjustment",
                )
            ),
        )
    return result


def _proof(session, shop, prior, payout, header, rows, expected):
    if (
        not prior
        or not payout
        or header.get("payment_status") != "PAID"
        or not header.get("id")
    ):
        return None
    incoming = {r.get("id") for r in rows}
    if (
        not expected
        or expected & incoming
        or len(expected) != len(rows)
        or len(incoming) != len(rows)
    ):
        return None
    params = {
        "shop": shop,
        "prior": prior,
        "payout": payout,
        "source": header["id"],
        "payment": header["payment_id"],
        "incoming": list(incoming),
        "n": len(rows),
    }
    # The stored PAID response itself must name the pending ID. Equal
    # timestamps, payouts or amounts alone cannot establish an alias.
    matches = session.execute(
        text("""
        WITH latest AS (
            SELECT DISTINCT ON (external_statement_id) *
            FROM finance_next.settlement_statements WHERE shop_pk=:shop
            ORDER BY external_statement_id,revision DESC
        )
        SELECT v.id, old.raw_record_id, paid.id AS keeper, h.payload
        FROM latest v
        JOIN integration.raw_records h ON h.id=v.raw_record_id
        JOIN finance.settlement_statements paid ON paid.external_statement_id=v.external_statement_id
        JOIN integration.raw_records ph ON ph.id=paid.raw_record_id AND ph.payload=h.payload
        JOIN finance.settlement_statements old ON old.id=:prior AND old.external_statement_id=:source
        JOIN integration.raw_records oh ON oh.id=old.raw_record_id
        WHERE v.external_statement_id<>:source AND h.payload->>'id'=:source
          AND v.payment_status='PAID' AND v.details_verified AND v.published_at<=statement_timestamp()
          AND v.external_payout_id=:payment AND paid.payout_id=:payout AND v.detail_count=:n
          AND old.payout_id IS NULL AND oh.payload->>'payment_status'='PROCESSING'
          AND old.statement_time=v.statement_time AND oh.payload->>'currency'=v.currency
          AND oh.payload->>'settlement_amount'=h.payload->>'settlement_amount'
          AND NOT EXISTS (SELECT 1 FROM latest WHERE external_statement_id=:source)
          AND NOT EXISTS (SELECT 1 FROM finance_next.settlement_transactions
                          WHERE external_transaction_id=ANY(:incoming))
          AND (SELECT count(*) FROM finance.settlement_transactions
               WHERE settlement_statement_id=paid.id)=:n
    """),
        params,
    ).all()
    if len(matches) != 1 or matches[0].payload != header:
        return None
    version = matches[0]
    lines = session.execute(
        text("""
        SELECT t.external_transaction_id AS tid, r.payload AS published, r0.payload AS pending,
               r1.payload AS booked, c.amount
        FROM finance_next.settlement_transactions t
        JOIN finance_next.settlement_components c ON c.transaction_id=t.id
          AND c.component_code='SETTLEMENT' AND c.currency=t.currency
        JOIN integration.raw_records r ON r.id=t.raw_record_id
        JOIN commerce.sales_orders o ON o.shop_pk=:shop AND o.order_id=t.external_order_id
        JOIN finance.settlement_transactions a ON a.settlement_statement_id=:prior
          AND a.order_pk=o.id AND a.external_transaction_id=t.external_transaction_id
        JOIN finance.settlement_transactions b ON b.settlement_statement_id=:keeper
          AND b.order_pk=o.id AND b.external_transaction_id=t.external_transaction_id
        JOIN integration.raw_records r0 ON r0.id=a.raw_record_id
        JOIN integration.raw_records r1 ON r1.id=b.raw_record_id
        WHERE t.statement_version_id=:version AND t.transaction_type='ORDER'
          AND t.currency=:currency AND r.payload->>'order_id'=o.order_id
          AND r.payload->>'id'=t.external_transaction_id
    """),
        dict(
            params,
            version=version.id,
            keeper=version.keeper,
            currency=header["currency"],
        ),
    ).all()
    if len(lines) != len(rows) or {x.tid for x in lines} != expected:
        return None
    try:
        orders = _orders(rows, header["currency"])
        if not orders or any(
            _amount(x.published.get("settlement_amount")) != x.amount for x in lines
        ):
            return None
        if any(
            _orders((x._mapping[k] for x in lines), header["currency"]) != orders
            for k in ("published", "pending", "booked")
        ):
            return None
    except (InvalidOperation, ValueError, TypeError):
        return None
    return version


def reconcile(session, shop, prior, payout, header, rows, expected):
    proof = _proof(session, shop, prior, payout, header, rows, expected)
    if proof is None:
        return False
    # Archive the verified response separately. No ledger rows or payment
    # statuses change and the regular replacement guard stays in force.
    _store_raw(
        session,
        endpoint=_endpoint(shop),
        external_id=header["id"],
        payload={
            "source_raw_id": proof.raw_record_id,
            "paid_version_id": proof.id,
            "statement": header,
            "transactions": rows,
        },
    )
    same = (
        SyncIssue.job_name == JOB_NAME,
        SyncIssue.external_id == header["id"],
        SyncIssue.issue_type == "INVALID_TRANSACTION_PAGE",
        SyncIssue.details["shop_pk"].astext == str(shop),
        SyncIssue.details["reason"].astext == MISSING_IDS,
        SyncIssue.details["missing_count"].astext == str(len(rows)),
        SyncIssue.resolved_at.is_(None),
    )
    now = datetime.now(UTC)
    detected = session.scalars(
        update(SyncIssue)
        .where(*same)
        .values(resolved_at=now)
        .returning(SyncIssue.detected_at)
    ).all()
    # The companion alert has only a shop scope. Require an exact run
    # boundary and one failed row, never clear an arbitrary nearby alert.
    for stamp in detected:
        session.execute(
            text("""
            UPDATE integration.sync_issues d SET resolved_at=:now,updated_at=:now
            FROM integration.sync_jobs j, commerce.shops s
            WHERE s.id=:shop AND j.extra->>'shop_id'=s.shop_id
              AND j.job_name=:job AND j.rows_failed=1 AND j.status='succeeded'
              AND :stamp BETWEEN j.started_at AND j.finished_at
              AND d.detected_at BETWEEN :stamp AND j.finished_at
              AND d.job_name=:job AND d.external_id=s.shop_id AND d.resolved_at IS NULL
              AND d.issue_type='STATEMENT_RECHECK_DEFERRED'
              AND d.details=jsonb_build_object('section','statement_recheck',
                          'failed_rows',1,'statements',1,'refreshed',0)
        """),
            {"now": now, "shop": shop, "job": JOB_NAME, "stamp": stamp},
        )
    return True
