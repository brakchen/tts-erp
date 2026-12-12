"""Shop-local windows and additive facts for the cockpit comparison matrix."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from decimal import Decimal
from typing import Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics._shop_sales_lines import SHOP_PRODUCT_JOINS, SHOP_PRODUCT_PK
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    RowView,
    conversion_rates,
    daily_roi_ratios,
    read_overview_in_snapshot,
    read_shop_daily_profit_inputs_in_snapshot,
    reporting_timezone,
)
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES
from tts_erp_v2.reporting.purchase_cost import DEFAULT_PURCHASE_UNIT_COST_CNY

Period = Literal["today", "yesterday", "week", "month", "all"]
ZERO = Decimal(0)
DAY = timedelta(days=1)


@dataclass(frozen=True)
class ComparisonWindow:
    start: date | None
    end: date | None
    previous_start: date | None
    previous_end: date | None

    @classmethod
    def for_shop(cls, period: Period, today: date) -> ComparisonWindow:
        if period == "all":
            return cls(None, None, None, None)
        days = {"today": 1, "yesterday": 1, "week": 7, "month": 30}[period]
        end = today - DAY if period == "yesterday" else today
        start = end - (days - 1) * DAY
        return cls(start, end, start - days * DAY, start - DAY)

    @classmethod
    def for_range(cls, start: date, end: date) -> ComparisonWindow:
        """An explicitly chosen range; the previous window is the adjacent one.

        The comparison keeps the same shape as the presets: the previous
        window has the same length and ends the day before ``start``.  The
        dates are absolute, so every shop uses the same calendar days instead
        of its own local "today".
        """
        days = (end - start).days + 1
        return cls(start, end, start - days * DAY, start - DAY)

    def label(self) -> str:
        if self.start is None:
            return "全部历史"
        return f"{self.start} 至 {self.end} 对比 {self.previous_start} 至 {self.previous_end}"


@dataclass
class Facts:
    gmv: Decimal = ZERO
    orders: int = 0
    ad_gmv: Decimal = ZERO
    ads: Decimal = ZERO
    revenue: Decimal = ZERO
    procurement: Decimal = ZERO
    cancelled_full_loss_cost: Decimal = ZERO
    default_price_lines: int = 0
    missing_quantities: int = 0
    missing_sales: int = 0
    unlinked_lines: int = 0
    missing_loss_quantities: int = 0
    projected_revenue: Decimal | None = None

    def add(self, other: Facts) -> None:
        self.gmv += other.gmv
        self.orders += other.orders
        self.ad_gmv += other.ad_gmv
        self.ads += other.ads
        self.revenue += other.revenue
        self.procurement += other.procurement
        self.cancelled_full_loss_cost += other.cancelled_full_loss_cost
        self.default_price_lines += other.default_price_lines
        self.missing_quantities += other.missing_quantities
        self.missing_sales += other.missing_sales
        self.unlinked_lines += other.unlinked_lines
        self.missing_loss_quantities += other.missing_loss_quantities

    @property
    def missing_prices(self) -> int:
        return self.default_price_lines + self.missing_quantities

    @property
    def has_revenue_inputs(self) -> bool:
        return self.missing_sales == 0 and self.unlinked_lines == 0

    @property
    def cost(self) -> Decimal | None:
        if self.missing_quantities or self.missing_loss_quantities:
            return None
        return self.procurement + self.cancelled_full_loss_cost + self.ads

    @property
    def net_profit(self) -> Decimal | None:
        cost = self.cost
        return self.revenue - cost if cost is not None and self.has_revenue_inputs else None

    def values(self) -> dict[str, str | None]:
        cost = self.cost
        _, _, roi, breakeven = daily_roi_ratios(
            nc_prime_cny=ZERO,
            spend_cny=self.ads,
            cogs_kept_cny=ZERO,
            ad_gmv_cny=self.ad_gmv,
            ad_max_spend_cny=self.revenue - self.procurement - self.cancelled_full_loss_cost,
        )
        values = {
            "gmv": self.gmv if self.missing_sales == 0 else None,
            "orders": self.orders,
            "ads": self.ads,
            "adRoi": roi,
            "breakeven": breakeven if cost is not None and self.has_revenue_inputs else None,
            "procurement": self.procurement if self.missing_quantities == 0 else None,
            "cost": cost,
            "profit": self.net_profit,
            "forecast": self.projected_revenue - cost
            if cost is not None and self.has_revenue_inputs and self.projected_revenue is not None
            else None,
        }
        return {k: str(v) if v is not None else None for k, v in values.items()}


@dataclass
class ShopPeriod:
    shop_pk: int
    name: str
    window: ComparisonWindow
    daily: dict[date, Facts]
    current: Facts
    previous: Facts | None
    # 本期最后一天是否不早于该店当地「今天」：此时本期只到当前时刻，
    # 与完整自然日的上期并不可比，rangeLabel 需要说明。
    includes_today: bool = False


def sum_facts(items: list[Facts]) -> Facts:
    result = Facts()
    for item in items:
        result.add(item)
    if items and all(item.projected_revenue is not None for item in items):
        result.projected_revenue = sum(
            (
                item.projected_revenue
                for item in items
                if item.projected_revenue is not None
            ),
            ZERO,
        )
    return result


def _series(
    start: date | None, end: date | None, daily: dict[date, Facts]
) -> list[dict]:
    if start is None or end is None:
        return []
    days = (start + offset * DAY for offset in range((end - start).days + 1))
    return [
        {"date": day.isoformat(), "values": daily.get(day, Facts(projected_revenue=ZERO)).values()}
        for day in days
    ]


def matrix(shops: list[ShopPeriod]) -> dict:
    default_price = str(DEFAULT_PURCHASE_UNIT_COST_CNY)
    if not shops:
        return {"rows": [], "rangeLabel": "按店铺当地日历", "defaultPurchaseUnitCost": default_price}
    # Align bounded periods by relative day even if local dates differ across shops.
    first = shops[0].window
    daily_parts: dict[date, list[Facts]] = defaultdict(list)
    for shop in shops:
        shift = (
            first.end - shop.window.end
            if first.end is not None and shop.window.end is not None
            else timedelta()
        )
        for day, facts in shop.daily.items():
            daily_parts[day + shift].append(facts)
    previous = [shop.previous for shop in shops if shop.previous is not None]
    total = ShopPeriod(
        0,
        "全部店铺",
        first,
        {day: sum_facts(parts) for day, parts in daily_parts.items()},
        sum_facts([s.current for s in shops]),
        sum_facts(previous) if previous else None,
    )
    rows = []
    for shop in [total, *shops]:
        w = shop.window
        rows.append(
            {
                "shopPk": shop.shop_pk or None,
                "name": shop.name,
                "current": shop.current.values(),
                "previous": shop.previous.values() if shop.previous else None,
                "missingPrices": shop.current.missing_prices,
                "previousMissingPrices": shop.previous.missing_prices if shop.previous else None,
                "defaultPriceLines": shop.current.default_price_lines,
                "previousDefaultPriceLines": shop.previous.default_price_lines if shop.previous else None,
                "missingSales": shop.current.missing_sales,
                "previousMissingSales": shop.previous.missing_sales if shop.previous else None,
                "unlinkedLines": shop.current.unlinked_lines,
                "previousUnlinkedLines": shop.previous.unlinked_lines if shop.previous else None,
                "missingLossQuantities": shop.current.missing_loss_quantities,
                "previousMissingLossQuantities": shop.previous.missing_loss_quantities if shop.previous else None,
                "days": _series(
                    w.start or min(shop.daily, default=None),
                    w.end or max(shop.daily, default=None),
                    shop.daily,
                ),
                "previousDays": _series(w.previous_start, w.previous_end, shop.daily),
            }
        )
    label = (
        first.label() if all(s.window == first for s in shops) else "按各店当地日期对齐"
    )
    return {"rows": rows, "rangeLabel": label, "defaultPurchaseUnitCost": default_price}


# Use order-line snapshots when the product sync arrived later than the order.
# Prefer the parent product's maintained price, with a per-unit default.
_ORDER_DAYS = text(f"""
WITH paid AS (
    SELECT id, (coalesce(order_time, paid_at) AT TIME ZONE :zone)::date AS day
    FROM commerce.sales_orders
    WHERE shop_pk = :shop_pk AND status = ANY(CAST(:statuses AS text[]))
      AND (CAST(:start AS timestamptz) IS NULL OR coalesce(order_time, paid_at) >= :start)
      AND (CAST(:stop AS timestamptz) IS NULL OR coalesce(order_time, paid_at) < :stop)
)
SELECT o.day, count(DISTINCT o.id) AS orders,
       coalesce(sum(l.quantity * l.unit_price), 0) AS gmv_vnd,
       coalesce(sum(l.quantity * coalesce(m.unit_cost, :default_unit_cost)), 0) AS procurement,
       count(*) FILTER (WHERE l.quantity <> 0 AND m.unit_cost IS NULL) AS default_price_lines,
       count(*) FILTER (WHERE l.quantity IS NULL) AS missing_quantities,
       count(*) FILTER (WHERE l.quantity IS NULL OR l.unit_price IS NULL) AS missing_sales,
       count(l.id) FILTER (WHERE {SHOP_PRODUCT_PK} IS NULL) AS unlinked_lines
