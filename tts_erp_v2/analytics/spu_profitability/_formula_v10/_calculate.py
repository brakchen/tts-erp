"""单 SPU 的 v10 主计算入口。"""


from __future__ import annotations


from decimal import Decimal



from ._facts import calculate_order_metrics
from ._models import FormulaInput, FormulaOutput
from ._ratios import unsettled_net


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
