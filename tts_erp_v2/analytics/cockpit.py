"""经营驾驶舱 aggregate read model (``GET /v2/bi/cockpit``).

One read-only endpoint feeds the cockpit page:

* window totals and the top-profit SPUs come from the canonical SPU
  profitability engine (``read_overview``), so the numbers reconcile with
  ``/v2/analytics/spu-roi`` for the same shop and window;
* the daily series and the previous-window comparison come from one facts
  query over ``commerce.sales_orders`` / ``commerce.sales_order_lines`` plus
  ``plugin.ad_daily``, converted with the same FX snapshot the engine uses;
* every daily point carries the four daily ROI ratios, read by the engine in
  the same daily read as the daily net profit.

No new calculation is introduced: GMV is ``quantity * unit_price`` on paid
orders, ad spend is ``mixed_real_cost`` of the product-level ad endpoint, and
net profit / ROI stay owned by the profitability engine.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import (
    DailyRoi,
    FxRateUnavailable,
    ProfitScope,
    ReportingTimezoneUnavailable,
    RowView,
    SortDirection,
    SortField,
    consistent_read_snapshot,
    conversion_rates,
    read_daily_profit_and_roi_in_snapshot,
    read_overview,
    reporting_timezone,
)
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2._common import error_response, request_id
from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES

log = logging.getLogger("tts_erp_v2.analytics.cockpit")

router = APIRouter(prefix="/v2/bi", tags=["bi"])

# Same product-level endpoint the profitability engine reads; campaign change
# logs must not be summed into spend or it double-counts.
_AD_DAILY_ENDPOINT = "/oec_ads/shopping/v1/oec/stat/post_product_list"
_MONEY_Q = Decimal("0.0001")
_RATE_Q = Decimal("0.00000001")
_TOP_SPU_LIMIT = 10

_ORDERS_SQL = """
WITH paid_orders AS (
    SELECT so.id AS order_pk,
           so.shop_pk,
           (coalesce(so.order_time, so.paid_at) AT TIME ZONE :tz)::date AS report_day
    FROM commerce.sales_orders so
    JOIN commerce.shops s ON s.id = so.shop_pk
    WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
      {window_filter}
      AND {authorized}
      {shop_filter}
),
order_gmv AS (
    SELECT sl.order_pk, sum(sl.quantity * sl.unit_price) AS gmv_vnd
    FROM commerce.sales_order_lines sl
    JOIN paid_orders paid ON paid.order_pk = sl.order_pk
    GROUP BY sl.order_pk
)
SELECT paid.shop_pk,
       paid.report_day,
       count(DISTINCT paid.order_pk) AS order_count,
       coalesce(sum(order_gmv.gmv_vnd), 0) AS gmv_vnd
FROM paid_orders paid
LEFT JOIN order_gmv ON order_gmv.order_pk = paid.order_pk
GROUP BY paid.shop_pk, paid.report_day
ORDER BY paid.report_day, paid.shop_pk
"""

_AD_SQL = """
SELECT s.id AS shop_pk,
       d.day AS report_day,
       coalesce(sum(d.mixed_real_cost), 0) AS spend_usd
FROM plugin.ad_daily d
JOIN commerce.shops s
  ON s.platform = 'tiktok' AND s.shop_id = d.seller_id
WHERE d.endpoint = :endpoint
  {window_filter}
  AND {authorized}
  {shop_filter}
GROUP BY s.id, d.day
ORDER BY d.day, s.id
"""

_SHOPS_SQL = """
SELECT s.id AS shop_pk,
       s.shop_id,
       s.account_name,
       s.shop_alias,
       s.region
FROM commerce.shops s
WHERE {authorized}
  {shop_filter}
