"""经营驾驶舱 aggregate read model (``GET /v2/bi/cockpit``).

One read-only endpoint feeds the cockpit page:

* window totals and the top-profit SPUs come from the SPU daily pre-aggregation
  tables (``analytics.bi_spu_daily`` / ``analytics.bi_scope_daily``) when they
  cover the window, are on the current version and their snapshot is fresh;
  otherwise they come from the canonical SPU profitability engine
  (``read_overview``).  One window never mixes the two sources;
* the daily series, the shop split and the previous-window comparison come
  either from the shop-day pre-aggregation table
  (``analytics.bi_shop_daily``, written by the independent systemd timer job
  ``tts_erp_v2.analytics.bi_preagg``) or, when that table does not fully cover
  the window or its snapshot is stale, from one facts query over
  ``commerce.sales_orders`` / ``commerce.sales_order_lines`` plus
  ``plugin.ad_daily``;
* every daily point carries the four daily ROI ratios.  They always come from
  the same source as that point's net profit: the pre-aggregation table when
  it covers the window (the table stores the ROI numerators and denominators,
  the reader sums them across shops and divides afterwards), the engine's one
  daily read otherwise.  A point never mixes the two.

No new calculation is introduced: GMV is ``quantity * unit_price`` on paid
orders, ad spend is ``mixed_real_cost`` of the product-level ad endpoint, and
net profit / ROI stay owned by the profitability engine. The pre-aggregated
rows carry the engine's own daily net profit; this module only re-aggregates
them and converts native amounts with the response FX snapshot. The dashboard
can opt into live revenue, ad spend and net profit from the shop comparison
reader. The other statistics retain their established source.
"""


from __future__ import annotations

import logging
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from tts_erp_v2.analytics import outstanding_profit
from tts_erp_v2.analytics.spu_profitability import (
    FxRateUnavailable,
    consistent_read_snapshot,
)
from tts_erp_v2.analytics.spu_profitability._calendar import history_end
from tts_erp_v2.api.deps import get_session

