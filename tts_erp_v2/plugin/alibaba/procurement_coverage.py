"""TikTok 目标订单的采购平台与关联覆盖，只读，不推断缺失订单一定存在。"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.plugin.alibaba.refund_values import stamp

PROCUREMENT_CATEGORIES = (
    "LINKED_1688",
    "MISSING_ALIBABA_HEADER",
    "NON_1688_PURCHASE",
    "UNKNOWN_PURCHASE_PLATFORM",
    "MISSING_PURCHASE_LINK_SHIPPED",
    "NO_PURCHASE_EVIDENCE_UNSHIPPED",
)

_SQL = r"""
WITH latest AS (
 SELECT r.*,row_number() OVER(
   PARTITION BY external_purchase_order_id ORDER BY captured_at DESC,id DESC
 ) AS rn
 FROM miaoshou.purchase_order_raw_records r
), raw_links AS (
 SELECT r.external_purchase_order_id AS purchase_order_id,
        pkg."platformOrderSn" AS tiktok_order_id,
        r.payload ->> 'purchasePlatformName' AS platform_name
 FROM latest r
 CROSS JOIN LATERAL jsonb_to_recordset(r.payload -> 'opOrderPackageList')
   pkg("platformOrderSn" text)
 WHERE r.rn = 1 AND nullif(btrim(pkg."platformOrderSn"), '') IS NOT NULL
), cs AS (
 SELECT c.order_pk,
        bool_or(c.case_type = 'CANCEL' AND c.status = 'CANCELLATION_REQUEST_COMPLETE') AS cancel_complete,
        bool_or(c.case_type IN ('REFUND_ONLY','RETURN_AND_REFUND')
          AND c.status IN ('RETURN_OR_REFUND_REQUEST_COMPLETE','RETURN_OR_REFUND_REQUEST_SUCCESS')) AS refund_complete
 FROM after_sales.cases c
 GROUP BY c.order_pk
), target_orders AS (
 SELECT o.id AS order_pk,o.order_id,o.status,o.shipped_at,o.order_time,
        s.id AS shop_pk,s.shop_id,coalesce(s.shop_alias,s.account_name) AS shop_name
 FROM commerce.sales_orders o
 JOIN commerce.shops s ON s.id = o.shop_pk
 LEFT JOIN cs ON cs.order_pk = o.id
 WHERE (o.status = 'CANCELLED' OR coalesce(cs.cancel_complete,false) OR coalesce(cs.refund_complete,false))
   AND (CAST(:shop_pk AS bigint) IS NULL OR s.id = :shop_pk)
)
SELECT t.*,
       rl.purchase_order_id AS raw_purchase_id,rl.platform_name AS raw_platform,
       EXISTS(SELECT 1 FROM plugin.alibaba_orders a WHERE a.order_id = rl.purchase_order_id) AS raw_header,
       sl.purchase_order_sn AS structured_purchase_id,sl.purchase_platform AS structured_platform,
       EXISTS(SELECT 1 FROM plugin.alibaba_orders a WHERE a.order_id = sl.purchase_order_sn) AS structured_header
FROM target_orders t
LEFT JOIN raw_links rl ON rl.tiktok_order_id = t.order_id
LEFT JOIN miaoshou.tiktok_purchase_order_links sl ON sl.order_pk = t.order_pk AND sl.active
ORDER BY t.order_time DESC NULLS LAST,t.order_id
"""


def _platform_of(purchase_id: str, platform_name: str | None) -> str:
    normalized = (platform_name or "").strip().casefold()
    if normalized:
        return "1688" if normalized in {"1688", "1688妙手"} else "OTHER"
    return "1688" if re.fullmatch(r"[0-9]+", purchase_id) else "UNKNOWN"


def _classify(order: dict) -> str:
    links = order["purchaseLinks"]
    platforms = {
        _platform_of(link["purchaseOrderId"], link["platform"])
        for link in links
    }
    if any(
        platform == "1688" and link["headerExists"]
        for link, platform in zip(
            links, (_platform_of(link["purchaseOrderId"], link["platform"]) for link in links)
        )
    ):
        return "LINKED_1688"
    if "1688" in platforms:
        return "MISSING_ALIBABA_HEADER"
    if "OTHER" in platforms:
        return "NON_1688_PURCHASE"
    if "UNKNOWN" in platforms:
        return "UNKNOWN_PURCHASE_PLATFORM"
    if order["shipped_at"] is not None:
        return "MISSING_PURCHASE_LINK_SHIPPED"
    return "NO_PURCHASE_EVIDENCE_UNSHIPPED"


def procurement_coverage(
    session: Session,
    now: datetime,
    *,
    shop_pk: int | None = None,
    category: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict:
    session.connection(
        execution_options={
            "isolation_level": "REPEATABLE READ",
            "postgresql_readonly": True,
        }
    )
    rows = session.execute(text(_SQL), {"shop_pk": shop_pk}).mappings().all()
    grouped = {}
    for row in rows:
        order = grouped.setdefault(
            row["order_pk"],
            {
                "order_pk": row["order_pk"],
                "order_id": row["order_id"],
                "shop_pk": row["shop_pk"],
                "shop_id": row["shop_id"],
                "shop_name": row["shop_name"],
                "status": row["status"],
                "shipped_at": row["shipped_at"],
                "order_time": row["order_time"],
                "purchaseLinks": [],
            },
        )
        for source, id_key, platform_key, header_key in (
            ("raw", "raw_purchase_id", "raw_platform", "raw_header"),
            ("structured", "structured_purchase_id", "structured_platform", "structured_header"),
        ):
            purchase_id = row[id_key]
            if purchase_id is not None:
                order["purchaseLinks"].append(
                    {
                        "purchaseOrderId": purchase_id,
                        "platform": row[platform_key],
                        "headerExists": row[header_key],
                        "source": source,
                    }
                )
    orders = list(grouped.values())
    for order in orders:
        order["category"] = _classify(order)
    summary = Counter({name: 0 for name in PROCUREMENT_CATEGORIES})
    summary.update(order["category"] for order in orders)
    filtered = [order for order in orders if category is None or order["category"] == category]
    page = filtered[offset : offset + limit]
    return {
        "asOf": stamp(now),
        "summary": dict(summary),
        "total": len(filtered),
        "offset": offset,
        "limit": limit,
        "records": [
            {
                "orderId": order["order_id"],
                "shopId": order["shop_id"],
                "shopName": order["shop_name"],
                "status": order["status"],
                "shippedAt": stamp(order["shipped_at"]),
                "category": order["category"],
                "purchaseLinks": order["purchaseLinks"],
            }
            for order in page
        ],
    }
