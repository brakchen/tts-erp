import hashlib
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import text

from tts_erp_v2.commerce.shop_access import authorized_shop_clause

VN = timezone(timedelta(hours=7))
CODES = {
    "wrong": ["ecom_order_delivered_refund_and_return_reason_wrong_size"],
    "fit": ["ecom_order_delivered_refund_and_return_reason_item_too_big_too_small"],
    "description": [
        "ecom_order_delivered_refund_and_return_reason_not_match_description"
    ],
    "wrong_product": [
        "ecom_order_delivered_refund_and_return_reason_wrong_product",
        "ecom_order_delivered_refund_reason_wrong_product_seller",
    ],
    "variation": ["buyer_cancel_wrong_item_variation_(colour,_size,_etc.)"],
    "pickup_timeout": ["system_cancel_order_reason_shipping_timeout"],
}

REASON = {code: k for k, v in CODES.items() for code in v}
VALID = {
    "BUYER_SHIPPED_ITEM",
    "AWAITING_BUYER_SHIP",
    "RETURN_OR_REFUND_REQUEST_COMPLETE",
    "RETURN_OR_REFUND_REQUEST_SUCCESS",
}
WITHDRAWN = {
    "RETURN_OR_REFUND_REQUEST_CANCEL",
    "RETURN_OR_REFUND_REQUEST_CANCELLED",
    "CANCELLATION_REQUEST_CANCEL",
    "CANCELLATION_REQUEST_CANCELLED",
}


def read_cases(db, shops, start, end):
    rows = db.execute(
        text("""
    SELECT DISTINCT c.id AS pk,c.shop_pk AS shop,c.order_pk AS ord,o.order_id,c.case_type,c.status,
      c.reason_code,c.created_at_source AS ts,c.handled_at,p.id AS spu,p.spu_id
    FROM after_sales.cases c JOIN commerce.sales_orders o ON o.id=c.order_pk AND o.shop_pk=c.shop_pk
    LEFT JOIN after_sales.case_lines a ON a.case_id=c.id
    LEFT JOIN commerce.sales_order_lines l ON l.id=a.sales_order_line_id AND l.order_pk=o.id
    LEFT JOIN commerce.products_spu p ON p.id=l.spu_pk AND p.shop_pk=c.shop_pk
    WHERE c.shop_pk=ANY(:shops) AND c.created_at_source>=:start AND c.created_at_source<:stop
    ORDER BY ts DESC,pk DESC,spu
    """),
        {
            "shops": list(shops),
            "start": datetime.combine(start, time.min, VN),
            "stop": datetime.combine(end + timedelta(days=1), time.min, VN),
        },
    )
    result = []
    for x in rows.mappings():
        cancel = x["case_type"] in ("CANCEL", "CANCELLATION")
        reason = REASON.get((x["reason_code"] or "").strip().lower())
        valid = (
            x["status"] == "CANCELLATION_REQUEST_COMPLETE"
            if cancel
            else x["case_type"] in ("RETURN_AND_REFUND", "REFUND_ONLY")
            and x["status"] in VALID
        )
        result.append(
            dict(
                x,
                day=x["ts"].astimezone(VN).date(),
                valid=valid,
                reason=reason
                if cancel == (reason in ("variation", "pickup_timeout"))
                else None,
            )
        )
    return result


def overview(rows, shops, shop, reason, spu, search):
    chosen = [
        x
        for x in rows
        if (not shop or x["shop"] == shop)
        and (not reason or x["reason"] == reason)
        and (not spu or x["spu"] == spu)
        and search in (x["spu_id"] or "")
    ]
    summary = {
        "cases": len({x["pk"] for x in chosen}),
        "withdrawn": len({x["pk"] for x in chosen if x["status"] in WITHDRAWN}),
        "completedOrders": len(
            {
                x["ord"]
                for x in chosen
                if x["valid"] and x["status"] == "RETURN_OR_REFUND_REQUEST_COMPLETE"
            }
        ),
        "validOrders": len({x["ord"] for x in chosen if x["valid"]}),
        "monitoredOrders": len(
            {x["ord"] for x in chosen if x["valid"] and x["reason"]}
        ),
    }
    by = defaultdict(set)
    for x in rows:
        if x["valid"] and x["reason"]:
            by[x["shop"], x["reason"]].add(x["ord"])
            by[x["shop"], None].add(x["ord"])
    return {
        "summary": summary,
        "matrix": [
            {
                "shopPk": s,
                "uniqueOrders": len(by[s, None]),
                "byReason": {k: len(by[s, k]) for k in CODES},
            }
            for s in shops
        ],
    }


