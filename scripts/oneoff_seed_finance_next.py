"""Preview by default. Only seed missing shop-scoped keys from pinned ERP raw records."""

from __future__ import annotations

import argparse
from collections import Counter

from sqlalchemy import text

from tts_erp_v2.db.base import get_session_factory
from tts_erp_v2.jobs.tiktok import finance_snapshots as writer


def seed(session, *, apply=False):
    counts = Counter()
    for row in session.execute(
        text("""
        SELECT p.shop_pk,p.external_payout_id,r.id,r.payload,r.captured_at
        FROM finance.payouts p LEFT JOIN integration.raw_records r ON r.id=p.raw_record_id
        WHERE NOT EXISTS (SELECT FROM finance_next.payouts n WHERE n.shop_pk=p.shop_pk
          AND n.external_payout_id=p.external_payout_id)
        ORDER BY p.shop_pk,p.external_payout_id""")
    ):
        raw = row.payload or {}
        if str(raw.get("payment_id") or raw.get("id") or "") != row.external_payout_id:
            counts["invalid_payment"] += 1
            continue
        counts["candidate_payments"] += 1
        if apply:
            writer.payout(session, row.shop_pk, raw, row.id, row.captured_at, seed=True)

    for bill in session.execute(
        text("""
        SELECT s.id,s.external_statement_id,r.id AS rid,r.payload,r.captured_at,p.shop_pk
        FROM finance.settlement_statements s
        LEFT JOIN integration.raw_records r ON r.id=s.raw_record_id
        LEFT JOIN finance.payouts p ON p.id=s.payout_id
        ORDER BY s.id""")
    ):
        raw = bill.payload or {}
        if (
            str(raw.get("id") or raw.get("statement_id") or "")
            != bill.external_statement_id
        ):
            counts["invalid_header"] += 1
            continue
        items = session.execute(
            text("""
          SELECT t.external_transaction_id,r.id,r.payload,o.shop_pk
          FROM finance.settlement_transactions t
          LEFT JOIN integration.raw_records r ON r.id=t.raw_record_id
          LEFT JOIN commerce.sales_orders o ON o.id=t.order_pk
          WHERE t.settlement_statement_id=:id"""),
            {"id": bill.id},
        ).all()
        if any(
            not x.payload
            or str(x.payload.get("transaction_id") or x.payload.get("id") or "")
            != x.external_transaction_id
            for x in items
        ):
            counts["invalid_details"] += 1
            continue
        orders = {x.shop_pk for x in items if x.shop_pk is not None}
        shops = orders.copy()
        if bill.shop_pk is not None:
            shops.add(bill.shop_pk)
        if len(shops) != 1:
            counts["shop_unresolved"] += 1
            continue
        shop = shops.pop()
        if raw.get("payment_id"):
            candidates = set(
                session.scalars(
                    text(
                        "SELECT shop_pk FROM finance.payouts WHERE external_payout_id=:pay"
                    ),
                    {"pay": str(raw["payment_id"])},
                )
            )
            if candidates and shop not in candidates:
                counts["shop_conflict"] += 1
                continue
        if session.scalar(
            text("""SELECT EXISTS (SELECT FROM finance_next.settlement_statements
              WHERE shop_pk=:shop AND external_statement_id=:ext)"""),
            {"shop": shop, "ext": bill.external_statement_id},
        ):
            counts["already_present"] += 1
            continue
        counts["candidate_statements"] += 1
        counts["unverified_details"] += 1
        counts["candidate_transactions"] += len(items)
        if not items:
            counts["without_details"] += 1
        if apply:
            writer.statement(
                session,
                shop,
                raw,
                [x.payload for x in items],
                bill.captured_at,
                evidence="ORDER" if orders else "PAYOUT",
                raw_ids=(bill.rid, {x.external_transaction_id: x.id for x in items}),
            )
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with get_session_factory().begin() as session:
        session.execute(
            text(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
                + ("" if args.apply else ", READ ONLY")
            )
        )
        result = seed(session, apply=args.apply)
    print("apply" if args.apply else "preview", dict(result))