from ._aggregation import Request as Request
from ._aggregation import RowView as RowView
from ._aggregation import SortDirection as SortDirection
from ._aggregation import SortField as SortField
from ._aggregation import _business as _business
from ._aggregation import _cockpit_payload as _cockpit_payload
from ._aggregation import _fx_error as _fx_error
from ._aggregation import _panel_range as _panel_range
from ._aggregation import _roi_panel as _roi_panel
from ._aggregation import authorized_shop_clause as authorized_shop_clause
from ._aggregation import conversion_rates as conversion_rates
from ._aggregation import error_response as error_response
from ._aggregation import (
    read_daily_profit_and_roi_in_snapshot as read_daily_profit_and_roi_in_snapshot,
)
from ._aggregation import read_overview as read_overview
from ._aggregation import request_id as request_id
from ._aggregation import shop_comparison as shop_comparison
from ._metrics import _MONEY_Q as _MONEY_Q
from ._metrics import _RATE_Q as _RATE_Q
from ._metrics import ROUND_HALF_UP as ROUND_HALF_UP
from ._metrics import Any as Any
from ._metrics import DailyRoi as DailyRoi
from ._metrics import Decimal as Decimal
from ._metrics import _as_decimal as _as_decimal
from ._metrics import _daily_series as _daily_series
from ._metrics import _money as _money
from ._metrics import _roi_from_components as _roi_from_components
from ._metrics import _roi_payload as _roi_payload
from ._metrics import _shops_breakdown as _shops_breakdown
from ._metrics import _top_spus_payload as _top_spus_payload
from ._metrics import _totals_payload as _totals_payload
from ._metrics import _Window as _Window
from ._metrics import _window_facts as _window_facts
from ._metrics import annotations as annotations
from ._metrics import daily_roi_ratios as daily_roi_ratios
from ._metrics import dataclass as dataclass
from ._metrics import date as date
from ._metrics import defaultdict as defaultdict
from ._metrics import timedelta as timedelta
from ._metrics import tzinfo as tzinfo
from ._shop_preagg import _PREAGG_ACTIVE_BOUNDS_SQL as _PREAGG_ACTIVE_BOUNDS_SQL
from ._shop_preagg import _PREAGG_FRESHNESS as _PREAGG_FRESHNESS
from ._shop_preagg import _PREAGG_FRESHNESS_SQL as _PREAGG_FRESHNESS_SQL
from ._shop_preagg import _PREAGG_RECENT_DAYS as _PREAGG_RECENT_DAYS
from ._shop_preagg import _PREAGG_ROI_COMPONENT_COLUMNS as _PREAGG_ROI_COMPONENT_COLUMNS
from ._shop_preagg import _PREAGG_ROWS_SQL as _PREAGG_ROWS_SQL
from ._shop_preagg import (
    _PREAGG_SCHEMA_CACHE_TTL_SECONDS as _PREAGG_SCHEMA_CACHE_TTL_SECONDS,
)
from ._shop_preagg import _PREAGG_TABLE_SQL as _PREAGG_TABLE_SQL
from ._shop_preagg import _preagg_ad_rows as _preagg_ad_rows
from ._shop_preagg import _preagg_covers as _preagg_covers
from ._shop_preagg import _preagg_effective_window as _preagg_effective_window
from ._shop_preagg import _preagg_facts as _preagg_facts
from ._shop_preagg import _preagg_order_rows as _preagg_order_rows
from ._shop_preagg import _preagg_read_enabled as _preagg_read_enabled
from ._shop_preagg import _preagg_rows as _preagg_rows
from ._shop_preagg import _preagg_schema_cache as _preagg_schema_cache
from ._shop_preagg import _preagg_shops_fresh as _preagg_shops_fresh
from ._shop_preagg import _preagg_table_ready as _preagg_table_ready
from ._shop_preagg import _PreaggFacts as _PreaggFacts
from ._shop_preagg import _recent_report_start as _recent_report_start
from ._shop_preagg import bi_preagg as bi_preagg
from ._shop_preagg import os as os
from ._shop_preagg import time as time
from ._source_rows import _AD_DAILY_ENDPOINT as _AD_DAILY_ENDPOINT
from ._source_rows import _AD_SQL as _AD_SQL
from ._source_rows import _ORDERS_SQL as _ORDERS_SQL
from ._source_rows import _SHOPS_SQL as _SHOPS_SQL
from ._source_rows import PAID_SALES_ORDER_STATUSES as PAID_SALES_ORDER_STATUSES
from ._source_rows import REPORTING_TIMEZONE as REPORTING_TIMEZONE
from ._source_rows import UTC as UTC
from ._source_rows import HTTPException as HTTPException
from ._source_rows import ReportingTimezoneUnavailable as ReportingTimezoneUnavailable
from ._source_rows import Session as Session
from ._source_rows import ZoneInfo as ZoneInfo
from ._source_rows import _ad_rows as _ad_rows
from ._source_rows import _order_rows as _order_rows
from ._source_rows import _reporting_zone as _reporting_zone
from ._source_rows import _shop_rows as _shop_rows
from ._source_rows import datetime as datetime
from ._source_rows import reporting_timezone as reporting_timezone
from ._source_rows import text as text
from ._spu_preagg import _SCOPE_PREAGG_ROWS_SQL as _SCOPE_PREAGG_ROWS_SQL
from ._spu_preagg import _SPU_PREAGG_ACTIVE_BOUNDS_SQL as _SPU_PREAGG_ACTIVE_BOUNDS_SQL
from ._spu_preagg import _SPU_PREAGG_FLAG_COLUMNS as _SPU_PREAGG_FLAG_COLUMNS
from ._spu_preagg import _SPU_PREAGG_FRESHNESS_SQL as _SPU_PREAGG_FRESHNESS_SQL
from ._spu_preagg import _SPU_PREAGG_SCHEMA_SQL as _SPU_PREAGG_SCHEMA_SQL
from ._spu_preagg import _SPU_PREAGG_SUM_COLUMNS as _SPU_PREAGG_SUM_COLUMNS
from ._spu_preagg import _SPU_PREAGG_SUMS_SQL as _SPU_PREAGG_SUMS_SQL
from ._spu_preagg import (
    _SPU_PREAGG_UNDATED_ORDERS_SQL as _SPU_PREAGG_UNDATED_ORDERS_SQL,
)
from ._spu_preagg import _TOP_SPU_LIMIT as _TOP_SPU_LIMIT
from ._spu_preagg import Mapping as Mapping
from ._spu_preagg import ProfitScope as ProfitScope
from ._spu_preagg import SpuDailySums as SpuDailySums
from ._spu_preagg import _scope_preagg_covers as _scope_preagg_covers
from ._spu_preagg import _spu_preagg_fresh as _spu_preagg_fresh
from ._spu_preagg import (
    _spu_preagg_has_undated_paid_orders as _spu_preagg_has_undated_paid_orders,
)
from ._spu_preagg import _spu_preagg_overview as _spu_preagg_overview
from ._spu_preagg import _spu_preagg_rows as _spu_preagg_rows
from ._spu_preagg import _spu_preagg_schema_cache as _spu_preagg_schema_cache
from ._spu_preagg import _spu_preagg_sums as _spu_preagg_sums
from ._spu_preagg import _spu_preagg_table_ready as _spu_preagg_table_ready
from ._spu_preagg import _spu_preagg_window as _spu_preagg_window
from ._spu_preagg import _spu_row_has_activity as _spu_row_has_activity
from ._spu_preagg import _SpuPreaggOverview as _SpuPreaggOverview
from ._spu_preagg import _SpuRow as _SpuRow
from ._spu_preagg import calculate as calculate
from ._spu_preagg import calculate_order_metrics as calculate_order_metrics
from ._spu_preagg import formula_input_from_sums as formula_input_from_sums
from ._spu_preagg import (
    read_daily_scope_catalog_in_snapshot as read_daily_scope_catalog_in_snapshot,
)
from ._spu_preagg import (
    read_formula_constants_in_snapshot as read_formula_constants_in_snapshot,
)
from ._spu_preagg import read_wide_catalog_in_snapshot as read_wide_catalog_in_snapshot
from ._spu_preagg import scope_overall_ratios as scope_overall_ratios

