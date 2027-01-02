"""SPU 日级预聚合的共享口径函数：纯函数契约。

这些测试不连数据库：

* formula_input_from_sums 与引擎的 sum_spu_daily_facts 逐字段相等——读侧在 SQL
  里聚合出的每 SPU 合计与引擎求和同源，两者不会漂移；
* scope_overall_ratios 与窗口 totals 的算术、无解条件逐项相等；
* 它的四个比率与 daily_roi_ratios 逐项相等（同一套无解条件）。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from tts_erp_v2.analytics.spu_profitability import (
    CostSource,
    FxBasis,
    SpuDailyFacts,
    SpuDailySums,
    SpuFormulaConstants,
    calculate,
    daily_roi_ratios,
    formula_input_from_sums,
    scope_overall_ratios,
    sum_spu_daily_facts,
)

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]

# 1 USD = 10 CNY，1 CNY = 100 VND：期望值可以逐项手算复核。
USD_CNY = Decimal(10)
USD_VND = Decimal(1000)
UNIT_COST = Decimal(10)
FEE_RATE = Decimal("0.05")

DAY = date(2026, 9, 1)
NEXT_DAY = date(2026, 9, 2)
SPU_PK = 11
SHOP_PK = 3

FX = FxBasis(
    snapshot_id=1,
    usd_cny=USD_CNY,
    cny_usd=Decimal(1) / USD_CNY,
    usd_vnd=USD_VND,
    as_of=datetime(2026, 9, 2, 12, 0, tzinfo=UTC),
)

CONSTANTS = SpuFormulaConstants(
    spu_pk=SPU_PK,
    shop_pk=SHOP_PK,
    unit_cost_cny=UNIT_COST,
    cost_source=CostSource.PURCHASE_PRICE,
    unsettled_fee_rate=FEE_RATE,
    fee_source="shop_estimate",
)


def _fact(day: date, *, units: int, sales_vnd: int, spend_usd: int) -> SpuDailyFacts:
    """One (shop, SPU, day) slice of additive facts."""

    return SpuDailyFacts(
        shop_pk=SHOP_PK,
        spu_pk=SPU_PK,
        report_day=day,
        spend_usd=Decimal(spend_usd),
        ad_gmv_usd=Decimal(spend_usd * 10),
        ad_orders=2,
        order_count=3,
        settled_order_count=3,
        cancelled_orders=0,
        domestic_cancelled_orders=0,
        overseas_cancelled_orders=0,
        units_sold=units,
        strict_full_loss_cancelled_qty=0,
        strict_full_loss_qty=0,
        strict_full_loss_order_count=0,
        refund_order_count=1,
        refund_only_qty=1,
        refund_return_qty=0,
        refund_cancelled_qty=0,
        refund_cancelled_missing_lines=0,
        sales_vnd=Decimal(sales_vnd),
        settled_net_vnd=Decimal(sales_vnd),
        settled_sales_vnd=Decimal(sales_vnd),
        unsettled_sales_vnd=Decimal(0),
        confirmed_unsettled_refund_vnd=Decimal(0),
        refund_only_vnd=Decimal(sales_vnd // 10),
        refund_return_vnd=Decimal(0),
        refund_cancelled_vnd=Decimal(0),
        cancelled_sales_vnd=Decimal(0),
        has_ad_facts=True,
        has_sales_facts=True,
        has_row_status_facts=True,
        has_refund_facts=True,
    )


def _sums() -> SpuDailySums:
    """The window-level sums the daily table would aggregate to."""

    return SpuDailySums(
        spend_usd=Decimal(8),
        ad_gmv_usd=Decimal(80),
        ad_orders=4,
        order_count=6,
        settled_order_count=6,
        cancelled_orders=0,
        domestic_cancelled_orders=0,
        overseas_cancelled_orders=0,
        units_sold=14,
        strict_full_loss_cancelled_qty=0,
        strict_full_loss_qty=0,
        strict_full_loss_order_count=0,
        refund_order_count=2,
        refund_only_qty=2,
        refund_return_qty=0,
        refund_cancelled_qty=0,
        refund_cancelled_missing_lines=0,
        sales_vnd=Decimal(1_400_000),
        settled_net_vnd=Decimal(1_400_000),
        settled_sales_vnd=Decimal(1_400_000),
        unsettled_sales_vnd=Decimal(0),
        confirmed_unsettled_refund_vnd=Decimal(0),
        refund_only_vnd=Decimal(140_000),
        refund_return_vnd=Decimal(0),
        refund_cancelled_vnd=Decimal(0),
        cancelled_sales_vnd=Decimal(0),
    )


def test_formula_input_from_sums_matches_the_engine_sum() -> None:
    """读侧的合计与引擎求和同源：公式输入逐字段相等，输出也相等。"""

    facts = (
        _fact(DAY, units=10, sales_vnd=1_000_000, spend_usd=5),
        _fact(NEXT_DAY, units=4, sales_vnd=400_000, spend_usd=3),
    )
    engine = sum_spu_daily_facts(facts, constants=CONSTANTS, fx=FX)
    reader = formula_input_from_sums(_sums(), constants=CONSTANTS, fx=FX)
    assert reader == engine
    assert calculate(reader) == calculate(engine)


def test_scope_overall_ratios_matches_the_window_totals_arithmetic() -> None:
    """大盘口径的比率：NC' / spend 与保本、广告口径逐项手算复核。"""

    ratios = scope_overall_ratios(
        net_revenue_cny=Decimal(18000),
        strict_full_loss_cost_cny=Decimal(0),
        spend_cny=Decimal(90),
        cogs_kept_cny=Decimal(1800),
        cogs_total_cny=Decimal(1800),
        gmv_ad_cny=Decimal(1800),
    )
    # NC' = 18,000；18,000 / 90 = 200。
    assert ratios.roi_real == Decimal(200)
    # 保本分母 = NC' - 保留货本 = 18,000 - 1,800 = 16,200。
    assert ratios.roi_breakeven == Decimal(18000) / Decimal(16200)
    # 广告实际 ROI = 归因 GMV / 广告消耗 = 1,800 / 90 = 20。
    assert ratios.ad_system_actual_roi == Decimal(20)
    # 广告保本上限消耗 = 净收入 - 全部货本 = 16,200。
    assert ratios.ad_system_breakeven_roi == Decimal(1800) / Decimal(16200)
    assert ratios.ad_system_max_ad_spend_cny == Decimal(16200)
    # 剩余可用消耗 = 上限 - 已消耗。
    assert ratios.ad_system_remaining_ad_spend_capacity_cny == Decimal(16110)