def groups(rows, start, end, freq_spu=3, freq_shop=5):
    buckets = defaultdict(dict)
    for x in rows:
        if not x["valid"] or not x["reason"]:
            continue
        for p in {None, x["spu"]}:
            buckets[x["shop"], p, x["reason"]][x["pk"]] = x
    span = (end - start).days + 1
    result = []
    for (shop, spu, reason), cases in buckets.items():
        days = defaultdict(set)
        for x in cases.values():
            days[(end - x["day"]).days].add(x["ord"])

        def count(n, days=days):
            return len(set().union(*(v for k, v in days.items() if k < n)))

        n7, n30 = count(7), count(30)
        peak = max(len(days.get(i, set()) | days.get(i + 1, set())) for i in range(6))
        active = {k for k in days if k < 30}
        store = buckets[shop, None, reason].values()

        def sc(n, store=store):
            return len({x["ord"] for x in store if (end - x["day"]).days < n})

        s7, s30 = sc(7), sc(30)
        rules = []
        if n7 >= (freq_spu if spu else freq_shop):
            rules.append("FREQUENT")
        if peak >= (3 if spu else 5):
            rules.append("BURST")
        if (
            span > 7
            and n30 >= (4 if spu else 8)
            and len(active) >= (3 if spu else 5)
            and len({k // 7 for k in active}) >= 2
        ):
            rules.append("RECURRING")
        if spu and any(
            a >= 3 and b >= 4 and a * 5 >= 2 * b for a, b in [(n7, s7), (n30, s30)]
        ):
            rules.append("CONCENTRATED")
        historical = any(
            len(set().union(*(days.get(i, set()) for i in range(j, j + 7))))
            >= (freq_spu if spu else freq_shop)
            or len(days.get(j, set()) | days.get(j + 1, set())) >= (3 if spu else 5)
            for j in days
        )
        latest = max(cases.values(), key=lambda x: x["ts"])
        result.append(
            {
                "groupKey": f"{shop}-{spu or 0}-{reason}",
                "shopPk": shop,
                "spuPk": spu,
                "spuId": latest["spu_id"] if spu else None,
                "reason": reason,
                "cases": len(cases),
                "orders": count(span),
                "orders7": n7,
                "orders30": n30,
                "days": len(days),
                "days30": len(active),
                "peak2in7": peak,
                "shopOrders7": s7,
                "shopOrders30": s30,
                "latestAt": latest["ts"].astimezone(VN),
                "rules": rules,
                "state": None,
                "eventId": None,
                "daily": [
                    {"day": end - timedelta(days=i), "orders": len(days.get(i, ()))}
                    for i in reversed(range(span))
                ],
                "history": not n7 and bool(historical or rules),
                "facts": list(cases.values()),
            }
        )
    return sorted(
        result,
        key=lambda g: (-len(g["rules"]), -g["orders7"], -g["orders"], g["groupKey"]),
    )


_SHOPS = text(
    """SELECT s.id,coalesce(nullif(s.shop_alias,''),s.account_name,s.shop_id) AS name,
 count(distinct c.job_name) filter(where c.cursor_epoch_ms>0) AS sources,min(c.cursor_epoch_ms) AS ms,max(c.updated_at) AS modified
 FROM commerce.shops s LEFT JOIN integration.sync_cursors c ON c.scope=s.shop_id AND c.job_name IN ('tiktok.orders.success','tiktok.logistics.success','tiktok.after_sales.success')
 WHERE s.platform='tiktok' AND """
    + authorized_shop_clause("s")
    + " GROUP BY s.id ORDER BY s.id"
)


def cohort_sources_ready(row):
    return row.sources == 3 and (row.ms or 0) > 0


def shop_options(db):
    rows = list(db.execute(_SHOPS))
    return {
        "shops": {row.id: row.name for row in rows},
        "readyShopPks": [row.id for row in rows if cohort_sources_ready(row)],
    }


def context(db, shop=None):
    rows = [x for x in db.execute(_SHOPS) if shop is None or x.id == shop]
    if not rows:
        raise HTTPException(404, "Shop is not authorized")
    now = datetime.now(UTC)
    stamp = min(r.ms or 0 for r in rows)
    t = (
        datetime.fromtimestamp(stamp / 1000, UTC)
        if all(cohort_sources_ready(r) for r in rows)
        else None
    )
    complete = min(t, now).astimezone(VN).date() - timedelta(days=1) if t else None
    return {x.id: x.name for x in rows}, {
        "generatedAt": now,
        "completeThrough": complete,
        "stale": not t or now - t > timedelta(minutes=30),
        "revision": hashlib.sha256(str(rows).encode()).hexdigest(),
    }
