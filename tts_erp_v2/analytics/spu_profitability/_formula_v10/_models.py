"""v10 公式的输入/输出与订单指标数据契约。"""


from __future__ import annotations


from dataclasses import dataclass
from decimal import Decimal

from tts_erp_v2.analytics.spu_profitability._types import (
    ProjectionStatus,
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
