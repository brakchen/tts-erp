"""把日维度事实按 SPU 累加成公式输入，并判定范围准入与订单指标。"""


from __future__ import annotations


from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal

from tts_erp_v2.analytics.spu_profitability._types import (
    FxBasis,
    SpuDailyFacts,
    SpuFormulaConstants,
)


from ._models import FormulaInput, OrderMetrics, SpuDailySums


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


def order_rate(numerator: int, total: int) -> Decimal | None:
    return Decimal(numerator) / Decimal(total) if total > 0 else None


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
