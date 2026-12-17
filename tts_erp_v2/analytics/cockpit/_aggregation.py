"""驾驶舱与面板的聚合编排：把预聚合或原始事实组装成响应载荷。"""


from __future__ import annotations

import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics import (
    bi_preagg,
    business_history,
    forecast_audit,
    shop_comparison,
)
from tts_erp_v2.analytics.forecast_audit import freshness
from tts_erp_v2.analytics.spu_profitability import (
    REPORTING_TIMEZONE,
    ProfitScope,
    ReportingTimezoneUnavailable,
    RowView,
    SortDirection,
    SortField,
    conversion_rates,
    read_daily_profit_and_roi_in_snapshot,
    read_overview,
    reporting_timezone,
)
from tts_erp_v2.api.v2._common import error_response, request_id
from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES

from ._metrics import (
    _RATE_Q,
    _daily_series,
    _money,
    _roi_payload,
    _shops_breakdown,
    _top_spus_payload,
    _totals_payload,
    _Window,
    _window_facts,
)
from ._shop_preagg import _preagg_facts, _preagg_read_enabled, _preagg_table_ready
from ._source_rows import (
    _AD_DAILY_ENDPOINT,
    _ad_rows,
    _order_rows,
    _reporting_zone,
    _shop_rows,
)
from ._spu_preagg import (
    _SPU_PREAGG_UNDATED_ORDERS_SQL,
    _TOP_SPU_LIMIT,
    _spu_preagg_overview,
    _spu_preagg_table_ready,
)

# 拆分前本模块与 forecast_audit / business_history 同在 tts_erp_v2.analytics
# 层级，函数里的延迟导入仍按该层级书写；搬进 cockpit 子包后把规范模块登记
# 回本包名下，这些相对导入仍解析到同一模块对象。
_PACKAGE = __name__.rpartition(".")[0]
sys.modules[_PACKAGE + ".business_history"] = business_history
sys.modules[_PACKAGE + ".forecast_audit"] = forecast_audit
sys.modules[_PACKAGE + ".forecast_audit.freshness"] = freshness


def _fx_error(request: Request):
    return error_response(
        status=503,
        code="FX_RATE_UNAVAILABLE",
        message="汇率数据缺失，无法计算结果",
        request_id=request_id(request),
        retryable=True,
    )


