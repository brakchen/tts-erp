"""驾驶舱金额/比率格式化、日期窗口与日序列/汇总的展示值构建（无数据库）。"""


from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta, tzinfo
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from tts_erp_v2.analytics.spu_profitability import (
    DailyRoi,
    daily_roi_ratios,
)

_MONEY_Q = Decimal("0.0001")


_RATE_Q = Decimal("0.00000001")


@dataclass(frozen=True, slots=True)
class _Window:
    start: date  # inclusive local date
    end: date  # inclusive local date
    zone: tzinfo
    zone_name: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def previous(self) -> _Window:
        end = self.start - timedelta(days=1)
        return _Window(
            start=end - timedelta(days=self.days - 1),
            end=end,
            zone=self.zone,
            zone_name=self.zone_name,
        )


def _money(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value.quantize(_MONEY_Q, rounding=ROUND_HALF_UP), "f")


def _roi_from_components(
    *,
    day: date,
    nc_prime_cny: Decimal,
    spend_cny: Decimal,
    cogs_kept_cny: Decimal,
    ad_gmv_cny: Decimal,
    ad_max_spend_cny: Decimal,
) -> DailyRoi:
    """One day's four ROI ratios from that day's summed components.

    The metric table stores the numerators and denominators, not the
    ratios: a ratio cannot be summed across shops, but its components
    can.  The reader sums them first and divides afterwards, using the
    same helper as the engine, so the two paths cannot drift apart.
    """
    (
        roi_real,
        roi_breakeven,
        ad_system_actual_roi,
        ad_system_breakeven_roi,
    ) = daily_roi_ratios(
        nc_prime_cny=nc_prime_cny,
        spend_cny=spend_cny,
        cogs_kept_cny=cogs_kept_cny,
        ad_gmv_cny=ad_gmv_cny,
        ad_max_spend_cny=ad_max_spend_cny,
    )
    return DailyRoi(
        day=day,
        roi_real=roi_real,
        roi_breakeven=roi_breakeven,
        ad_system_actual_roi=ad_system_actual_roi,
        ad_system_breakeven_roi=ad_system_breakeven_roi,
    )


def _roi_payload(roi: DailyRoi | None) -> dict[str, str | None]:
    """One day's four ROI ratios; a missing day means no sample.

    The engine owns the ratios; the cockpit only serializes them with the
    endpoint's money convention: four decimals, or ``null`` when the day has
    no ad spend or the denominator has no solution.
    """
    if roi is None:
        return {
            "roi_real": None,
            "roi_breakeven": None,
            "ad_system_actual_roi": None,
            "ad_system_breakeven_roi": None,
        }
    return {
        "roi_real": _money(roi.roi_real),
        "roi_breakeven": _money(roi.roi_breakeven),
        "ad_system_actual_roi": _money(roi.ad_system_actual_roi),
        "ad_system_breakeven_roi": _money(roi.ad_system_breakeven_roi),
    }


def _as_decimal(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value or 0))


def _daily_series(
    *,
    window: _Window,
    order_rows: list[dict[str, Any]],
    ad_rows: list[dict[str, Any]],
    profit_by_day: dict[date, Decimal | None],
    roi_by_day: dict[date, DailyRoi],
    usd_cny: Decimal,
    vnd_per_cny: Decimal,
) -> list[dict[str, Any]]:
    days = [window.start + timedelta(days=offset) for offset in range(window.days)]
    gmv_by_day: dict[date, Decimal] = {day: Decimal(0) for day in days}
    orders_by_day: dict[date, int] = {day: 0 for day in days}
    spend_by_day: dict[date, Decimal] = {day: Decimal(0) for day in days}
    for row in order_rows:
        day = row["report_day"]
        if day not in gmv_by_day:
            continue
        gmv_by_day[day] += _as_decimal(row["gmv_vnd"])
        orders_by_day[day] += int(row["order_count"] or 0)
    for row in ad_rows:
        day = row["report_day"]
        if day in spend_by_day:
            spend_by_day[day] += _as_decimal(row["spend_usd"])
    return [
        {
            "date": day.isoformat(),
            "gmv": _money(gmv_by_day[day] / vnd_per_cny),
            "order_count": orders_by_day[day],
            "ad_spend": _money(spend_by_day[day] * usd_cny),
            "net_profit": _money(profit_by_day.get(day, Decimal(0))),
            **_roi_payload(roi_by_day.get(day)),
        }
        for day in days
    ]