ORDER BY s.id
"""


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


def _reporting_zone(session: Session, *, shop_pk: int | None) -> tuple[tzinfo, str]:
    if shop_pk is None:
        return UTC, "UTC"
    try:
        zone = reporting_timezone(session, shop_pk=shop_pk)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return zone, zone.key if isinstance(zone, ZoneInfo) else str(zone)


def _shop_rows(
    session: Session, *, shop_pk: int | None, authorized: str
) -> list[dict[str, Any]]:
    shop_filter = "AND s.id = :shop_pk" if shop_pk is not None else ""
    rows = session.execute(
        text(_SHOPS_SQL.format(authorized=authorized, shop_filter=shop_filter)),
        {"shop_pk": shop_pk} if shop_pk is not None else {},
    ).mappings()
    return [dict(row) for row in rows]


def _order_rows(
    session: Session,
    *,
    zone: tzinfo,
    zone_name: str,
    start: date | None,
    end: date | None,
    shop_pk: int | None,
    authorized: str,
    shop_filter: str,
) -> list[dict[str, Any]]:
    conditions: list[str] = []
    params: dict[str, Any] = {
        "tz": zone_name,
        "paid_statuses": sorted(PAID_SALES_ORDER_STATUSES),
    }
    if start is not None:
        conditions.append(
            "AND coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz)"
        )
        params["ws"] = datetime.combine(
            start, datetime.min.time(), tzinfo=zone
        ).astimezone(UTC)
    if end is not None:
        conditions.append(
            "AND coalesce(so.order_time, so.paid_at) < CAST(:we AS timestamptz)"
        )
        params["we"] = datetime.combine(
            end + timedelta(days=1), datetime.min.time(), tzinfo=zone
        ).astimezone(UTC)
    if shop_pk is not None:
        params["shop_pk"] = shop_pk
    rows = session.execute(
        text(
            _ORDERS_SQL.format(
                authorized=authorized,
                shop_filter=shop_filter,
                window_filter="\n      ".join(conditions),
            )
        ),
        params,
    ).mappings()
    return [dict(row) for row in rows]


def _ad_rows(
    session: Session,
    *,
    start: date | None,
    end: date | None,
    shop_pk: int | None,
    authorized: str,
    shop_filter: str,
) -> list[dict[str, Any]]:
    conditions: list[str] = []
    params: dict[str, Any] = {"endpoint": _AD_DAILY_ENDPOINT}
    if start is not None:
        conditions.append("AND d.day >= CAST(:ad_start AS date)")
        params["ad_start"] = start
    if end is not None:
        conditions.append("AND d.day < CAST(:ad_end AS date)")
        params["ad_end"] = end + timedelta(days=1)
    if shop_pk is not None:
        params["shop_pk"] = shop_pk
    rows = session.execute(
        text(
            _AD_SQL.format(
                authorized=authorized,
                shop_filter=shop_filter,
                window_filter="\n  ".join(conditions),
            )
        ),
        params,
    ).mappings()
    return [dict(row) for row in rows]


def _daily_series(
    *,
    window: _Window,
    order_rows: list[dict[str, Any]],
    ad_rows: list[dict[str, Any]],
    profit_by_day: dict[date, Decimal],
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


def _fx_error(request: Request):
    return error_response(
        status=503,
        code="FX_RATE_UNAVAILABLE",
        message="汇率数据缺失，无法计算结果",
        request_id=request_id(request),
        retryable=True,
    )


@router.get("/cockpit")
def get_cockpit(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    shop_pk: Annotated[int | None, Query(ge=1)] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
) -> Any:
    """One cockpit payload: window totals, daily series, shop split, top SPUs."""
    try:
        with consistent_read_snapshot(session) as calculated_at:
            return _cockpit_payload(
                session,
                calculated_at=calculated_at,
                shop_pk=shop_pk,
                start_date=start_date,
                end_date=end_date,
            )
    except FxRateUnavailable:
        return _fx_error(request)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _cockpit_payload(
    session: Session,
    *,
    calculated_at: datetime,
    shop_pk: int | None,
    start_date: date | None,
    end_date: date | None,
) -> Any:
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date must be <= end_date")
    authorized = authorized_shop_clause("s")
    shop_filter = "AND s.id = :shop_pk" if shop_pk is not None else ""
    shop_meta = _shop_rows(session, shop_pk=shop_pk, authorized=authorized)
    if shop_pk is not None and not shop_meta:
        raise HTTPException(status_code=404, detail="shop not found or not authorized")
    zone, zone_name = _reporting_zone(session, shop_pk=shop_pk)
    bounded = start_date is not None and end_date is not None

    usd_cny, vnd_per_cny = conversion_rates(session)

    fact_kwargs = {
        "shop_pk": shop_pk,
        "authorized": authorized,
        "shop_filter": shop_filter,
    }
    order_rows = _order_rows(
        session,
        zone=zone,
        zone_name=zone_name,
        start=start_date,
        end=end_date,
        **fact_kwargs,
    )
    ad_rows = _ad_rows(session, start=start_date, end=end_date, **fact_kwargs)

    scope = ProfitScope(
        shop_pk=shop_pk,
        start_date=start_date,
        end_date=end_date,
    )
    view = RowView(
        sort=SortField.NET_PROFIT,
        direction=SortDirection.DESC,
        limit=_TOP_SPU_LIMIT,
        offset=0,
    )
    overview = read_overview(session, scope=scope, view=view)
    # One daily read serves both products: the daily facts are fetched once.
    daily = read_daily_profit_and_roi_in_snapshot(
        session, scope=scope, calculated_at=calculated_at
    )
    profit_by_day = {item.day: item.net_profit_cny for item in daily.net_profit}
    roi_by_day = {item.day: item for item in daily.roi}

    fact_days = [row["report_day"] for row in order_rows]
    fact_days += [row["report_day"] for row in ad_rows]
    fact_days += list(profit_by_day)
    effective_start = (
        start_date
        if start_date is not None
        else (min(fact_days) if fact_days else None)
    )
    effective_end = (
        end_date if end_date is not None else (max(fact_days) if fact_days else None)
    )

    previous_facts: dict[str, Any] | None = None
    previous_start: date | None = None
    previous_end: date | None = None
    if bounded:
        previous = _Window(
            start=start_date, end=end_date, zone=zone, zone_name=zone_name
        ).previous()
        previous_facts = _window_facts(
            _order_rows(
                session,
                zone=zone,
                zone_name=zone_name,
                start=previous.start,
                end=previous.end,
                **fact_kwargs,
            ),
            _ad_rows(
                session,
                start=previous.start,
                end=previous.end,
                **fact_kwargs,
            ),
            usd_cny=usd_cny,
            vnd_per_cny=vnd_per_cny,
        )
        previous_start = previous.start
        previous_end = previous.end

    days = 0
    series: list[dict[str, Any]] = []
    if (
        effective_start is not None
        and effective_end is not None
        and effective_start <= effective_end
    ):
        effective = _Window(
            start=effective_start, end=effective_end, zone=zone, zone_name=zone_name
        )
        days = effective.days
        series = _daily_series(
            window=effective,
            order_rows=order_rows,
            ad_rows=ad_rows,
            profit_by_day=profit_by_day,
            roi_by_day=roi_by_day,
            usd_cny=usd_cny,
            vnd_per_cny=vnd_per_cny,
        )

    return {
        "range": {
            "start": effective_start.isoformat() if effective_start else None,
            "end": effective_end.isoformat() if effective_end else None,
            "days": days,
            "preset": "custom" if (start_date is not None or end_date is not None) else "all",
            "timezone": zone_name,
            "timezone_source": "shop" if shop_pk is not None else "all-shops-utc",
            "previous_start": previous_start.isoformat() if previous_start else None,
            "previous_end": previous_end.isoformat() if previous_end else None,
        },
        "scope": {"shop_pk": shop_pk, "shop_count": len(shop_meta)},
        "currency": {
            "display": overview.basis.display_currency,
            "usd_cny": format(usd_cny, "f"),
            "vnd_cny": format(
                (Decimal(1) / vnd_per_cny).quantize(
                    _RATE_Q, rounding=ROUND_HALF_UP
                ),
                "f",
            ),
            "as_of": overview.basis.fx.as_of.isoformat(),
        },
        "totals": _totals_payload(overview.totals),
        "previous": previous_facts,
        "series": series,
        "shops": _shops_breakdown(
            shop_meta=shop_meta,
            order_rows=order_rows,
            ad_rows=ad_rows,
            usd_cny=usd_cny,
            vnd_per_cny=vnd_per_cny,
        ),
        "top_spus": _top_spus_payload(
            overview.items,
            {str(shop["shop_id"]): int(shop["shop_pk"]) for shop in shop_meta},
        ),
    }
