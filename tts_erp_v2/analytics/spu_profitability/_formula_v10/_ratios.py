"""ROI 比率与范围整体比率的纯函数。"""


from __future__ import annotations


from dataclasses import dataclass
from decimal import Decimal



def daily_roi_ratios(
    *,
    nc_prime_cny: Decimal,
    spend_cny: Decimal,
    cogs_kept_cny: Decimal,
    ad_gmv_cny: Decimal,
    ad_max_spend_cny: Decimal,
) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]:
    """The four daily ROI ratios of one aggregated day, from its components.

    The ratios are quotients of the components, so the components are the
    addable unit: sum them across shops first, then divide.  Averaging
    per-shop ratios would weigh a one-piece SPU like a hundred-piece one.

    This is the single owner of the arithmetic *and* of the "no solution"
    conditions, so the engine's daily read and a reader that re-derives the
    ratios from stored components cannot drift apart.
    """
    roi_real = None
    if spend_cny != 0:
        roi_real = nc_prime_cny / spend_cny
    breakeven_denom = nc_prime_cny - cogs_kept_cny
    roi_breakeven = None
    if spend_cny != 0 and breakeven_denom > 0:
        roi_breakeven = nc_prime_cny / breakeven_denom
    ad_system_actual_roi = None
    if spend_cny != 0:
        ad_system_actual_roi = ad_gmv_cny / spend_cny
    ad_system_breakeven_roi = None
    if ad_max_spend_cny > 0 and ad_gmv_cny > 0:
        ad_system_breakeven_roi = ad_gmv_cny / ad_max_spend_cny
    return (
        roi_real,
        roi_breakeven,
        ad_system_actual_roi,
        ad_system_breakeven_roi,
    )


@dataclass(frozen=True, slots=True)
class ScopeOverallRatios:
    """The scope-level ratios and the two ad-spend capacities of one scope.

    The same shape as the window totals: the ratios are quotients of the
    summed components, so the components are summed across SPUs and shops
    first and divided afterwards.
    """

    roi_real: Decimal | None
    roi_breakeven: Decimal | None
    ad_system_actual_roi: Decimal | None
    ad_system_breakeven_roi: Decimal | None
    ad_system_max_ad_spend_cny: Decimal
    ad_system_remaining_ad_spend_capacity_cny: Decimal


def scope_overall_ratios(
    *,
    net_revenue_cny: Decimal,
    strict_full_loss_cost_cny: Decimal,
    spend_cny: Decimal,
    cogs_kept_cny: Decimal,
    cogs_total_cny: Decimal,
    gmv_ad_cny: Decimal,
) -> ScopeOverallRatios:
    """The scope-level ratios of one aggregation scope, from its components.

    Same inputs, same arithmetic and the same "no solution" conditions as the
    window totals: the ratios are quotients of the summed components, so the
    components are summed across SPUs and shops first and divided afterwards.

    This is the single owner of the arithmetic, so the engine's window read
    and a reader that re-derives the ratios from stored components cannot
    drift apart.  The four ratios come from daily_roi_ratios, so the scope
    path and the daily path share one set of conditions.
    """

    nc_prime_cny = net_revenue_cny - strict_full_loss_cost_cny
    ad_system_max_ad_spend_cny = net_revenue_cny - cogs_total_cny
    (
        roi_real,
        roi_breakeven,
        ad_system_actual_roi,
        ad_system_breakeven_roi,
    ) = daily_roi_ratios(
        nc_prime_cny=nc_prime_cny,
        spend_cny=spend_cny,
        cogs_kept_cny=cogs_kept_cny,
        ad_gmv_cny=gmv_ad_cny,
        ad_max_spend_cny=ad_system_max_ad_spend_cny,
    )
    return ScopeOverallRatios(
        roi_real=roi_real,
        roi_breakeven=roi_breakeven,
        ad_system_actual_roi=ad_system_actual_roi,
        ad_system_breakeven_roi=ad_system_breakeven_roi,
        ad_system_max_ad_spend_cny=ad_system_max_ad_spend_cny,
        ad_system_remaining_ad_spend_capacity_cny=(
            ad_system_max_ad_spend_cny - spend_cny
        ),
    )


def unsettled_net(unsettled_sales_vnd: Decimal, confirmed_refund_vnd: Decimal,
                  fee_rate: Decimal, vnd_per_cny: Decimal) -> Decimal:
    return (unsettled_sales_vnd - confirmed_refund_vnd) * (1 - fee_rate) / vnd_per_cny
