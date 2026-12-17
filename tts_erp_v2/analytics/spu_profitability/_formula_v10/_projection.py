"""预计利润投影计算。"""


from __future__ import annotations


from decimal import Decimal

from tts_erp_v2.analytics.spu_profitability._types import (
    ProjectionStatus,
)


from ._models import ProjectionInput, ProjectionOutput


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