def _cockpit_payload(
    session: Session,
    *,
    calculated_at: datetime,
    shop_pk: int | None,
    start_date: date | None,
    end_date: date | None,
    profit_basis: Literal["shop_comparison"] | None = None,
) -> Any:
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date must be <= end_date")
    authorized = authorized_shop_clause("s")
    shop_filter = "AND s.id = :shop_pk" if shop_pk is not None else ""
    shop_meta = _shop_rows(session, shop_pk=shop_pk, authorized=authorized)
    if shop_pk is not None and not shop_meta:
        raise HTTPException(status_code=404, detail="shop not found or not authorized")
    zone, zone_name = _reporting_zone(session, shop_pk=shop_pk)
    # 上一个窗口与当前窗口首尾相接（上窗口最后一天 = 当前窗口的前一天），两条事实
    # 查询各扫一遍连续区间就够：先按 [previous.start, end] 一次取完，再按 report_day
    # 切回两个窗口。事实 SQL 的分组粒度是 (shop_pk, report_day)，与窗口边界对齐，
    # 切出来的两组行与分两次查逐行相同。
    previous_window: _Window | None = None
    if start_date is not None and end_date is not None:
        previous_window = _Window(
            start=start_date, end=end_date, zone=zone, zone_name=zone_name
        ).previous()

    usd_cny, vnd_per_cny = conversion_rates(session)

    fact_kwargs = {
        "shop_pk": shop_pk,
        "authorized": authorized,
        "shop_filter": shop_filter,
    }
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

    # 店铺日级预聚合可用时，series / shops / previous 读指标表；窗口覆盖不全或
    # 快照过旧就整窗回退现算，不做「部分预聚合 + 部分现算」的混合。
    shop_pks = [int(shop["shop_pk"]) for shop in shop_meta]
    preagg = (
        _preagg_facts(
            session,
            shop_pks=shop_pks,
            start_date=start_date,
            end_date=end_date,
            now=calculated_at,
            usd_cny=usd_cny,
            vnd_per_cny=vnd_per_cny,
        )
        if shop_pks and _preagg_table_ready(session)
        else None
    )

    previous_order_rows: list[dict[str, Any]] = []
    previous_ad_rows: list[dict[str, Any]] = []
    if preagg is not None:
        order_rows = preagg.order_rows
        ad_rows = preagg.ad_rows
    else:
        # 当前窗口与上一个窗口合成一次取数，再按 report_day 切回两段。
        fact_start = (
            previous_window.start if previous_window is not None else start_date
        )
        fact_order_rows = _order_rows(
            session,
            zone=zone,
            zone_name=zone_name,
            start=fact_start,
            end=end_date,
            **fact_kwargs,
        )
        fact_ad_rows = _ad_rows(
            session, start=fact_start, end=end_date, **fact_kwargs
        )
        if previous_window is None:
            order_rows = fact_order_rows
            ad_rows = fact_ad_rows
        else:
            boundary = previous_window.end
            order_rows = [
                row for row in fact_order_rows if row["report_day"] > boundary
            ]
            previous_order_rows = [
                row for row in fact_order_rows if row["report_day"] <= boundary
            ]
            ad_rows = [row for row in fact_ad_rows if row["report_day"] > boundary]
            previous_ad_rows = [
                row for row in fact_ad_rows if row["report_day"] <= boundary
            ]

    # totals / top_spus：SPU 日级预聚合可用时读两张新表，否则跑利润引擎现算。
    # 两者不混合：一个窗口要么整窗走预聚合，要么整窗走引擎。
    shop_pk_by_external = {
        str(shop["shop_id"]): int(shop["shop_pk"]) for shop in shop_meta
    }
    spu_preagg = (
        _spu_preagg_overview(
            session,
            shop_pks=shop_pks,
            start_date=start_date,
            end_date=end_date,
            now=calculated_at,
            scope=scope,
            calculated_at=calculated_at,
            shop_pk_by_external=shop_pk_by_external,
            window=(preagg.start, preagg.end) if preagg is not None else None,
        )
        if shop_pks and _spu_preagg_table_ready(session)
        else None
    )
    if spu_preagg is not None:
        totals_payload = spu_preagg.totals
        top_spus_payload = spu_preagg.top_spus
        display_currency = spu_preagg.display_currency
        fx_as_of = spu_preagg.fx_as_of
    else:
        overview = read_overview(session, scope=scope, view=view)
        totals_payload = _totals_payload(overview.totals)
        top_spus_payload = _top_spus_payload(overview.items, shop_pk_by_external)
        display_currency = overview.basis.display_currency
        fx_as_of = overview.basis.fx.as_of

    if preagg is not None:
        # 预聚合可用时：net_profit 与四个 ROI 都来自指标表，同一套各店本地日界。
        profit_by_day = preagg.profit_by_day
        roi_by_day = preagg.roi_by_day
    else:
        # 回退时：两者都来自同一次引擎日读；一个走预聚合、一个走引擎的混合不允许。
        daily = read_daily_profit_and_roi_in_snapshot(
            session, scope=scope, calculated_at=calculated_at
        )
        profit_by_day = {item.day: item.net_profit_cny for item in daily.net_profit}
        roi_by_day = {item.day: item for item in daily.roi}

    aligned_days: dict[date | None, shop_comparison.Facts] | None = None
    forecast_days: dict[date, shop_comparison.Facts] = defaultdict(shop_comparison.Facts)
    forecast_scope = False
    if profit_basis == "shop_comparison":
        aligned_days = defaultdict(shop_comparison.Facts)
        aligned_start = previous_window.start if previous_window else start_date
        for shop in shop_meta:
            include_forecast = shop_pk is not None or shop_comparison.comparison_number(shop) is not None
            forecast_scope |= include_forecast
            try:
                shop_zone = reporting_timezone(session, shop_pk=int(shop["shop_pk"]))
            except ReportingTimezoneUnavailable:
                if shop_pk is not None:
                    raise
                shop_zone = zone
            for day, fact in shop_comparison.read_shop_days(
                session, shop, start=aligned_start, end=end_date, zone=shop_zone,
                now=calculated_at, rates=(usd_cny, vnd_per_cny),
                include_forecast=include_forecast, forecast_start=start_date,
            ).items():
                aligned_days[day].add(fact)
                if include_forecast and day is not None:
                    forecast_days[day].add(fact)
        financials = shop_comparison.window_totals(aligned_days, start_date, end_date)
        totals_payload.update(
            net_revenue=_money(financials.revenue if financials.has_revenue_inputs else None),
            net_profit=_money(financials.net_profit),
            ad_spend=_money(financials.ads),
        )
        profit_by_day = {
            day: fact.net_profit
            for day, fact in aligned_days.items()
            if day is not None and (start_date is None or day >= start_date)
        }

    effective_start: date | None
    effective_end: date | None
    if preagg is not None and aligned_days is None:
        effective_start = preagg.start
        effective_end = preagg.end
    else:
        # Unbounded totals may include undated orders; they cannot establish
        # the first/last day of a trend or be compared with calendar dates.
        fact_days = [
            row["report_day"] for row in (*order_rows, *ad_rows)
            if row["report_day"] is not None
        ]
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
    if previous_window is not None:
        if preagg is not None:
            previous_facts = preagg.previous_facts
            previous_start = preagg.previous_start
            previous_end = preagg.previous_end
        else:
            previous_facts = _window_facts(
                previous_order_rows,
                previous_ad_rows,
                usd_cny=usd_cny,
                vnd_per_cny=vnd_per_cny,
            )
            previous_start = previous_window.start
            previous_end = previous_window.end

    if aligned_days is not None and previous_facts is not None:
        previous_facts["ad_spend"] = _money(
            shop_comparison.window_totals(aligned_days, previous_start, previous_end).ads
        )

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
        if aligned_days is not None:
            for row in series:
                day = date.fromisoformat(row["date"])
                fact = aligned_days.get(day)
                row["ad_spend"] = _money(fact.ads if fact else Decimal(0))
                row["forecast_profit"] = _money(
                    forecast_days[day].forecast_profit if forecast_scope else None
                )
                row["forecast_quality"] = forecast_days[day].forecast.quality()

    # Preaggregated and live profitability share the Vietnam calendar.
    totals_source = "preagg" if spu_preagg is not None else "engine"
    timezone_source = "vietnam"
    zone_name = REPORTING_TIMEZONE.key
    breakdown_meta = (
        [
            shop
            for shop in shop_meta
            if int(shop["shop_pk"]) in preagg.active_shop_pks
        ]
        if preagg is not None
        else shop_meta
    )

    status = {}
    if profit_basis == "shop_comparison":
        from .forecast_audit.freshness import source_status

        status = {
            "sources": source_status(session, shop_pk, calculated_at, start_date, end_date),
            "forecast_quality": shop_comparison.window_totals(
                forecast_days, start_date, end_date
            ).forecast.quality(),
        }
    return {
        **status,
        "range": {
            "start": effective_start.isoformat() if effective_start else None,
            "end": effective_end.isoformat() if effective_end else None,
            "days": days,
            "preset": "custom" if (start_date is not None or end_date is not None) else "all",
            "timezone": zone_name,
            "timezone_source": timezone_source,
            "previous_start": previous_start.isoformat() if previous_start else None,
            "previous_end": previous_end.isoformat() if previous_end else None,
        },
        "scope": {"shop_pk": shop_pk, "shop_count": len(shop_meta)},
        "currency": {
            "display": display_currency,
            "usd_cny": format(usd_cny, "f"),
            "vnd_cny": format(
                (Decimal(1) / vnd_per_cny).quantize(
                    _RATE_Q, rounding=ROUND_HALF_UP
                ),
                "f",
            ),
            "as_of": fx_as_of.isoformat(),
        },
        "totals": totals_payload,
        "previous": previous_facts,
        "series": series,
        "shops": _shops_breakdown(
            shop_meta=breakdown_meta,
            order_rows=order_rows,
            ad_rows=ad_rows,
            usd_cny=usd_cny,
            vnd_per_cny=vnd_per_cny,
        ),
        "top_spus": top_spus_payload,
        "data_source": "preagg" if preagg is not None else "engine",
        # totals / top_spus 的来源标记：预聚合可用时是 preagg，否则是引擎现算。
        "totals_source": totals_source,
        "profit_basis": profit_basis,
        "snapshot": (
            {
                "calculated_at": preagg.calculated_at.isoformat(),
                "calculation_version": bi_preagg.CALCULATION_VERSION,
            }
            if preagg is not None
            else None
        ),
    }