def test_scope_overall_ratios_keeps_the_no_solution_conditions() -> None:
    """没有广告消耗时三个比率无解；保本分母不为正时保本无解。"""

    empty = scope_overall_ratios(
        net_revenue_cny=Decimal(0),
        strict_full_loss_cost_cny=Decimal(0),
        spend_cny=Decimal(0),
        cogs_kept_cny=Decimal(0),
        cogs_total_cny=Decimal(0),
        gmv_ad_cny=Decimal(0),
    )
    assert empty.roi_real is None
    assert empty.roi_breakeven is None
    assert empty.ad_system_actual_roi is None
    assert empty.ad_system_breakeven_roi is None
    assert empty.ad_system_max_ad_spend_cny == Decimal(0)
    assert empty.ad_system_remaining_ad_spend_capacity_cny == Decimal(0)

    # 保本分母 = NC' - 保留货本 = 0，不大于 0：保本无解，其余比率各自有解。
    capped = scope_overall_ratios(
        net_revenue_cny=Decimal(100),
        strict_full_loss_cost_cny=Decimal(0),
        spend_cny=Decimal(50),
        cogs_kept_cny=Decimal(100),
        cogs_total_cny=Decimal(100),
        gmv_ad_cny=Decimal(200),
    )
    assert capped.roi_real == Decimal(2)
    assert capped.roi_breakeven is None
    assert capped.ad_system_actual_roi == Decimal(4)
    # 广告保本上限消耗 = 净收入 - 全部货本 = 0，不大于 0：广告保本同样无解。
    # （引擎的窗口 totals 用的是同一条判据，见 _formula_v10.py 的
    #   `if ad_system_max_ad_spend > 0 and money_total["gmv_ad"] > 0`。）
    assert capped.ad_system_max_ad_spend_cny == Decimal(0)
    assert capped.ad_system_breakeven_roi is None

    # 归因 GMV 为 0：广告保本无解，即使上限消耗为正。
    no_gmv = scope_overall_ratios(
        net_revenue_cny=Decimal(100),
        strict_full_loss_cost_cny=Decimal(0),
        spend_cny=Decimal(50),
        cogs_kept_cny=Decimal(10),
        cogs_total_cny=Decimal(10),
        gmv_ad_cny=Decimal(0),
    )
    assert no_gmv.ad_system_actual_roi == Decimal(0)
    assert no_gmv.ad_system_breakeven_roi is None


def test_scope_overall_ratios_shares_the_daily_ratio_conditions() -> None:
    """大盘口径与按天口径共用同一套无解条件（daily_roi_ratios 是同一个 owner）。"""

    cases = (
        {
            "net_revenue_cny": Decimal(18000),
            "strict_full_loss_cost_cny": Decimal(0),
            "spend_cny": Decimal(90),
            "cogs_kept_cny": Decimal(1800),
            "cogs_total_cny": Decimal(1800),
            "gmv_ad_cny": Decimal(1800),
        },
        {
            "net_revenue_cny": Decimal(0),
            "strict_full_loss_cost_cny": Decimal(0),
            "spend_cny": Decimal(0),
            "cogs_kept_cny": Decimal(0),
            "cogs_total_cny": Decimal(0),
            "gmv_ad_cny": Decimal(0),
        },
        {
            "net_revenue_cny": Decimal(100),
            "strict_full_loss_cost_cny": Decimal(0),
            "spend_cny": Decimal(50),
            "cogs_kept_cny": Decimal(100),
            "cogs_total_cny": Decimal(100),
            "gmv_ad_cny": Decimal(0),
        },
    )
    for case in cases:
        scope = scope_overall_ratios(**case)
        daily = daily_roi_ratios(
            nc_prime_cny=(
                case["net_revenue_cny"] - case["strict_full_loss_cost_cny"]
            ),
            spend_cny=case["spend_cny"],
            cogs_kept_cny=case["cogs_kept_cny"],
            ad_gmv_cny=case["gmv_ad_cny"],
            ad_max_spend_cny=case["net_revenue_cny"] - case["cogs_total_cny"],
        )
        assert scope.roi_real == daily[0]
        assert scope.roi_breakeven == daily[1]
        assert scope.ad_system_actual_roi == daily[2]
        assert scope.ad_system_breakeven_roi == daily[3]
