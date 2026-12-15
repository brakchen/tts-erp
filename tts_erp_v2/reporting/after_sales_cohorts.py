"""Pure reference implementation for the rows of cohort_facts.sql. No I/O."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from fractions import Fraction
from typing import Any

METRICS = ("size", "description", "either")
Row = dict[str, Any]


def windows(end: date, days: int, through: date) -> Row:
    if days not in (7, 14, 28) or end + timedelta(days=14) > through:
        raise ValueError("INVALID_OR_IMMATURE_COHORT")
    start = end - timedelta(days=days - 1)
    return {
        "signedFrom": start.isoformat(),
        "signedTo": end.isoformat(),
        "baselineFrom": (start - timedelta(days=28)).isoformat(),
        "baselineTo": (start - timedelta(days=1)).isoformat(),
        "observedThrough": (end + timedelta(days=14)).isoformat(),
        "observationHours": 336,
        "timezone": "Asia/Ho_Chi_Minh",
    }


def empty() -> Row:
    return {
        "orders": 0,
        "units": 0,
        "wrong": 0,
        "fit": 0,
        "size": 0,
        "description": 0,
        "either": 0,
    }


def add(t: Row, f: Mapping[str, Any]) -> None:
    t["orders"] += 1
    if f["units"] is None or t["units"] is None:
        t["units"] = None
    else:
        t["units"] += int(f["units"])
    for k in ("wrong", "fit", "description"):
        t[k] += int(f[k])
    t["size"] += int(f["wrong"] or f["fit"])
    t["either"] += int(f["wrong"] or f["fit"] or f["description"])


def ratio(n: int | None, d: int | None) -> Fraction | None:
    return Fraction(n, d) if d and n is not None else None


def wire(v: Fraction | None) -> float | None:
    return None if v is None else float(v)


def pp(x: Fraction | None, y: Fraction | None) -> float | None:
    return None if x is None or y is None else float(100 * (x - y))


def compare(x: Row, y: Row, shop: Row | None, k: str) -> Row:
    a, b = ratio(x[k], x["orders"]), ratio(y[k], y["orders"])
    if x["orders"] == 0:
        flag = "NO_DELIVERIES"
    elif x["orders"] < 50:
        flag = "LOW_SAMPLE"
    elif y["orders"] < 100:
        flag = "LOW_BASE"
    elif not y[k]:
        flag = "ZERO_BASE"
    elif (
        x[k] >= 3
        and a is not None
        and b is not None
        and a >= b * 2
        and a - b >= Fraction(1, 100)
    ):
        flag = "CHECK_PARTS" if k == "either" else "REVIEW"
    else:
        flag = "NORMAL"
    shares = None
    if shop is not None:
        p, u, o = (
            ratio(x[k], shop[k]),
            ratio(x["units"], shop["units"]),
            ratio(x["orders"], shop["orders"]),
        )
        shares = {
            "problem": wire(p),
            "units": wire(u),
            "orders": wire(o),
            "problemMinusUnitsPp": pp(p, u),
            "problemMinusOrdersPp": pp(p, o),
        }
    return {
        "rate": wire(a),
        "baselineRate": wire(b),
        "deltaPp": pp(a, b),
        "multiple": wire(a / b) if a is not None and b else None,
        "signal": flag,
        "shares": shares,
    }


def summarize(rows: Iterable[Mapping[str, Any]], shop_pks: list[int]) -> list[Row]:
    """Return all scopes before filters. Use only the server-authorized shop intersection."""
    allowed = set(shop_pks)
    if not allowed:
        raise ValueError("NO_AUTHORIZED_SHOPS")
    groups: dict[tuple[int | None, int | None], Row] = {}
    seen = set()

    def group(s: int | None, p: int | None, pid: str | None = None) -> Row:
        if (s, p) not in groups:
            groups[s, p] = {
                "scope": "all" if s is None else "shop" if p is None else "spu",
                "shopPk": s,
                "spuPk": p,
                "spuId": pid,
                "current": empty(),
                "baseline": empty(),
            }
        return groups[s, p]

    total = group(None, None)
    for s in sorted(allowed):
        group(s, None)
    for f in rows:
        s, p, period = f["shop_pk"], f["spu_pk"], f["period"]
        if s not in allowed or period not in ("current", "baseline"):
            raise ValueError("INVALID_SCOPE")
        key = (s, p, f["order_pk"])
        if key in seen:
            raise ValueError("DUPLICATE_ORDER_FACT")
        seen.add(key)
        add(group(s, p, f["spu_id"])[period], f)
        if p is None:
            add(total[period], f)

    for (s, p), row in groups.items():
        shop = groups[s, None]["current"] if p is not None else None
        row["metrics"] = {
            k: compare(row["current"], row["baseline"], shop, k) for k in METRICS
        }
    return list(groups.values())


COHORT_FACTS_SQL = """
-- PostgreSQL | SQLAlchemy text() | Read-only | do not expose these facts in a list response.
-- :shop_pks bigint[] is the server-authorized intersection. :end_day is the last VN delivery date.
-- :days is 7, 14 or 28. :through_day is the last complete VN application date.
WITH args AS (
 SELECT CAST(:end_day AS date) AS d, CAST(:days AS integer) AS n,
        CAST(:through_day AS date) AS through_day, CAST(:shop_pks AS bigint[]) AS shops
), bounds AS (
 SELECT shops,
   CAST(d+1 AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh' AS end_excl,
   CAST(d+1-n AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh' AS start_ts,
   CAST(d+1-n-28 AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh' AS base_ts
 FROM args WHERE n IN (7,14,28) AND d+14 <= through_day
), orders_scoped AS (
 SELECT o.id AS order_pk,o.shop_pk,o.delivered_at,o.order_time
 FROM commerce.sales_orders o CROSS JOIN bounds b
 WHERE o.shop_pk=ANY(b.shops) AND COALESCE(o.status,'') NOT IN ('CANCELLED','CANCELED')
   AND (o.delivered_at IS NULL OR (o.delivered_at>=b.base_ts AND o.delivered_at<b.end_excl))
   AND (o.order_time IS NULL OR o.order_time<b.end_excl)
), package_times AS (
 SELECT o.order_pk, s.id,
        COALESCE(s.delivered_at,min(t.event_at) FILTER (WHERE t.action_code=50101)) AS signed_at
 FROM orders_scoped o JOIN fulfillment.shipments s ON s.order_pk=o.order_pk
 LEFT JOIN fulfillment.tracking_events t ON t.shipment_id=s.id AND t.action_code=50101
 WHERE o.delivered_at IS NULL GROUP BY o.order_pk,s.id,s.delivered_at
), fallback AS (
 SELECT t.order_pk, max(t.signed_at) AS signed_at FROM package_times t
 JOIN commerce.sales_orders so ON so.id=t.order_pk
 LEFT JOIN integration.raw_records rr ON rr.id=so.raw_record_id
 GROUP BY t.order_pk HAVING count(*)=count(t.signed_at)
 AND count(*)>=max(CASE WHEN jsonb_typeof(rr.payload->'packages')='array'
       THEN jsonb_array_length(rr.payload->'packages') ELSE 1 END)
), cohort AS (
 SELECT o.order_pk,o.shop_pk,COALESCE(o.delivered_at,f.signed_at) AS signed_at,
        CASE WHEN COALESCE(o.delivered_at,f.signed_at)>=b.start_ts THEN 'current' ELSE 'baseline' END AS period
 FROM orders_scoped o LEFT JOIN fallback f USING(order_pk) CROSS JOIN bounds b
 WHERE COALESCE(o.delivered_at,f.signed_at)>=b.base_ts AND COALESCE(o.delivered_at,f.signed_at)<b.end_excl
   AND (o.order_time IS NULL OR COALESCE(o.delivered_at,f.signed_at)>=o.order_time)
), lines AS (
 SELECT o.order_pk,o.shop_pk,l.id AS line_pk,p.id AS spu_pk,p.spu_id,l.quantity
 FROM cohort o JOIN commerce.sales_order_lines l ON l.order_pk=o.order_pk
 LEFT JOIN commerce.products_spu p ON p.id=l.spu_pk AND p.shop_pk=o.shop_pk
 WHERE COALESCE(l.line_status,'') NOT IN ('CANCELLED','CANCELED')
), eligible AS (
 SELECT o.order_pk,o.shop_pk,c.id AS case_pk,c.created_at_source,
   CASE lower(btrim(c.reason_code))
    WHEN 'ecom_order_delivered_refund_and_return_reason_wrong_size' THEN 'wrong'
    WHEN 'ecom_order_delivered_refund_and_return_reason_item_too_big_too_small' THEN 'fit'
    WHEN 'ecom_order_delivered_refund_and_return_reason_not_match_description' THEN 'description'
   END AS reason
 FROM cohort o JOIN after_sales.cases c ON c.order_pk=o.order_pk AND c.shop_pk=o.shop_pk
 WHERE c.case_type IN ('RETURN_AND_REFUND','REFUND_ONLY')
   AND c.status IN ('BUYER_SHIPPED_ITEM','AWAITING_BUYER_SHIP',
                    'RETURN_OR_REFUND_REQUEST_COMPLETE','RETURN_OR_REFUND_REQUEST_SUCCESS')
   AND c.created_at_source>=o.signed_at AND c.created_at_source<o.signed_at+interval '336 hours'
), order_units AS (
 SELECT o.order_pk,CASE WHEN count(l.line_pk)>0 AND bool_and(COALESCE(l.quantity>0 AND l.quantity=trunc(l.quantity),false))
                        THEN sum(l.quantity) END AS units
 FROM cohort o LEFT JOIN lines l USING(order_pk) GROUP BY o.order_pk
), subjects AS (
 SELECT o.*, CAST(NULL AS bigint) AS spu_pk,CAST(NULL AS text) AS spu_id,u.units
 FROM cohort o JOIN order_units u USING(order_pk)
 UNION ALL
 SELECT o.*,l.spu_pk,l.spu_id,
        CASE WHEN bool_and(COALESCE(l.quantity>0 AND l.quantity=trunc(l.quantity),false))
             THEN sum(l.quantity) END AS units
 FROM cohort o JOIN lines l USING(order_pk) WHERE l.spu_pk IS NOT NULL
 GROUP BY o.order_pk,o.shop_pk,o.signed_at,o.period,l.spu_pk,l.spu_id
), linked AS (
 SELECT e.*,CAST(NULL AS bigint) AS spu_pk FROM eligible e WHERE e.reason IS NOT NULL
 UNION ALL
 SELECT DISTINCT e.*,l.spu_pk FROM eligible e
 JOIN after_sales.case_lines c ON c.case_id=e.case_pk
 JOIN lines l ON l.line_pk=c.sales_order_line_id AND l.order_pk=e.order_pk AND l.shop_pk=e.shop_pk
 WHERE l.spu_pk IS NOT NULL AND e.reason IS NOT NULL
)
SELECT s.period,s.shop_pk,s.order_pk,s.signed_at,s.spu_pk,s.spu_id,s.units,
       COALESCE(bool_or(l.reason='wrong'),false) AS wrong,
       COALESCE(bool_or(l.reason='fit'),false) AS fit,
       COALESCE(bool_or(l.reason='description'),false) AS description,
       COALESCE(jsonb_agg(jsonb_build_object('casePk',l.case_pk,'reason',l.reason,'createdAt',l.created_at_source)
         ORDER BY l.created_at_source,l.case_pk) FILTER (WHERE l.case_pk IS NOT NULL),'[]'::jsonb) AS evidence
FROM subjects s LEFT JOIN linked l ON l.order_pk=s.order_pk AND l.shop_pk=s.shop_pk
 AND l.spu_pk IS NOT DISTINCT FROM s.spu_pk
GROUP BY s.period,s.shop_pk,s.order_pk,s.signed_at,s.spu_pk,s.spu_id,s.units
ORDER BY s.shop_pk,s.spu_pk NULLS FIRST,s.signed_at,s.order_pk
"""

QUALITY_SQL = (
    COHORT_FACTS_SQL.split("), order_units AS")[0]
    + """)
SELECT 'MISSING_DELIVERY_TIME',count(*) FROM orders_scoped o
 JOIN commerce.sales_orders s ON s.id=o.order_pk LEFT JOIN fallback f USING(order_pk)
 WHERE s.status IN ('DELIVERED','COMPLETED') AND coalesce(o.delivered_at,f.signed_at) IS NULL
 UNION ALL
 SELECT 'UNKNOWN_STATUS',count(distinct c.id) FROM cohort o JOIN after_sales.cases c ON c.order_pk=o.order_pk AND c.shop_pk=o.shop_pk
 WHERE c.case_type IN ('RETURN_AND_REFUND','REFUND_ONLY') AND c.created_at_source>=o.signed_at AND c.created_at_source<o.signed_at+interval '336 hours'
 AND coalesce(c.status,'') NOT IN ('BUYER_SHIPPED_ITEM','AWAITING_BUYER_SHIP','RETURN_OR_REFUND_REQUEST_COMPLETE','RETURN_OR_REFUND_REQUEST_SUCCESS','RETURN_OR_REFUND_REQUEST_CANCEL','RETURN_OR_REFUND_REQUEST_REJECT','RETURN_OR_REFUND_REQUEST_REJECTED','RETURN_OR_REFUND_REQUEST_CANCELLED')
 UNION ALL
 SELECT 'UNMAPPED_SPU',count(distinct o.order_pk) FROM cohort o LEFT JOIN lines l USING(order_pk)
 WHERE l.spu_pk IS NULL OR EXISTS (SELECT 1 FROM eligible e LEFT JOIN after_sales.case_lines c ON c.case_id=e.case_pk
 LEFT JOIN lines m ON m.line_pk=c.sales_order_line_id AND m.order_pk=e.order_pk WHERE e.order_pk=o.order_pk AND m.spu_pk IS NULL)
"""
)