FROM paid o LEFT JOIN commerce.sales_order_lines l ON l.order_pk = o.id
{SHOP_PRODUCT_JOINS}
LEFT JOIN procurement.manual_product_costs m ON m.spu_pk = {SHOP_PRODUCT_PK}
    AND m.valid_to IS NULL AND m.currency = 'CNY' AND m.unit_cost > 0
GROUP BY o.day
""")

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


def read_shop_days(
    session: Session,
    shop: dict,
    *,
    start: date | None,
    end: date | None,
    zone: tzinfo,
    now: datetime,
    rates: tuple[Decimal, Decimal],
    include_projection: bool = False,
) -> dict[date | None, Facts]:
    """Read the shop's sales, costs and advertising once for both cockpit panels."""
    usd_cny, vnd_per_cny = rates
    pk = int(shop["shop_pk"])
    days: dict[date | None, Facts] = defaultdict(Facts)
    params = {
        "shop_pk": pk,
        "resolved_shop_pk": pk,
        "zone": str(zone),
        "statuses": list(PAID_SALES_ORDER_STATUSES),
        "default_unit_cost": DEFAULT_PURCHASE_UNIT_COST_CNY,
        "start": datetime.combine(start, time.min, zone) if start else None,
        "stop": datetime.combine(end + DAY, time.min, zone) if end else None,
    }
    for row in session.execute(_ORDER_DAYS, params).mappings():
        bucket = days[row["day"]]
        bucket.orders = row["orders"]
        bucket.gmv = row["gmv_vnd"] / vnd_per_cny
        bucket.procurement = row["procurement"]
        bucket.default_price_lines = row["default_price_lines"]
        bucket.missing_quantities = row["missing_quantities"]
        bucket.missing_sales = row["missing_sales"]
        bucket.unlinked_lines = row["unlinked_lines"]
    for row in session.execute(
        _AD_DAYS, {"seller": shop["shop_id"], "start": start, "end": end}
    ).mappings():
        bucket = days[row["day"]]
        bucket.ads = Decimal(row["spend"] or 0) * usd_cny
        bucket.ad_gmv = Decimal(row["gmv"] or 0) * usd_cny
    profit_inputs = read_shop_daily_profit_inputs_in_snapshot(
        session,
        scope=ProfitScope(pk, start, end),
        calculated_at=now,
        vnd_per_cny=vnd_per_cny,
        reporting_tz=zone,
        include_projection=include_projection,
    )
    for day, inputs in profit_inputs.items():
        days[day].revenue = inputs.net_revenue
        days[day].cancelled_full_loss_cost = inputs.cancelled_full_loss_cost
        days[day].missing_loss_quantities = inputs.missing_loss_quantities
        days[day].projected_revenue = inputs.projected_net_revenue
    if include_projection:
        for day, bucket in days.items():
            if day not in profit_inputs:
                # Advertising-only dates have no forecast target cohort.
                bucket.projected_revenue = bucket.revenue
    return dict(days)