log = logging.getLogger("tts_erp_v2.analytics.cockpit")


router = APIRouter(prefix="/v2/bi", tags=["bi"])


@router.get("/outstanding-profit")
def get_outstanding_profit(
    session: Annotated[Session, Depends(get_session)],
    as_of_date: Annotated[date | None, Query()] = None,
    shop_pk: Annotated[int | None, Query(ge=1)] = None,
    run_id: Annotated[UUID | None, Query()] = None,
) -> dict[str, Any]:
    """Frozen Vietnam-close contributions before ads, with same-order reconciliation."""
    with consistent_read_snapshot(session) as known_at:
        shops = _shop_rows(
            session,
            shop_pk=shop_pk,
            authorized=f"s.platform = 'tiktok' AND {authorized_shop_clause('s')}",
        )
        if shop_pk is not None and not shops:
            raise HTTPException(status_code=404, detail="shop not found or not authorized")
        try:
            return outstanding_profit.read_snapshot(
                session, shops, as_of_date=as_of_date, run_id=run_id, known_at=known_at
            )
        except outstanding_profit.RunNotFound as exc:
            raise HTTPException(status_code=404, detail="forecast run not found") from exc


@router.get("/shop-comparison")
def get_shop_comparison(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    period: shop_comparison.Period = "week",
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    through_yesterday: bool = False,
) -> Any:
    """Preset windows, or one explicitly chosen range.

    ``start_date`` and ``end_date`` must be sent together; they replace
    ``period`` with an absolute window shared by every shop.
    """
    if (start_date is None) != (end_date is None):
        raise HTTPException(
            status_code=422,
            detail="start_date and end_date must be provided together",
        )
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date must be <= end_date")
    try:
        with consistent_read_snapshot(session) as calculated_at:
            end_date = history_end(calculated_at, start_date, end_date, legacy=through_yesterday and period == "all")
            shops = _shop_rows(session, shop_pk=None,
                               authorized=f"s.platform = 'tiktok' AND {authorized_shop_clause('s')}")
            return shop_comparison.read_matrix(
                session,
                shops,
                period,
                calculated_at,
                start_date=start_date,
                end_date=end_date,
            )
    except FxRateUnavailable:
        return _fx_error(request)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/cockpit")
def get_cockpit(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    shop_pk: Annotated[int | None, Query(ge=1)] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    profit_basis: Literal["shop_comparison"] | None = None,
    through_yesterday: bool = False,
) -> Any:
    """One cockpit payload: window totals, daily series, shop split, top SPUs."""
    try:
        with consistent_read_snapshot(session) as calculated_at:
            end_date = history_end(calculated_at, start_date, end_date, legacy=through_yesterday)
            return _cockpit_payload(
                session,
                calculated_at=calculated_at,
                shop_pk=shop_pk,
                start_date=start_date,
                end_date=end_date,
                profit_basis=profit_basis,
            )
    except FxRateUnavailable:
        return _fx_error(request)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _panel(request, session, shop_pk, start, end, build):
    if (start is None) != (end is None) or (start and end and start > end):
        raise HTTPException(status_code=422, detail="invalid date range")
    try:
        with consistent_read_snapshot(session) as now:
            shops = _shop_rows(session, shop_pk=None, authorized=authorized_shop_clause("s"))
            if shop_pk is not None and not any(s["shop_pk"] == shop_pk for s in shops):
                raise HTTPException(status_code=404, detail="shop not found or not authorized")
            return build(session, shops, shop_pk, start, end, now, conversion_rates(session))
    except FxRateUnavailable:
        return _fx_error(request)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/business")
def get_business(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    shop_pk: Annotated[int | None, Query(ge=1)] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
) -> Any:
    """Shop comparison and operating trend from shared daily facts."""
    return _panel(request, session, shop_pk, start_date, end_date, _business)


@router.get("/roi-daily")
def get_roi_daily(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    shop_pk: Annotated[int | None, Query(ge=1)] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
) -> Any:
    """Four daily ROI ratios for the selected window."""
    return _panel(request, session, shop_pk, start_date, end_date, _roi_panel)