def _panel_range(start, end, points):
    first = start or min(points, default=None)
    last = end or max(points, default=None)
    size = (last - first).days + 1 if first and last else 0
    return {
        "start": first, "end": last, "days": size, "timezone": REPORTING_TIMEZONE.key,
        "timezone_source": "vietnam", "preset": "custom" if start else "all",
    }, [first + timedelta(days=i) for i in range(size)]


def _business(session, shops, shop_pk, start, end, now, rates):
    from . import business_history as history
    from .forecast_audit.freshness import source_status

    sc = shop_comparison
    today = now.astimezone(REPORTING_TIMEZONE).date()
    window = sc.ComparisonWindow(start, end)
    targets = [s for s in shops if shop_pk is None or s["shop_pk"] == shop_pk
               or sc.comparison_number(s) is not None]
    pks = [int(shop["shop_pk"]) for shop in targets]
    cached, stamp = {}, None
    # Comparison includes cancellations as well as paid orders. Undated
    # losses belong in all-time totals but cannot occupy a calendar bucket.
    if _preagg_read_enabled() and (start or not session.scalar(
        text(_SPU_PREAGG_UNDATED_ORDERS_SQL),
        {"shop_pks": pks, "paid_statuses": [*PAID_SALES_ORDER_STATUSES, "CANCELLED"]},
    )):
        cached, stamp = history.load(session, pks, now, rates, start, end)
    periods = []
    daily = defaultdict(sc.Facts)
    forecast = defaultdict(sc.Facts)
    has_forecast = False
    for shop in targets:
        pk = int(shop["shop_pk"])
        number = sc.comparison_number(shop)
        days = cached.get(pk, {})
        if not stamp or not end or end >= today:
            days.update(sc.read_shop_days(
                session, shop, start=today if stamp else start, end=end,
                zone=reporting_timezone(session, shop_pk=pk), now=now, rates=rates,
            ))
        if number is not None:
            periods.append((number, pk, sc.ShopPeriod(
                pk, shop["shop_alias"] or shop["account_name"], window, {},
                sc.window_totals(days, start, end),
            )))
        if shop_pk is not None and shop_pk != pk:
            continue
        include = shop_pk is not None or number is not None
        has_forecast |= include
        for day, fact in days.items():
            if day is not None:
                daily[day].add(fact)
                if include:
                    forecast[day].add(fact)
    bounds, dates = _panel_range(start, end, daily)
    series = []
    for day in dates:
        fact = daily[day]
        series.append({
            "date": day, "gmv": _money(fact.gmv) if not fact.missing_sales else None,
            "order_count": fact.orders, "ad_spend": _money(fact.ads), "net_profit": _money(fact.net_profit),
            "forecast_profit": _money(forecast[day].forecast_profit) if has_forecast else None,
            "forecast_quality": forecast[day].forecast.quality(),
        })
    return {
        "range": bounds, "series": series, "history_at": stamp, "calculated_at": now,
        "comparison": sc.matrix([p for _, _, p in sorted(periods)], include_days=False),
        "forecast_quality": sc.window_totals(forecast, start, end).forecast.quality(),
        "sources": source_status(session, shop_pk, now, start, end),
        "empty": not any(f.orders or f.ads or f.forecast.quality()["total_count"] for f in daily.values()),
    }