def window_totals(
    days: dict[date | None, Facts], start: date | None, end: date | None,
) -> Facts:
    return sum_facts([
        item
        for day, item in days.items()
        if (start is None and end is None)
        or (day is not None and (start is None or day >= start) and (end is None or day <= end))
    ])


def _read_shop(
    session: Session,
    shop: dict,
    period: Period,
    now: datetime,
    rates: tuple[Decimal, Decimal],
    *,
    window: ComparisonWindow | None = None,
) -> ShopPeriod:
    pk = int(shop["shop_pk"])
    zone = reporting_timezone(session, shop_pk=pk)
    today = now.astimezone(zone).date()
    if window is None:
        window = ComparisonWindow.for_shop(period, today)
    days = read_shop_days(
        session, shop, start=window.previous_start, end=window.end,
        zone=zone, now=now, rates=rates, include_projection=True,
    )

    def totals(lo: date | None, hi: date | None) -> Facts:
        total = window_totals(days, lo, hi)
        if total.has_revenue_inputs and total.cost is not None:
            if total.orders == 0:
                total.projected_revenue = total.revenue
            else:
                engine = read_overview_in_snapshot(
                    session,
                    scope=ProfitScope(pk, lo, hi),
                    view=RowView(limit=1),
                    calculated_at=now,
                    manual_costs_only=True,
                    resolve_shop_lines=True,
                )
                total.projected_revenue = engine.totals.projected_net_revenue
        return total

    current = totals(window.start, window.end)
    previous = (
        totals(window.previous_start, window.previous_end)
        if window.previous_end
        else None
    )
    return ShopPeriod(
        pk,
        shop["shop_alias"] or shop["account_name"],
        window,
        {d: v for d, v in days.items() if d is not None},
        current,
        previous,
        window.end is not None and window.end >= today,
    )


