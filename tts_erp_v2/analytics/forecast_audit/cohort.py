"""Shared order population and valuation inputs for cockpit and SPU profits."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta, tzinfo
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from tts_erp_v2.analytics._shop_sales_lines import SHOP_PRODUCT_JOINS, SHOP_PRODUCT_PK
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES
from tts_erp_v2.reporting.purchase_cost import (
    DEFAULT_PURCHASE_UNIT_COST_CNY,
    purchase_price_on,
)

from .operating import contributions
from .quality import Valuation

DAY = timedelta(days=1)

# Same CNY/positive rule as cny_positive_prices_query, applied in the LEFT JOIN's
# ON clause so a cost row without one never removes the order line itself.
_PURCHASE_PRICE_ON = purchase_price_on(SHOP_PRODUCT_PK, cny_positive=True)

# Use order-line snapshots when the product sync arrived later than the order.
# Prefer the parent product's maintained price, with a per-unit default.
_ORDER_QUERY = f"""
WITH cohort AS (
    SELECT id, status, (coalesce(order_time, paid_at) AT TIME ZONE :zone)::date AS day
    FROM commerce.sales_orders
    WHERE shop_pk = :shop_pk AND (status = ANY(CAST(:statuses AS text[])) OR status = 'CANCELLED')
      AND (CAST(:start AS timestamptz) IS NULL OR coalesce(order_time, paid_at) >= :start)
      AND (CAST(:stop AS timestamptz) IS NULL OR coalesce(order_time, paid_at) < :stop)
)
SELECT o.id, o.day, o.status, {{line_fields}}
       coalesce(sum(l.quantity * l.unit_price), 0) AS gmv_vnd,
       bool_and(l.currency IS NOT DISTINCT FROM 'VND') AS all_vnd,
       coalesce(sum(l.quantity * coalesce(m.unit_cost, :default_unit_cost)), 0) AS procurement,
       count(*) FILTER (WHERE l.quantity <> 0 AND m.unit_cost IS NULL) AS default_price_lines,
       count(*) FILTER (WHERE l.quantity IS NULL) AS missing_quantities,
       count(*) FILTER (WHERE l.quantity IS NULL OR l.unit_price IS NULL) AS missing_sales,
       count(l.id) FILTER (WHERE {SHOP_PRODUCT_PK} IS NULL) AS unlinked_lines
FROM cohort o LEFT JOIN commerce.sales_order_lines l ON l.order_pk = o.id
{SHOP_PRODUCT_JOINS}
LEFT JOIN procurement.manual_product_costs m ON {_PURCHASE_PRICE_ON}
GROUP BY o.id, o.day, o.status
"""
_ORDER_DAYS = text(_ORDER_QUERY.format(line_fields=""))
_ORDER_PRODUCTS = text(
    _ORDER_QUERY.format(
        line_fields=f"""
       array_agg({SHOP_PRODUCT_PK} ORDER BY l.id) AS product_pks,
       array_agg(l.quantity ORDER BY l.id) AS quantities,
       array_agg(l.quantity * l.unit_price ORDER BY l.id) AS amounts,
"""
    )
)

# plugin.ad_today 已退役（2026-12-12 chore/retire-ad-today）：广告事实只读 ad_daily。
_AD_DAYS = text("""
SELECT day, coalesce(sum(mixed_real_cost), 0) AS spend,
       coalesce(sum(onsite_roi2_shopping_value), 0) AS gmv
FROM plugin.ad_daily
WHERE seller_id = :seller AND endpoint = '/oec_ads/shopping/v1/oec/stat/post_product_list'
  AND (CAST(:start AS date) IS NULL OR day >= CAST(:start AS date))
  AND (CAST(:end AS date) IS NULL OR day <= CAST(:end AS date))
GROUP BY day
""")


def read_orders(
    session: Session,
    *,
    shop_pk: int,
    start: date | None,
    end: date | None,
    zone: tzinfo,
    products: bool = False,
) -> Sequence[RowMapping]:
    params = {
        "shop_pk": shop_pk,
        "resolved_shop_pk": shop_pk,
        "zone": str(zone),
        "statuses": list(PAID_SALES_ORDER_STATUSES),
        "default_unit_cost": DEFAULT_PURCHASE_UNIT_COST_CNY,
        "start": datetime.combine(start, time.min, zone) if start else None,
        "stop": datetime.combine(end + DAY, time.min, zone) if end else None,
    }
    return (
        session.execute(_ORDER_PRODUCTS if products else _ORDER_DAYS, params)
        .mappings()
        .all()
    )


def ad_days(session: Session, *, seller: str, start: date | None, end: date | None):
    return session.execute(
        _AD_DAYS, {"seller": seller, "start": start, "end": end}
    ).mappings()


def order_amounts(
    session: Session,
    *,
    shop_pk: int,
    now: datetime,
    orders: Sequence[RowMapping],
    losses: set[int],
    vnd_per_cny: Decimal,
) -> dict[int, Valuation]:
    """Obtain each order's contribution once, before any product allocation."""
    return contributions(
        session,
        shop_pk=shop_pk,
        now=now,
        # Missing product links limit attribution, not the shop's known cash.
        # Procurement already applies the per-unit default to those lines.
        costs={
            r["id"]: None if r["missing_quantities"] else r["procurement"]
            for r in orders
        },
        default_costs={r["id"] for r in orders if r["default_price_lines"]},
        sales={
            r["id"]: r["gmv_vnd"]
            for r in orders
            if not r["missing_sales"] and r["all_vnd"]
        },
        cancelled={r["id"] for r in orders if r["status"] == "CANCELLED"},
        losses=losses,
        vnd_per_cny=vnd_per_cny,
    )
