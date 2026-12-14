"""Attribute the cockpit's order contributions before catalog filtering or paging."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.forecast_audit.cohort import (
    ad_days,
    order_amounts,
    read_orders,
)
from tts_erp_v2.analytics.forecast_audit.quality import ForecastTotal, Valuation
from tts_erp_v2.commerce.shop_access import authorized_shop_clause

from ._calendar import REPORTING_TIMEZONE
from ._context import _window_dates
from ._daily import daily_projection_params
from ._sql import _SQL_SHOP_DAILY_FULL_LOSS

ZERO = Decimal(0)

_SHOPS = text(f"""
    SELECT s.id, s.shop_id FROM commerce.shops s
    WHERE {authorized_shop_clause("s")} AND s.platform = 'tiktok'
      AND (CAST(:shop_pk AS bigint) IS NULL OR s.id = :shop_pk)
    ORDER BY s.id
""")


def _allocate(
    order: RowMapping, amount: Decimal | None
) -> dict[int | None, Decimal | None]:
    """Split one order, retaining unknown products in the denominator."""
    keys = order["product_pks"]
    if len(set(keys)) == 1:
        return {keys[0]: amount}
    if amount is None or amount == 0:
        return dict.fromkeys(keys, amount)
    weights = order["amounts"]
    if any(w is None or w < 0 for w in weights) or not sum(weights):
        weights = order["quantities"]
    if any(w is None or w < 0 for w in weights) or not sum(weights):
        return dict.fromkeys(keys)

    by_product: dict[int | None, Decimal] = defaultdict(Decimal)
    for pk, weight in zip(keys, weights, strict=True):
        by_product[pk] += weight
    total = sum(by_product.values())
    # Give any decimal remainder to the largest share, never to a free item.
    largest = max(by_product, key=by_product.get)
    parts = {
        pk: amount * weight / total
        for pk, weight in by_product.items()
        if pk != largest
    }
    parts[largest] = amount - sum(parts.values())
    return parts


def order_groups(session, shop_pk, start, end):
    for pk, seller in session.execute(_SHOPS, {"shop_pk": shop_pk}):
        orders = read_orders(
            session,
            shop_pk=pk,
            start=start,
            end=end,
            zone=REPORTING_TIMEZONE,
            products=True,
        )
        yield pk, seller, orders


def read_model_profit(
    session: Session,
    *,
    shop_pk: int | None,
    catalog: list[dict],
    groups=None,
    start: date | None,
    end: date | None,
    now: datetime,
    usd_cny: Decimal,
    vnd_per_cny: Decimal,
) -> tuple[dict[int, ForecastTotal], ForecastTotal, Decimal]:
    """Return SPU contributions, whole-shop contributions and shop spend.

    The table already has product spend. The summary uses all shop ads and
    orders, even if their product has not been imported into the catalog yet.
    """
    products: dict[int, set[int]] = defaultdict(set)
    for item in catalog:
        products[int(item["shop_pk"])].add(int(item["spu_pk"]))
    totals: dict[int, ForecastTotal] = defaultdict(ForecastTotal)
    overall = ForecastTotal()
    spend = ZERO
    ws, we = _window_dates(start, end, REPORTING_TIMEZONE)
    if groups is None:
        groups = order_groups(session, shop_pk, start, end)
    for pk, seller, orders in groups:
        losses: set[int] = set()
        if products[pk] and any(o["status"] == "CANCELLED" for o in orders):
            params = daily_projection_params(
                selected_pks=sorted(products[pk]),
                reporting_tz=REPORTING_TIMEZONE,
                ws_dt=ws,
                we_dt=we,
                body_ws_dt=ws,
                body_we_dt=we,
                calculated_at=now,
            )
            params["resolved_shop_pk"] = pk
            for row in session.execute(_SQL_SHOP_DAILY_FULL_LOSS, params):
                losses.update(row.cancelled_loss_orders or ())
        amounts = order_amounts(
            session,
            shop_pk=pk,
            now=now,
            orders=orders,
            losses=losses,
            vnd_per_cny=vnd_per_cny,
        )
        for order in orders:
            value = amounts[order["id"]]
            overall.record(value)
            # Allocate the cost embedded in this valuation using the same
            # weights as contribution. Current catalog costs can differ.
            costs = _allocate(order, value.cost)
            for product, share in _allocate(order, value.amount).items():
                if product is None or product not in products[pk]:
                    continue
                totals[product].record(Valuation(share, value.estimated, costs[product]))
        for ad in ad_days(session, seller=seller, start=start, end=end):
            spend += ad["spend"] * usd_cny
    return totals, overall, spend
