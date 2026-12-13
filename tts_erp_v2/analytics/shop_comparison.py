"""Shop-local windows and additive facts for the cockpit comparison matrix."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal
from typing import Literal

from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.forecast_audit.cohort import (
    ad_days,
    order_amounts,
    read_orders,
)
from tts_erp_v2.analytics.forecast_audit.quality import CurrentProfit, ForecastTotal
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    conversion_rates,
    daily_roi_ratios,
    read_shop_daily_profit_inputs_in_snapshot,
    reporting_timezone,
)
from tts_erp_v2.reporting.purchase_cost import DEFAULT_PURCHASE_UNIT_COST_CNY

Period = Literal["today", "yesterday", "week", "month", "all"]
ZERO = Decimal(0)
DAY = timedelta(days=1)


@dataclass(frozen=True)
class ComparisonWindow:
    start: date | None
    end: date | None

    @classmethod
    def for_shop(cls, period: Period, today: date) -> ComparisonWindow:
        if period == "all":
            return cls(None, None)
        days = {"today": 1, "yesterday": 1, "week": 7, "month": 30}[period]
        # 数据 T+1：滚动档（week/month）与「昨天」都截至昨天，今天尚未同步完整，
        # 不进本期；只有「今天」档位仍然看当天（截至当前）。
        end = today if period == "today" else today - DAY
        start = end - (days - 1) * DAY
        return cls(start, end)

    @classmethod
    def for_range(cls, start: date, end: date) -> ComparisonWindow:
        """An explicitly chosen range.

        The dates are absolute, so every shop uses the same calendar days
        instead of its own local "today".
        """
        return cls(start, end)

    def label(self) -> str:
        if self.start is None:
            return f"全部历史（截至 {self.end}）" if self.end else "全部历史"
        return f"{self.start} 至 {self.end}"


@dataclass
class Facts:
    gmv: Decimal = ZERO
    orders: int = 0
    ad_gmv: Decimal = ZERO
    ads: Decimal = ZERO
    contribution: Decimal = ZERO
    procurement: Decimal = ZERO
    cancelled_full_loss_cost: Decimal = ZERO
    default_price_lines: int = 0
    missing_quantities: int = 0
    missing_sales: int = 0
    unlinked_lines: int = 0
    missing_revenue: bool = False
    missing_loss_quantities: int = 0
    forecast: ForecastTotal = field(default_factory=ForecastTotal)

    def add(self, other: Facts) -> None:
        self.gmv += other.gmv
        self.orders += other.orders
        self.ad_gmv += other.ad_gmv
        self.ads += other.ads
        self.contribution += other.contribution
        self.procurement += other.procurement
        self.cancelled_full_loss_cost += other.cancelled_full_loss_cost
        self.default_price_lines += other.default_price_lines
        self.missing_quantities += other.missing_quantities
        self.missing_sales += other.missing_sales
        self.unlinked_lines += other.unlinked_lines
        self.missing_revenue |= other.missing_revenue
        self.missing_loss_quantities += other.missing_loss_quantities
        self.forecast.add(other.forecast)

    @property
    def missing_prices(self) -> int:
        return self.default_price_lines + self.missing_quantities

    @property
    def has_revenue_inputs(self) -> bool:
        return not self.missing_revenue

    @property
    def revenue(self) -> Decimal:
        return self.contribution + self.procurement + self.cancelled_full_loss_cost

    @property
    def cost(self) -> Decimal | None:
        if self.missing_quantities or self.missing_loss_quantities:
            return None
        return self.procurement + self.cancelled_full_loss_cost + self.ads

    @property
    def net_profit(self) -> Decimal | None:
        if self.cost is None or not self.has_revenue_inputs:
            return None
        return self.contribution - self.ads

    @property
    def forecast_profit(self) -> Decimal | None:
        # Both the model and confirmed results already include the cost of goods.
        return self.forecast.profit(self.ads)

    def values(self) -> dict[str, str | None]:
        cost = self.cost
        _, _, roi, breakeven = daily_roi_ratios(
            nc_prime_cny=ZERO,
            spend_cny=self.ads,
            cogs_kept_cny=ZERO,
            ad_gmv_cny=self.ad_gmv,
            ad_max_spend_cny=self.contribution,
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
            "forecast": self.forecast_profit,
        }
        return {k: str(v) if v is not None else None for k, v in values.items()}


@dataclass
class ShopPeriod:
    shop_pk: int
    name: str
    window: ComparisonWindow
    daily: dict[date, Facts]
    current: Facts
    # 本期最后一天是否不早于该店当地「今天」：此时本期只到当前时刻，
    # 不是完整自然日，rangeLabel 需要说明。
    includes_today: bool = False


def sum_facts(items: list[Facts]) -> Facts:
    result = Facts()
    for item in items:
        result.add(item)
    return result


def _series(
    start: date | None, end: date | None, daily: dict[date, Facts]
) -> list[dict]:
    if start is None or end is None:
        return []
    days = (start + offset * DAY for offset in range((end - start).days + 1))
    series = []
    for day in days:
        facts = daily.get(day, Facts())
        series.append({
            "date": day.isoformat(),
            "values": facts.values(),
            "forecast_quality": facts.forecast.quality(),
        })
    return series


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
    total = ShopPeriod(
        0,
        "全部店铺",
        first,
        {day: sum_facts(parts) for day, parts in daily_parts.items()},
        sum_facts([s.current for s in shops]),
    )
    rows = []
    for shop in [total, *shops]:
        w = shop.window
        rows.append(
            {
                "shopPk": shop.shop_pk or None,
                "name": shop.name,
                "current": shop.current.values(),
                "forecast_quality": shop.current.forecast.quality(),
                "missingPrices": shop.current.missing_prices,
                "defaultPriceLines": shop.current.default_price_lines,
                "missingSales": shop.current.missing_sales,
                "unlinkedLines": shop.current.unlinked_lines,
                "missingLossQuantities": shop.current.missing_loss_quantities,
                "days": _series(
                    w.start or min(shop.daily, default=None),
                    w.end or max(shop.daily, default=None),
                    shop.daily,
                ),
            }
        )
    label = (
        first.label() if all(s.window == first for s in shops) else "按各店当地日期对齐"
    )
    return {"rows": rows, "rangeLabel": label, "defaultPurchaseUnitCost": default_price}


def _record_order(
    bucket: Facts,
    row: RowMapping,
    current: CurrentProfit | None,
    *,
    fallback_revenue: Decimal,
    cancelled_loss: bool,
) -> None:
    """Book exactly one pre-ad contribution, even for multi-product returns."""
    if row["status"] == "CANCELLED":
        # Cancelled orders never inflate sales. A loss may still have a
        # negative payout (freight) or a positive lost-package adjustment.
        if current is not None:
            bucket.contribution += current.contribution
            bucket.cancelled_full_loss_cost += current.cost
        elif cancelled_loss:
            bucket.contribution -= row["procurement"]
            bucket.cancelled_full_loss_cost += row["procurement"]
            bucket.missing_loss_quantities += row["missing_quantities"]
        return

    bucket.orders += 1
    bucket.gmv += row["gmv_vnd"]
    bucket.missing_sales += row["missing_sales"]
    bucket.unlinked_lines += row["unlinked_lines"]
    if current is None or current.default_cost:
        bucket.default_price_lines += row["default_price_lines"]
    if current is not None:
        bucket.contribution += current.contribution
        bucket.procurement += current.cost
    else:
        bucket.contribution += fallback_revenue - row["procurement"]
        bucket.procurement += row["procurement"]
        bucket.missing_quantities += row["missing_quantities"]
        bucket.missing_revenue |= bool(row["missing_sales"] or row["unlinked_lines"])


def read_shop_days(
    session: Session,
    shop: dict,
    *,
    start: date | None,
    end: date | None,
    zone: tzinfo,
    now: datetime,
    rates: tuple[Decimal, Decimal],
    include_forecast: bool = True,
    forecast_start: date | None = None,
) -> dict[date | None, Facts]:
    """Read the shop's sales, costs and advertising once for both cockpit panels."""
    usd_cny, vnd_per_cny = rates
    pk = int(shop["shop_pk"])
    days: dict[date | None, Facts] = defaultdict(Facts)
    orders = read_orders(session, shop_pk=pk, start=start, end=end, zone=zone)
    for row in ad_days(session, seller=shop["shop_id"], start=start, end=end):
        bucket = days[row["day"]]
        bucket.ads = Decimal(row["spend"] or 0) * usd_cny
        bucket.ad_gmv = Decimal(row["gmv"] or 0) * usd_cny
    profit_inputs = read_shop_daily_profit_inputs_in_snapshot(
        session,
        scope=ProfitScope(pk, start, end),
        calculated_at=now,
        vnd_per_cny=vnd_per_cny,
        reporting_tz=zone,
    )
    # The display window limits forecast coverage only. Previous periods
    # and shops without a forecast still use the same settlement evidence.
    losses = {key for item in profit_inputs.values() for key in item.cancelled_loss_orders}
    amounts = order_amounts(
        session, shop_pk=pk, now=now, orders=orders, losses=losses, vnd_per_cny=vnd_per_cny,
    )
    for row in orders:
        day, key = row["day"], row["id"]
        inputs = profit_inputs.get(day)
        value = amounts[key]
        _record_order(
            days[day], row, value.current,
            fallback_revenue=inputs.revenue_by_order.get(key, ZERO) if inputs else ZERO,
            cancelled_loss=key in losses,
        )
        if include_forecast and (forecast_start is None or (day and day >= forecast_start)):
            days[day].forecast.record(value)
    for bucket in days.values():
        bucket.gmv /= vnd_per_cny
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
        session, shop, start=window.start, end=window.end,
        zone=zone, now=now, rates=rates,
    )

    current = window_totals(days, window.start, window.end)
    return ShopPeriod(
        pk,
        shop["shop_alias"] or shop["account_name"],
        window,
        {d: v for d, v in days.items() if d is not None},
        current,
        window.end is not None and window.end >= today,
    )


def comparison_number(shop: dict) -> int | None:
    """The comparison table and its all-shop forecast use the same aliases."""
    name = (shop["shop_alias"] or shop["account_name"] or "").strip()
    match = re.match(r"^([3-8])\s*(?:号\s*)?店", name)
    return int(match[1]) if match and shop.get("platform", "tiktok") == "tiktok" else None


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
    window. The all-history preset can also supply a common upper bound.
    """
    # Store numbers are business aliases, never internal primary keys.
    selected = []
    for shop in shops:
        number = comparison_number(shop)
        if number is not None:
            selected.append((number, int(shop["shop_pk"]), shop))
    if not selected:
        return matrix([])
    rates = conversion_rates(session)
    window = (
        ComparisonWindow(start_date, end_date)
        if end_date is not None
        else None
    )
    periods = [
        _read_shop(session, shop, period, now, rates, window=window)
        for _, _, shop in sorted(selected)
    ]
    result = matrix(periods)
    # 只有本期最后一天不早于今天时才需要这句说明：预设里只剩「今天」，
    # 自选区间与滚动档（截至昨天）都是完整自然日。
    if periods and all(item.includes_today for item in periods):
        result["rangeLabel"] += " · 本期含今日截至当前"
    return result
