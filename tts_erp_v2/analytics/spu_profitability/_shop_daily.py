"""Shop-level daily profit inputs and projection forecasts."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import _query_reader
from tts_erp_v2.analytics.spu_profitability._assembly import (
    shop_daily_formula_input,
)
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.analytics.spu_profitability._context import (
    MAX_ESTIMATE_AGE_DAYS,
    _costs_from_prices,
    _load_shop_fee_estimates,
    _resolve_shop_fee,
    _window_dates,
)
from tts_erp_v2.analytics.spu_profitability._daily import (
    daily_projection_params as _daily_projection_params,
)
from tts_erp_v2.analytics.spu_profitability._daily import (
    wide_scope_catalog as _wide_scope_catalog,
)
from tts_erp_v2.analytics.spu_profitability._formula_v10 import calculate
from tts_erp_v2.analytics.spu_profitability._projection_scope import (
    _projection_scope_aggregate,
)
from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery
from tts_erp_v2.analytics.spu_profitability._sql import (
    _SQL_SHOP_DAILY_FULL_LOSS,
    _SQL_SHOP_DAILY_PROJECTION,
    _SQL_SHOP_DAILY_REVENUE,
)
from tts_erp_v2.analytics.spu_profitability._types import (
    ProfitScope,
    ShopFeeRateEntry,
)
from tts_erp_v2.reporting.purchase_cost import (
    effective_purchase_prices_query,
    purchase_prices_from_rows,
)


@dataclass
class ShopDailyProfitInputs:
    net_revenue: Decimal = Decimal(0)
    cancelled_full_loss_cost: Decimal = Decimal(0)
    missing_loss_quantities: int = 0
    projected_net_revenue: Decimal | None = None


def shop_daily_profit_inputs(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime,
    vnd_per_cny: Decimal, reporting_tz: tzinfo,
    include_projection: bool = False,
) -> dict[date | None, ShopDailyProfitInputs]:
    """Reuse the sales and terminal full-loss classifiers for cockpit money."""
    from ._formula_v10 import unsettled_net

    if scope.shop_pk is None:
        raise ValueError("shop daily profit inputs require a shop")
    catalog = _wide_scope_catalog(sess, scope)
    if not catalog:
        return {}
    ws, we = _window_dates(scope.start_date, scope.end_date, reporting_tz)
    fee_entry = _resolve_shop_fee(
        scope.shop_pk, shop_name=None, estimates=_load_shop_fee_estimates(sess),
        fresh_before=calculated_at.astimezone(REPORTING_TIMEZONE).date()
        - timedelta(days=MAX_ESTIMATE_AGE_DAYS),
    )
    fee = fee_entry.fee_rate
    selected_pks = [int(c["spu_pk"]) for c in catalog]
    params = _daily_projection_params(
        selected_pks=selected_pks, reporting_tz=reporting_tz, ws_dt=ws, we_dt=we,
        body_ws_dt=ws, body_we_dt=we, calculated_at=calculated_at,
    )
    params["resolved_shop_pk"] = scope.shop_pk
    queries = {
        "sales": ReadQuery(_SQL_SHOP_DAILY_REVENUE, params),
        "losses": ReadQuery(_SQL_SHOP_DAILY_FULL_LOSS, params),
        "costs": ReadQuery(*effective_purchase_prices_query(selected_pks, manual_only=True)),
    }
    if include_projection:
        # The mature sample stays independent of the requested chart dates.
        # Read both ranges in one statement, never one engine query per day.
        projection_params = {
            **params,
            "ws": min(ws, params["projection_sample_start"]) if ws else None,
            "we": max(we, params["projection_sample_end"]) if we else None,
        }
        queries["projection"] = ReadQuery(_SQL_SHOP_DAILY_PROJECTION, projection_params)
    rows = _query_reader.read_batch(sess, queries)
    costs = _costs_from_prices(purchase_prices_from_rows(rows["costs"]), selected_pks)
    result: dict[date | None, ShopDailyProfitInputs] = defaultdict(ShopDailyProfitInputs)
    for r in rows["sales"]:
        net = Decimal(r["settled_net_vnd"] or 0) / vnd_per_cny + unsettled_net(
            Decimal(r["unsettled_sales_vnd"] or 0), Decimal(r["confirmed_unsettled_refund_vnd"] or 0),
            fee, vnd_per_cny)
        result[r["report_day"]].net_revenue += net
    for r in rows["losses"]:
        quantity = r["full_loss_cancelled_qty"]
        missing = r["full_loss_cancelled_missing_qty"]
        if quantity or missing:
            day = result[r["report_day"]]
            day.cancelled_full_loss_cost += quantity * costs[int(r["spu_pk"])][0]
            day.missing_loss_quantities += missing
    if include_projection:
        _shop_daily_forecasts(
            result, rows=rows, catalog=catalog, costs=costs,
            fee_entry=fee_entry, vnd_per_cny=vnd_per_cny,
        )
    return dict(result)


def _shop_daily_forecasts(
    result: dict[date | None, ShopDailyProfitInputs], *,
    rows: dict[str, list[dict[str, Any]]], catalog: Sequence[Mapping[str, Any]],
    costs: dict[int, tuple[Decimal, str]], fee_entry: ShopFeeRateEntry,
    vnd_per_cny: Decimal,
) -> None:
    """Apply the window's projection owner to each day with one shared sample."""
    sample_by_spu: dict[int | None, dict[str, Any]] = defaultdict(lambda: defaultdict(Decimal))
    projection_by_day: dict[date | None, dict[int | None, dict[str, Any]]] = defaultdict(dict)
    for row in rows["projection"]:
        pk = row["spu_pk"]
        projection_by_day[row["report_day"]][pk] = row
        for key, value in row.items():
            if key.startswith("projection_"):
                sample_by_spu[pk][key] += value or 0
    sales_by_day: dict[date | None, dict[int, dict[str, Any]]] = defaultdict(dict)
    losses_by_day: dict[date | None, dict[int, dict[str, Any]]] = defaultdict(dict)
    for row in rows["sales"]:
        sales_by_day[row["report_day"]][row["spu_pk"]] = row
    for row in rows["losses"]:
        losses_by_day[row["report_day"]][row["spu_pk"]] = row
    empty_projection = {
        key: 0 for key in (rows["projection"][0] if rows["projection"] else {})
        if key not in {"spu_pk", "report_day"}
    }
    catalog_by_pk = {int(cat["spu_pk"]): cat for cat in catalog}

    # Only dates from the original sales/loss read are chart targets. Mature
    # sample-only dates outside that range must not extend the chart.
    for day, inputs in result.items():
        # Zero-activity catalog entries add no current money or forecast
        # targets. Keep the complete mature sample through the distinct scope
        # counts below, without recalculating every catalog SPU for every day.
        active_pks = (
            sales_by_day[day].keys() | losses_by_day[day].keys()
            | (projection_by_day[day].keys() - {None})
        )
        daily_catalog = [catalog_by_pk[pk] for pk in sorted(pk for pk in active_pks if pk is not None)]
        formulas = {}
        projection_map = {}
        for cat in daily_catalog:
            pk = int(cat["spu_pk"])
            sales = sales_by_day[day].get(pk, {})
            loss = losses_by_day[day].get(pk, {})
            formulas[pk] = calculate(
                shop_daily_formula_input(
                    sales=sales,
                    full_loss=loss,
                    unit_cost_cny=costs[pk][0],
                    vnd_per_cny=vnd_per_cny,
                    fee_rate=fee_entry.fee_rate,
                )
            )
            # Sample-only SPUs contribute observations with zero target facts.
            if empty_projection:
                projection_map[pk] = {
                    **empty_projection, **projection_by_day[day].get(pk, {}),
                    **sample_by_spu[pk],
                }
        fields = _projection_scope_aggregate(
            cats=daily_catalog, current_by_spu=formulas,
            shop_fee={fee_entry.shop_pk: fee_entry}, vnd_per_cny=vnd_per_cny,
            projection_map=projection_map,
            projection_counts_row={**projection_by_day[day].get(None, {}), **sample_by_spu[None]},
        )
        inputs.projected_net_revenue = fields["projected_net_revenue"]