def _roi_panel(session, shops, shop_pk, start, end, now, rates):
    pks = [int(s["shop_pk"]) for s in shops if shop_pk is None or s["shop_pk"] == shop_pk]
    agg = None
    if pks and _preagg_table_ready(session):
        agg = _preagg_facts(session, shop_pks=pks, start_date=start, end_date=end, now=now,
                             usd_cny=rates[0], vnd_per_cny=rates[1], include_previous=False)
    if agg and session.scalar(text("""
        SELECT EXISTS (
            SELECT 1 FROM plugin.ad_daily a
            JOIN commerce.shops s ON s.shop_id = a.seller_id
            LEFT JOIN analytics.bi_shop_daily d ON d.shop_pk = s.id AND d.report_day = a.day
            WHERE s.id = ANY(CAST(:pks AS bigint[])) AND a.endpoint = :endpoint
              AND (CAST(:start AS date) IS NULL OR a.day BETWEEN CAST(:start AS date) AND CAST(:end AS date))
              AND (d.calculated_at IS NULL OR a.updated_at > d.calculated_at)
        )
    """), {"pks": pks, "endpoint": _AD_DAILY_ENDPOINT, "start": start, "end": end}):
        agg = None
    if agg:
        points = agg.roi_by_day
    elif pks:
        data = read_daily_profit_and_roi_in_snapshot(
            session, scope=ProfitScope(shop_pk=shop_pk, start_date=start, end_date=end),
            calculated_at=now,
        )
        points = {item.day: item for item in data.roi}
    else:
        points = {}
    bounds, dates = _panel_range(start, end, points)
    return {"range": bounds, "calculated_at": agg.calculated_at if agg else now,
                "data_source": "preagg" if agg else "engine",
                "series": [{"date": d, **_roi_payload(points.get(d))} for d in dates]}
