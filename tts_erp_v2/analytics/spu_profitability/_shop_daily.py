"""Shop-level daily revenue and per-order cancellation losses."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal

from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import _context, _query_reader
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.analytics.spu_profitability._context import (
    MAX_ESTIMATE_AGE_DAYS,
    _costs_from_prices,
    _window_dates,
)
from tts_erp_v2.analytics.spu_profitability._daily import (
    daily_projection_params as _daily_projection_params,
)
from tts_erp_v2.analytics.spu_profitability._daily import (
    wide_scope_catalog as _wide_scope_catalog,
)
from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery
from tts_erp_v2.analytics.spu_profitability._sql import (
    _SQL_SHOP_DAILY_FULL_LOSS,
    _SQL_SHOP_DAILY_REVENUE,
)
from tts_erp_v2.analytics.spu_profitability._types import (
    ProfitScope,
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
    cancelled_loss_orders: set[int] = field(default_factory=set)


def shop_daily_profit_inputs(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime,
    vnd_per_cny: Decimal, reporting_tz: tzinfo,
) -> dict[date | None, ShopDailyProfitInputs]:
    """Reuse the sales and terminal full-loss classifiers for cockpit money."""
    from ._formula_v10 import unsettled_net

    if scope.shop_pk is None:
        raise ValueError("shop daily profit inputs require a shop")
    catalog = _wide_scope_catalog(sess, scope)
    if not catalog:
        return {}
    ws, we = _window_dates(scope.start_date, scope.end_date, reporting_tz)
    fee_entry = _context._resolve_shop_fee(
        scope.shop_pk, shop_name=None, estimates=_context._load_shop_fee_estimates(sess),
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
            day.cancelled_loss_orders.update(r["cancelled_loss_orders"] or ())
            day.cancelled_full_loss_cost += quantity * costs[int(r["spu_pk"])][0]
            day.missing_loss_quantities += missing
    return dict(result)
