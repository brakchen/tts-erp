"""Pure v10 SPU profitability formula.

No SQL, HTTP, formatting, or clock access belongs here.  Keeping the formula pure
makes the business rubric independently testable while the enclosing deep module
retains ownership of facts and persistence details.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from tts_erp_v2.analytics.spu_profitability._types import (
    FxBasis,
    ProjectionStatus,
    SpuDailyFacts,
    SpuFormulaConstants,
)


@dataclass(frozen=True, slots=True)
class FormulaInput:
    spend_usd: Decimal
    ad_gmv_usd: Decimal
    ad_orders: int
    order_count: int
    cancelled_orders: int
    domestic_cancelled_orders: int
    overseas_cancelled_orders: int
    units_sold: int
    strict_full_loss_cancelled_qty: int
    strict_full_loss_qty: int
    refund_order_count: int
    strict_full_loss_order_count: int
    refund_only_qty: int
    refund_return_qty: int
    sales_vnd: Decimal
    settled_net_vnd: Decimal
    settled_sales_vnd: Decimal
    unsettled_sales_vnd: Decimal
    confirmed_unsettled_refund_vnd: Decimal
    refund_only_vnd: Decimal
    refund_return_vnd: Decimal
    refund_cancelled_vnd: Decimal
    cancelled_sales_vnd: Decimal
    unit_cost_cny: Decimal
    usd_cny: Decimal
    usd_vnd: Decimal
    unsettled_fee_rate: Decimal


@dataclass(frozen=True, slots=True)
class FormulaOutput:
    unit_cost_cny: Decimal
    spend_cny: Decimal
    ad_gmv_cny: Decimal
    sales_cny: Decimal
    effective_sales_cny: Decimal
    total_orders: int
    effective_order_count: int
    effective_order_rate: Decimal | None
    refund_order_count: int
    strict_full_loss_order_count: int
    settled_net_cny: Decimal
    settled_sales_cny: Decimal
    unsettled_sales_cny: Decimal
    refund_only_cny: Decimal
    refund_return_cny: Decimal
    refund_net_cny: Decimal
    refund_cancelled_cny: Decimal
    cancelled_sales_cny: Decimal
    net_revenue_cny: Decimal
    unsettled_net_cny: Decimal
    cogs_sold_cny: Decimal
    strict_full_loss_cancelled_cogs_cny: Decimal
    cogs_all_cny: Decimal
    cogs_kept_cny: Decimal
    platform_fee_cny: Decimal
    strict_full_loss_cost_cny: Decimal
    net_profit_cny: Decimal
    roi_real: Decimal | None
    roi_breakeven: Decimal | None
    ad_system_actual_roi: Decimal | None
    ad_system_breakeven_roi: Decimal | None
    ad_system_max_ad_spend_cny: Decimal
    ad_system_remaining_ad_spend_capacity_cny: Decimal
    cpa_cny: Decimal | None
    roi_l0: Decimal | None
    refund_rate: Decimal | None
    refund_amount_rate: Decimal | None
    refund_rate_qty: Decimal | None
    cancel_rate: Decimal | None
    strict_full_loss_rate: Decimal | None
    strict_full_loss_qty_rate: Decimal | None
    gmv_sales_cny: Decimal


@dataclass(frozen=True, slots=True)
class ProjectionInput:
    """Date-scoped facts for projecting only the unsettled order cohort."""

    projection_basis_order_count: int
    projection_basis_qty: Decimal
    projection_basis_sales_cny: Decimal
    projection_basis_refund_amount_cny: Decimal
    projection_terminal_basis_order_count: int
    projection_terminal_basis_sales_cny: Decimal
    projection_terminal_full_loss_sales_cny: Decimal
    projection_terminal_full_loss_order_count: int
    projection_terminal_full_loss_qty: Decimal
    projection_completed_basis_order_count: int
    projection_completed_full_loss_order_count: int
    projection_delivered_basis_order_count: int
    projection_delivered_full_loss_order_count: int
    unsettled_order_count: int
    confirmed_unsettled_full_loss_order_count: int
    confirmed_unsettled_full_loss_qty: Decimal
    unresolved_unsettled_order_count: int
    full_loss_exposure_unsettled_order_count: int
    confirmed_full_loss_exposure_order_count: int
    confirmed_full_loss_exposure_qty: Decimal
    unresolved_full_loss_exposure_order_count: int
    unresolved_full_loss_exposure_qty: Decimal
    unresolved_full_loss_exposure_cogs_cny: Decimal
    unsettled_sales_after_fee_cny: Decimal
    full_loss_exposure_unsettled_sales_after_fee_cny: Decimal
    confirmed_unsettled_refund_after_fee_cny: Decimal
    confirmed_full_loss_exposure_refund_after_fee_cny: Decimal
    unresolved_unsettled_qty: Decimal
    unresolved_unsettled_sales_after_fee_cny: Decimal
    unresolved_unsettled_cogs_cny: Decimal
    settled_net_cny: Decimal
    observed_full_loss_qty: Decimal
    observed_full_loss_cost_cny: Decimal
    current_unsettled_net_cny: Decimal
    current_cogs_kept_cny: Decimal
    cogs_total_cny: Decimal
    spend_cny: Decimal
    ad_gmv_cny: Decimal
    current_net_revenue_cny: Decimal
    current_net_profit_cny: Decimal


@dataclass(frozen=True, slots=True)
class ProjectionOutput:
    status: ProjectionStatus
    refund_amount_rate: Decimal | None
    completed_full_loss_rate: Decimal | None
    delivered_full_loss_rate: Decimal | None
    projected_future_refund_amount_cny: Decimal | None
    projected_terminal_refund_amount_cny: Decimal | None
    projected_future_full_loss_order_count: Decimal | None
    projected_future_full_loss_qty: Decimal | None
    projected_terminal_full_loss_qty: Decimal | None
    projected_full_loss_cost_cny: Decimal | None
    projected_unsettled_net_cny: Decimal | None
    projected_net_revenue_cny: Decimal | None
    projected_net_profit_cny: Decimal | None
    projected_roi_real: Decimal | None
    projected_roi_breakeven: Decimal | None
    projected_nc_prime_cny: Decimal | None
    projected_cogs_kept_cny: Decimal | None
    projected_ad_gmv_cny: Decimal | None
    projected_ad_system_actual_roi: Decimal | None
    projected_ad_system_max_ad_spend_cny: Decimal | None
    projected_ad_system_breakeven_roi: Decimal | None


@dataclass(frozen=True, slots=True)
class OrderMetrics:
    """Canonical order-dimension metrics shared by SPU rows and the dashboard."""

    total_orders: int
    effective_order_count: int
    effective_order_rate: Decimal | None
    refund_order_count: int
    strict_full_loss_order_count: int
    refund_rate: Decimal | None
    strict_full_loss_rate: Decimal | None
    cancel_rate: Decimal | None


@dataclass(frozen=True, slots=True)
class SpuDailySums:
    """One SPU's window-level sums of its daily additive facts.

    The v10 formula is linear in these inputs, so the window value of one SPU
    is the sum of its daily values.  The sums are therefore the unit the
    daily pre-aggregation table stores: one row per (shop, SPU, day), summed
    by the database before the formula runs.

    Every amount keeps its native currency (VND for sales and refunds, USD
    for ad spend) and every count stays an integer; the per-SPU unit cost and
    the per-shop fee rate are not day-scoped and are not part of the sums.
    """

    spend_usd: Decimal
    ad_gmv_usd: Decimal
    ad_orders: int
    order_count: int
    settled_order_count: int
    cancelled_orders: int
    domestic_cancelled_orders: int
    overseas_cancelled_orders: int
    units_sold: int
    strict_full_loss_cancelled_qty: int
    strict_full_loss_qty: int
    strict_full_loss_order_count: int
    refund_order_count: int
    refund_only_qty: int
    refund_return_qty: int
    refund_cancelled_qty: int
    refund_cancelled_missing_lines: int
    sales_vnd: Decimal
    settled_net_vnd: Decimal
    settled_sales_vnd: Decimal
    unsettled_sales_vnd: Decimal
    confirmed_unsettled_refund_vnd: Decimal
    refund_only_vnd: Decimal
    refund_return_vnd: Decimal
    refund_cancelled_vnd: Decimal
    cancelled_sales_vnd: Decimal


def formula_input_from_sums(
    sums: SpuDailySums,
    *,
    constants: SpuFormulaConstants,
    fx: FxBasis,
) -> FormulaInput:
    """The window-level formula input of one SPU, from its summed daily facts.

    One owner for the mapping from summed facts to formula inputs: the
    engine's own sum_spu_daily_facts and a reader that sums the daily
    pre-aggregation rows in SQL both go through here, so the two cannot
    drift apart.
    """

    return FormulaInput(
        spend_usd=sums.spend_usd,
        ad_gmv_usd=sums.ad_gmv_usd,
        ad_orders=sums.ad_orders,
        order_count=sums.order_count,
        cancelled_orders=sums.cancelled_orders,
        domestic_cancelled_orders=sums.domestic_cancelled_orders,
        overseas_cancelled_orders=sums.overseas_cancelled_orders,
        units_sold=sums.units_sold,
        strict_full_loss_cancelled_qty=sums.strict_full_loss_cancelled_qty,
        strict_full_loss_qty=sums.strict_full_loss_qty,
        strict_full_loss_order_count=sums.strict_full_loss_order_count,
        refund_order_count=sums.refund_order_count,
        refund_only_qty=sums.refund_only_qty,
        refund_return_qty=sums.refund_return_qty,
        sales_vnd=sums.sales_vnd,
        settled_net_vnd=sums.settled_net_vnd,
        settled_sales_vnd=sums.settled_sales_vnd,
        unsettled_sales_vnd=sums.unsettled_sales_vnd,
        confirmed_unsettled_refund_vnd=sums.confirmed_unsettled_refund_vnd,
        refund_only_vnd=sums.refund_only_vnd,
        refund_return_vnd=sums.refund_return_vnd,
        refund_cancelled_vnd=sums.refund_cancelled_vnd,
        cancelled_sales_vnd=sums.cancelled_sales_vnd,
        unit_cost_cny=constants.unit_cost_cny,
        usd_cny=fx.usd_cny,
        usd_vnd=fx.usd_vnd,
        unsettled_fee_rate=constants.unsettled_fee_rate,
    )


def sum_spu_daily_facts(
    facts: Iterable[SpuDailyFacts],
    *,
    constants: SpuFormulaConstants,
    fx: FxBasis,
) -> FormulaInput:
    """Sum one SPU's daily facts into its window-level formula input.

    The v10 formula is linear in its additive inputs, so the window value is
    the sum of the daily values; only the ratios and the per-day rates are
    derived later, from the summed inputs.  The per-SPU unit cost and the
    per-shop fee rate are not day-scoped and are supplied by the caller, so
    this helper never converts currency and never computes a formula output.
    """

    spend_usd = Decimal(0)
    ad_gmv_usd = Decimal(0)
    ad_orders = 0
    order_count = 0
    settled_order_count = 0
    cancelled_orders = 0
    domestic_cancelled_orders = 0
    overseas_cancelled_orders = 0
    units_sold = 0
    strict_full_loss_cancelled_qty = 0
    strict_full_loss_qty = 0
    strict_full_loss_order_count = 0
    refund_order_count = 0
    refund_only_qty = 0
    refund_return_qty = 0
    refund_cancelled_qty = 0
    refund_cancelled_missing_lines = 0
    sales_vnd = Decimal(0)
    settled_net_vnd = Decimal(0)
    settled_sales_vnd = Decimal(0)
    unsettled_sales_vnd = Decimal(0)
    confirmed_unsettled_refund_vnd = Decimal(0)
    refund_only_vnd = Decimal(0)
    refund_return_vnd = Decimal(0)
    refund_cancelled_vnd = Decimal(0)
    cancelled_sales_vnd = Decimal(0)

    for fact in facts:
        spend_usd += fact.spend_usd
        ad_gmv_usd += fact.ad_gmv_usd
        ad_orders += fact.ad_orders
        order_count += fact.order_count
        settled_order_count += fact.settled_order_count
        cancelled_orders += fact.cancelled_orders
        domestic_cancelled_orders += fact.domestic_cancelled_orders
        overseas_cancelled_orders += fact.overseas_cancelled_orders
        units_sold += fact.units_sold
        strict_full_loss_cancelled_qty += fact.strict_full_loss_cancelled_qty
        strict_full_loss_qty += fact.strict_full_loss_qty
        strict_full_loss_order_count += fact.strict_full_loss_order_count
        refund_order_count += fact.refund_order_count
        refund_only_qty += fact.refund_only_qty
        refund_return_qty += fact.refund_return_qty
        refund_cancelled_qty += fact.refund_cancelled_qty
        refund_cancelled_missing_lines += fact.refund_cancelled_missing_lines
        sales_vnd += fact.sales_vnd
        settled_net_vnd += fact.settled_net_vnd
        settled_sales_vnd += fact.settled_sales_vnd
        unsettled_sales_vnd += fact.unsettled_sales_vnd
        confirmed_unsettled_refund_vnd += fact.confirmed_unsettled_refund_vnd
        refund_only_vnd += fact.refund_only_vnd
        refund_return_vnd += fact.refund_return_vnd
        refund_cancelled_vnd += fact.refund_cancelled_vnd
        cancelled_sales_vnd += fact.cancelled_sales_vnd

    return formula_input_from_sums(
        SpuDailySums(
            spend_usd=spend_usd,
            ad_gmv_usd=ad_gmv_usd,
            ad_orders=ad_orders,
            order_count=order_count,
            settled_order_count=settled_order_count,
            cancelled_orders=cancelled_orders,
            domestic_cancelled_orders=domestic_cancelled_orders,
            overseas_cancelled_orders=overseas_cancelled_orders,
            units_sold=units_sold,
            strict_full_loss_cancelled_qty=strict_full_loss_cancelled_qty,
            strict_full_loss_qty=strict_full_loss_qty,
            strict_full_loss_order_count=strict_full_loss_order_count,
            refund_order_count=refund_order_count,
            refund_only_qty=refund_only_qty,
            refund_return_qty=refund_return_qty,
            refund_cancelled_qty=refund_cancelled_qty,
            refund_cancelled_missing_lines=refund_cancelled_missing_lines,
            sales_vnd=sales_vnd,
            settled_net_vnd=settled_net_vnd,
            settled_sales_vnd=settled_sales_vnd,
            unsettled_sales_vnd=unsettled_sales_vnd,
            confirmed_unsettled_refund_vnd=confirmed_unsettled_refund_vnd,
            refund_only_vnd=refund_only_vnd,
            refund_return_vnd=refund_return_vnd,
            refund_cancelled_vnd=refund_cancelled_vnd,
            cancelled_sales_vnd=cancelled_sales_vnd,
        ),
        constants=constants,
        fx=fx,
    )


def spu_enters_scope(facts: Iterable[SpuDailyFacts]) -> bool:
    """Whether one SPU keeps a row in the profitability scope.

    The window path drops a SPU only when it has no ad, sales, row-status or
    refund fact at all and counts no strict full-loss order.  A scope that
    includes inactive catalog rows keeps every SPU and never consults this
    predicate.
    """

    for fact in facts:
        if (
            fact.has_ad_facts
            or fact.has_sales_facts
            or fact.has_row_status_facts
            or fact.has_refund_facts
            or fact.strict_full_loss_order_count > 0
        ):
            return True
    return False


def scope_rows(
    selected_pks: Iterable[int],
    facts: Iterable[SpuDailyFacts],
    *,
    include_without_activity: bool,
) -> tuple[int, ...]:
    """The SPUs that keep a row in the scope, derived from the daily facts.

    The window path drops a SPU only when it has no ad, sales, row-status or
    refund fact at all and counts no strict full-loss order.  A scope that
    includes inactive catalog rows keeps every catalog SPU and never consults
    that rule.  The row count of the scope is the length of this tuple.
    """

    if include_without_activity:
        return tuple(selected_pks)
    facts_by_spu: dict[int, list[SpuDailyFacts]] = defaultdict(list)
    for fact in facts:
        facts_by_spu[fact.spu_pk].append(fact)
    return tuple(
        pk for pk in selected_pks if spu_enters_scope(facts_by_spu.get(pk, []))
    )


def order_rate(numerator: int, total_orders: int) -> Decimal | None:
    return Decimal(numerator) / Decimal(total_orders) if total_orders > 0 else None


def calculate_order_metrics(
    *,
    order_count: int,
    cancelled_orders: int,
    domestic_cancelled_orders: int,
    strict_full_loss_order_count: int,
    refund_order_count: int,
) -> OrderMetrics:
    """Apply the v10 order funnel definitions at any aggregation scope."""

    total_orders = order_count + cancelled_orders
    effective_order_count = max(0, order_count - refund_order_count)

    def rate(numerator: int) -> Decimal | None:
        return order_rate(numerator, total_orders)

    return OrderMetrics(
        total_orders=total_orders,
        effective_order_count=effective_order_count,
        effective_order_rate=rate(effective_order_count),
        refund_order_count=refund_order_count,
        strict_full_loss_order_count=strict_full_loss_order_count,
        refund_rate=rate(refund_order_count),
        strict_full_loss_rate=rate(strict_full_loss_order_count),
        cancel_rate=rate(domestic_cancelled_orders),
    )


def calculate_projection(inputs: ProjectionInput) -> ProjectionOutput:
    """Project the unsettled, undelivered cohort from delivered-sample outcomes.

    The driving sample cohort is paid orders with delivery evidence (order
    status DELIVERED/COMPLETED, shipment DELIVERED, delivered_at, or tracking
    50101), whether already settled or still awaiting settlement. Full loss
    means a terminal logistics loss, a full refund after the goods reached
    overseas/delivery, or a completed return-and-refund (RETURN_AND_REFUND)
    case, restricted to the same delivered cohort. The resulting order rate drives both the expected lost orders and risk-cohort revenue;
    confirmed outcomes are subtracted so only the future increment remains.
    Existing COGS and ad spend stay in current profit and are never deducted a
    second time. The completed-cohort rate is still computed as a legacy wire
    compatibility field.
    """

    has_reliable_sample = inputs.projection_delivered_basis_order_count > 0
    refund_amount_rate: Decimal | None = None
    completed_full_loss_rate: Decimal | None = None
    delivered_full_loss_rate: Decimal | None = None
    if inputs.projection_terminal_basis_sales_cny > 0:
        refund_amount_rate = min(
            Decimal(1),
            max(
                Decimal(0),
                inputs.projection_terminal_full_loss_sales_cny
                / inputs.projection_terminal_basis_sales_cny,
            ),
        )
    if inputs.projection_completed_basis_order_count > 0:
        completed_full_loss_rate = min(
            Decimal(1),
            max(
                Decimal(0),
                Decimal(inputs.projection_completed_full_loss_order_count)
                / Decimal(inputs.projection_completed_basis_order_count),
            ),
        )
    if has_reliable_sample:
        delivered_full_loss_rate = min(
            Decimal(1),
            max(
                Decimal(0),
                Decimal(inputs.projection_delivered_full_loss_order_count)
                / Decimal(inputs.projection_delivered_basis_order_count),
            ),
        )
    current_nc_prime = (
        inputs.current_net_revenue_cny - inputs.observed_full_loss_cost_cny
    )
    current_ad_max_spend = inputs.current_net_revenue_cny - inputs.cogs_total_cny

    if inputs.full_loss_exposure_unsettled_order_count <= 0:
        projected_roi_real = (
            current_nc_prime / inputs.spend_cny if inputs.spend_cny != 0 else None
        )
        breakeven_denom = current_nc_prime - inputs.current_cogs_kept_cny
        projected_roi_breakeven = None
        if inputs.spend_cny != 0 and breakeven_denom > 0:
            projected_roi_breakeven = current_nc_prime / breakeven_denom
        projected_ad_system_actual_roi = (
            inputs.ad_gmv_cny / inputs.spend_cny
            if inputs.spend_cny != 0
            else None
        )
        projected_ad_system_breakeven_roi = None
        if current_ad_max_spend > 0 and inputs.ad_gmv_cny > 0:
            projected_ad_system_breakeven_roi = (
                inputs.ad_gmv_cny / current_ad_max_spend
            )
        return ProjectionOutput(
            status=ProjectionStatus.NO_UNSETTLED_ORDERS,
            refund_amount_rate=refund_amount_rate,
            completed_full_loss_rate=completed_full_loss_rate,
            delivered_full_loss_rate=delivered_full_loss_rate,
            projected_future_refund_amount_cny=Decimal(0),
            projected_terminal_refund_amount_cny=Decimal(0),
            projected_future_full_loss_order_count=Decimal(0),
            projected_future_full_loss_qty=Decimal(0),
            projected_terminal_full_loss_qty=inputs.observed_full_loss_qty,
            projected_full_loss_cost_cny=inputs.observed_full_loss_cost_cny,
            projected_unsettled_net_cny=Decimal(0),
            projected_net_revenue_cny=inputs.current_net_revenue_cny,
            projected_net_profit_cny=inputs.current_net_profit_cny,
            projected_roi_real=projected_roi_real,
            projected_roi_breakeven=projected_roi_breakeven,
            projected_nc_prime_cny=current_nc_prime,
            projected_cogs_kept_cny=inputs.current_cogs_kept_cny,
            projected_ad_gmv_cny=inputs.ad_gmv_cny,
            projected_ad_system_actual_roi=projected_ad_system_actual_roi,
            projected_ad_system_max_ad_spend_cny=current_ad_max_spend,
            projected_ad_system_breakeven_roi=(
                projected_ad_system_breakeven_roi
            ),
        )

    if not has_reliable_sample:
        return ProjectionOutput(
            status=ProjectionStatus.INSUFFICIENT_SAMPLE,
            refund_amount_rate=refund_amount_rate,
            completed_full_loss_rate=completed_full_loss_rate,
            delivered_full_loss_rate=delivered_full_loss_rate,
            projected_future_refund_amount_cny=None,
            projected_terminal_refund_amount_cny=None,
            projected_future_full_loss_order_count=None,
            projected_future_full_loss_qty=None,
            projected_terminal_full_loss_qty=None,
            projected_full_loss_cost_cny=None,
            projected_unsettled_net_cny=None,
            projected_net_revenue_cny=None,
            projected_net_profit_cny=None,
            projected_roi_real=None,
            projected_roi_breakeven=None,
            projected_nc_prime_cny=None,
            projected_cogs_kept_cny=None,
            projected_ad_gmv_cny=None,
            projected_ad_system_actual_roi=None,
            projected_ad_system_max_ad_spend_cny=None,
            projected_ad_system_breakeven_roi=None,
        )

    assert delivered_full_loss_rate is not None
    expected_exposure_refund = (
        inputs.full_loss_exposure_unsettled_sales_after_fee_cny
        * delivered_full_loss_rate
    )
    projected_exposure_refund = min(
        inputs.full_loss_exposure_unsettled_sales_after_fee_cny,
        max(
            expected_exposure_refund,
            inputs.confirmed_full_loss_exposure_refund_after_fee_cny,
        ),
    )
    projected_future_refund = max(
        Decimal(0),
        projected_exposure_refund
        - inputs.confirmed_full_loss_exposure_refund_after_fee_cny,
    )
    projected_terminal_refund = min(
        inputs.unsettled_sales_after_fee_cny,
        inputs.confirmed_unsettled_refund_after_fee_cny
        + projected_future_refund,
    )
    projected_unsettled_net = (
        inputs.unsettled_sales_after_fee_cny - projected_terminal_refund
    )

    expected_terminal_full_loss_orders = (
        Decimal(inputs.full_loss_exposure_unsettled_order_count)
        * delivered_full_loss_rate
    )
    projected_future_full_loss_orders = min(
        Decimal(inputs.unresolved_full_loss_exposure_order_count),
        max(
            Decimal(0),
            expected_terminal_full_loss_orders
            - Decimal(inputs.confirmed_full_loss_exposure_order_count),
        ),
    )
    expected_terminal_full_loss_qty = (
        inputs.confirmed_full_loss_exposure_qty
        + inputs.unresolved_full_loss_exposure_qty
    ) * delivered_full_loss_rate
    projected_future_full_loss_qty = min(
        inputs.unresolved_full_loss_exposure_qty,
        max(
            Decimal(0),
            expected_terminal_full_loss_qty
            - inputs.confirmed_full_loss_exposure_qty,
        ),
    )
    projected_terminal_full_loss_qty = (
        inputs.observed_full_loss_qty + projected_future_full_loss_qty
    )
    average_unresolved_unit_cost = (
        inputs.unresolved_full_loss_exposure_cogs_cny
        / inputs.unresolved_full_loss_exposure_qty
        if inputs.unresolved_full_loss_exposure_qty > 0
        else Decimal(0)
    )
    projected_future_full_loss_cost = (
        projected_future_full_loss_qty * average_unresolved_unit_cost
    )
    projected_full_loss_cost = (
        inputs.observed_full_loss_cost_cny + projected_future_full_loss_cost
    )

    unsettled_net_delta = (
        projected_unsettled_net - inputs.current_unsettled_net_cny
    )
    projected_net_revenue = inputs.current_net_revenue_cny + unsettled_net_delta
    projected_net_profit = inputs.current_net_profit_cny + unsettled_net_delta
    projected_nc_prime = projected_net_revenue - projected_full_loss_cost
    projected_cogs_kept = max(
        Decimal(0),
        inputs.current_cogs_kept_cny - projected_future_full_loss_cost,
    )
    projected_roi_real = (
        projected_nc_prime / inputs.spend_cny if inputs.spend_cny != 0 else None
    )
    projected_roi_breakeven = None
    breakeven_denom = projected_nc_prime - projected_cogs_kept
    if inputs.spend_cny != 0 and breakeven_denom > 0:
        projected_roi_breakeven = projected_nc_prime / breakeven_denom

    # Terminal rejection risk is scoped to undelivered order sales. Ad-attributed
    # GMV is not mapped to that cohort, so applying the rate to all ad GMV would
    # understate the advertising numerator. Keep it unchanged until attribution
    # can be joined at order level.
    projected_ad_gmv = inputs.ad_gmv_cny
    projected_ad_system_actual_roi = (
        projected_ad_gmv / inputs.spend_cny if inputs.spend_cny != 0 else None
    )
    projected_ad_system_max_ad_spend = (
        projected_net_revenue - inputs.cogs_total_cny
    )
    projected_ad_system_breakeven_roi = None
    if projected_ad_system_max_ad_spend > 0 and projected_ad_gmv > 0:
        projected_ad_system_breakeven_roi = (
            projected_ad_gmv / projected_ad_system_max_ad_spend
        )

    return ProjectionOutput(
        status=ProjectionStatus.AVAILABLE,
        refund_amount_rate=refund_amount_rate,
        completed_full_loss_rate=completed_full_loss_rate,
        delivered_full_loss_rate=delivered_full_loss_rate,
        projected_future_refund_amount_cny=projected_future_refund,
        projected_terminal_refund_amount_cny=projected_terminal_refund,
        projected_future_full_loss_order_count=(
            projected_future_full_loss_orders
        ),
        projected_future_full_loss_qty=projected_future_full_loss_qty,
        projected_terminal_full_loss_qty=projected_terminal_full_loss_qty,
        projected_full_loss_cost_cny=projected_full_loss_cost,
        projected_unsettled_net_cny=projected_unsettled_net,
        projected_net_revenue_cny=projected_net_revenue,
        projected_net_profit_cny=projected_net_profit,
        projected_roi_real=projected_roi_real,
        projected_roi_breakeven=projected_roi_breakeven,
        projected_nc_prime_cny=projected_nc_prime,
        projected_cogs_kept_cny=projected_cogs_kept,
        projected_ad_gmv_cny=projected_ad_gmv,
        projected_ad_system_actual_roi=projected_ad_system_actual_roi,
        projected_ad_system_max_ad_spend_cny=(
            projected_ad_system_max_ad_spend
        ),
        projected_ad_system_breakeven_roi=(
            projected_ad_system_breakeven_roi
        ),
    )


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


def calculate(inputs: FormulaInput) -> FormulaOutput:
    """Calculate one SPU in CNY using the canonical v10 profitability rubric."""

    vnd_per_cny = inputs.usd_vnd / inputs.usd_cny
    unit_cost_cny = inputs.unit_cost_cny
    spend_cny = inputs.spend_usd * inputs.usd_cny
    ad_gmv_cny = inputs.ad_gmv_usd * inputs.usd_cny
    sales_cny = inputs.sales_vnd / vnd_per_cny
    settled_net_cny = inputs.settled_net_vnd / vnd_per_cny
    settled_sales_cny = inputs.settled_sales_vnd / vnd_per_cny
    unsettled_sales_cny = inputs.unsettled_sales_vnd / vnd_per_cny
    refund_only_cny = inputs.refund_only_vnd / vnd_per_cny
    refund_return_cny = inputs.refund_return_vnd / vnd_per_cny
    refund_net_cny = refund_only_cny + refund_return_cny
    effective_sales_cny = sales_cny - refund_net_cny
    refund_cancelled_cny = inputs.refund_cancelled_vnd / vnd_per_cny
    cancelled_sales_cny = inputs.cancelled_sales_vnd / vnd_per_cny

    order_metrics = calculate_order_metrics(
        order_count=inputs.order_count,
        cancelled_orders=inputs.cancelled_orders,
        domestic_cancelled_orders=inputs.domestic_cancelled_orders,
        strict_full_loss_order_count=inputs.strict_full_loss_order_count,
        refund_order_count=inputs.refund_order_count,
    )

    unsettled_net_cny = unsettled_net(inputs.unsettled_sales_vnd, inputs.confirmed_unsettled_refund_vnd,
                                     inputs.unsettled_fee_rate, vnd_per_cny)
    net_revenue_cny = settled_net_cny + unsettled_net_cny
    cogs_sold_cny = Decimal(inputs.units_sold) * unit_cost_cny
    strict_full_loss_cancelled_cogs_cny = (
        Decimal(inputs.strict_full_loss_cancelled_qty) * unit_cost_cny
    )
    cogs_all_cny = cogs_sold_cny + strict_full_loss_cancelled_cogs_cny
    platform_fee_cny = inputs.unsettled_fee_rate * unsettled_sales_cny
    strict_full_loss_cost_cny = Decimal(inputs.strict_full_loss_qty) * unit_cost_cny
    net_profit_cny = net_revenue_cny - cogs_all_cny - spend_cny

    roi_real = None
    if spend_cny != 0:
        roi_real = (net_revenue_cny - strict_full_loss_cost_cny) / spend_cny

    cogs_kept_cny = max(cogs_all_cny - strict_full_loss_cost_cny, Decimal(0))
    breakeven_denom = (net_revenue_cny - strict_full_loss_cost_cny) - cogs_kept_cny
    roi_breakeven = None
    if spend_cny != 0 and breakeven_denom > 0:
        roi_breakeven = (net_revenue_cny - strict_full_loss_cost_cny) / breakeven_denom

    cpa_cny = spend_cny / Decimal(inputs.ad_orders) if inputs.ad_orders else None
    # 广告系统实际 ROI 统一用 CNY 基数：分子分母同为 CNY 金额，
    # 与投影路径、窗口 totals、按天口径保持同一口径。
    ad_system_actual_roi = ad_gmv_cny / spend_cny if spend_cny != 0 else None

    # 广告后台口径使用广告归因 GMV 作为分子。当前系统尚未结构化录入
    # 退货运费、提现费、汇兑损失、包装耗材等结算外成本，因此这里给出的
    # 是“已知成本下限”估算；调用层必须通过状态与 warning 明示该限制。
    ad_system_max_ad_spend_cny = net_revenue_cny - cogs_all_cny
    ad_system_remaining_ad_spend_capacity_cny = ad_system_max_ad_spend_cny - spend_cny
    ad_system_breakeven_roi = None
    if ad_system_max_ad_spend_cny > 0 and ad_gmv_cny > 0:
        ad_system_breakeven_roi = ad_gmv_cny / ad_system_max_ad_spend_cny

    # roi_l0 是历史字段；保留为广告后台实际 ROI 的兼容别名。
    roi_l0 = ad_system_actual_roi

    # 退款件数率与严格全损件数率分别由各自的服务端事实计算。
    refund_amount_rate = refund_net_cny / sales_cny if sales_cny > 0 else None
    refund_rate_qty = (
        Decimal(inputs.refund_order_count) / Decimal(inputs.order_count)
        if inputs.order_count > 0
        else None
    )
    full_loss_denom = inputs.units_sold + inputs.strict_full_loss_cancelled_qty
    strict_full_loss_qty_rate = (
        Decimal(inputs.strict_full_loss_qty) / Decimal(full_loss_denom)
        if full_loss_denom > 0
        else None
    )

    return FormulaOutput(
        unit_cost_cny=unit_cost_cny,
        spend_cny=spend_cny,
        ad_gmv_cny=ad_gmv_cny,
        sales_cny=sales_cny,
        effective_sales_cny=effective_sales_cny,
        total_orders=order_metrics.total_orders,
        effective_order_count=order_metrics.effective_order_count,
        effective_order_rate=order_metrics.effective_order_rate,
        refund_order_count=order_metrics.refund_order_count,
        strict_full_loss_order_count=order_metrics.strict_full_loss_order_count,
        settled_net_cny=settled_net_cny,
        settled_sales_cny=settled_sales_cny,
        unsettled_sales_cny=unsettled_sales_cny,
        refund_only_cny=refund_only_cny,
        refund_return_cny=refund_return_cny,
        refund_net_cny=refund_net_cny,
        refund_cancelled_cny=refund_cancelled_cny,
        cancelled_sales_cny=cancelled_sales_cny,
        net_revenue_cny=net_revenue_cny,
        unsettled_net_cny=unsettled_net_cny,
        cogs_sold_cny=cogs_sold_cny,
        strict_full_loss_cancelled_cogs_cny=strict_full_loss_cancelled_cogs_cny,
        cogs_all_cny=cogs_all_cny,
        cogs_kept_cny=cogs_kept_cny,
        platform_fee_cny=platform_fee_cny,
        strict_full_loss_cost_cny=strict_full_loss_cost_cny,
        net_profit_cny=net_profit_cny,
        roi_real=roi_real,
        roi_breakeven=roi_breakeven,
        ad_system_actual_roi=ad_system_actual_roi,
        ad_system_breakeven_roi=ad_system_breakeven_roi,
        ad_system_max_ad_spend_cny=ad_system_max_ad_spend_cny,
        ad_system_remaining_ad_spend_capacity_cny=(
            ad_system_remaining_ad_spend_capacity_cny
        ),
        cpa_cny=cpa_cny,
        roi_l0=roi_l0,
        refund_rate=order_metrics.refund_rate,
        refund_amount_rate=refund_amount_rate,
        refund_rate_qty=refund_rate_qty,
        cancel_rate=order_metrics.cancel_rate,
        strict_full_loss_rate=order_metrics.strict_full_loss_rate,
        strict_full_loss_qty_rate=strict_full_loss_qty_rate,
        gmv_sales_cny=sales_cny + cancelled_sales_cny,
    )