def _window_facts(
    order_rows: list[dict[str, Any]],
    ad_rows: list[dict[str, Any]],
    *,
    usd_cny: Decimal,
    vnd_per_cny: Decimal,
) -> dict[str, Any]:
    gmv_vnd = sum(
        (_as_decimal(row["gmv_vnd"]) for row in order_rows), Decimal(0)
    )
    spend_usd = sum(
        (_as_decimal(row["spend_usd"]) for row in ad_rows), Decimal(0)
    )
    return {
        "gmv": _money(gmv_vnd / vnd_per_cny),
        "order_count": sum(int(row["order_count"] or 0) for row in order_rows),
        "ad_spend": _money(spend_usd * usd_cny),
    }


def _shops_breakdown(
    *,
    shop_meta: list[dict[str, Any]],
    order_rows: list[dict[str, Any]],
    ad_rows: list[dict[str, Any]],
    usd_cny: Decimal,
    vnd_per_cny: Decimal,
) -> list[dict[str, Any]]:
    gmv_vnd: dict[int, Decimal] = defaultdict(Decimal)
    orders: dict[int, int] = defaultdict(int)
    spend_usd: dict[int, Decimal] = defaultdict(Decimal)
    for row in order_rows:
        key = int(row["shop_pk"])
        gmv_vnd[key] += _as_decimal(row["gmv_vnd"])
        orders[key] += int(row["order_count"] or 0)
    for row in ad_rows:
        spend_usd[int(row["shop_pk"])] += _as_decimal(row["spend_usd"])
    ranked: list[tuple[Decimal, int, dict[str, Any]]] = []
    for shop in shop_meta:
        key = int(shop["shop_pk"])
        if key not in gmv_vnd and key not in spend_usd:
            continue
        gmv_cny = gmv_vnd[key] / vnd_per_cny
        ranked.append(
            (
                gmv_cny,
                key,
                {
                    "shop_pk": key,
                    "shop_id": shop["shop_id"],
                    "account_name": shop["account_name"],
                    "shop_alias": shop["shop_alias"],
                    "region": shop["region"],
                    "gmv": _money(gmv_cny),
                    "order_count": orders[key],
                    "ad_spend": _money(spend_usd[key] * usd_cny),
                },
            )
        )
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in ranked]


def _totals_payload(totals: Any) -> dict[str, Any]:
    return {
        "gmv": _money(totals.gmv),
        "sales": _money(totals.sales),
        "net_revenue": _money(totals.net_revenue),
        "net_profit": _money(totals.net_profit),
        "ad_spend": _money(totals.spend),
        "roi_real": _money(totals.roi_real),
        "order_count": totals.order_count,
        "refund_rate": _money(totals.refund_rate),
        "spu_count": totals.row_count,
    }


def _top_spus_payload(
    rows: tuple[Any, ...], shop_pk_by_external: dict[str, int]
) -> list[dict[str, Any]]:
    return [
        {
            "spu_pk": row.spu_pk,
            "spu_id": row.spu_id,
            "title": row.title,
            "shop_pk": shop_pk_by_external.get(row.shop_id) if row.shop_id else None,
            "shop_id": row.shop_id,
            "shop_name": row.shop_name,
            "net_profit": _money(row.net_profit),
            "gmv": _money(row.gmv_sales),
            "ad_spend": _money(row.spend),
            "roi_real": _money(row.roi_real),
            "refund_rate": _money(row.refund_rate),
            "order_count": row.order_count,
        }
        for row in rows
    ]