def read_matrix(
    session: Session,
    shops: list[dict],
    period: Period,
    now: datetime,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict:
    """One comparison matrix.

    ``start_date`` / ``end_date`` replace ``period`` with an explicitly chosen
    window (both must be given together; the caller validates them).  Every shop
    then uses the same absolute calendar days, and the previous window is the
    adjacent window of the same length.
    """
    # Store numbers are business aliases, never internal primary keys.
    selected = []
    for shop in shops:
        name = (shop["shop_alias"] or shop["account_name"] or "").strip()
        match = re.match(r"^([3-8])\s*(?:号\s*)?店", name)
        if match:
            selected.append((int(match[1]), int(shop["shop_pk"]), shop))
    if not selected:
        return matrix([])
    rates = conversion_rates(session)
    window = (
        ComparisonWindow.for_range(start_date, end_date)
        if start_date is not None and end_date is not None
        else None
    )
    periods = [
        _read_shop(session, shop, period, now, rates, window=window)
        for _, _, shop in sorted(selected)
    ]
    result = matrix(periods)
    if window is not None:
        # 自选窗口只有落在今天及以后才需要这句说明；纯历史窗口两端都是完整自然日。
        if periods and all(item.includes_today for item in periods):
            result["rangeLabel"] += " · 本期含今日截至当前，上期为完整自然日"
    elif period in {"today", "week", "month"}:
        result["rangeLabel"] += " · 本期含今日截至当前，上期为完整自然日"
    return result
