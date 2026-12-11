"""按天四个 ROI 的引擎口径测试。

这些测试不连数据库：构造与 SQL 列名一致的假事实行，驱动真实的 v10 公式与
按天汇总，断言四个 ROI 的分子分母口径、无解条件、逐 (SPU, 天) 截断，以及
"传入真实广告/全损输入不改变日净利"这条不变量。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text

from tests.support.spu_projection_scope_counts import _SQL_ROI_PROJECTION_SCOPE_COUNTS
from tts_erp_v2.analytics.spu_profitability import (
    DailyNetProfit,
    DailyRoi,
    ProfitScope,
    _context,
    _daily_facts,
    _query_reader,
    _selection,
    _sql,
    read_daily_net_profit_in_snapshot,
    read_daily_profit_and_roi_in_snapshot,
    read_daily_roi_in_snapshot,
)
from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    FormulaInput,
    calculate,
)
from tts_erp_v2.analytics.spu_profitability._types import FxBasis, ShopFeeRateEntry

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]

# 1 USD = 10 CNY，1 CNY = 100 VND：期望值可以逐项手算复核。
USD_CNY = Decimal(10)
USD_VND = Decimal(1000)
UNIT_COST = Decimal(10)
FEE_RATE = Decimal(0)

DAY_1 = date(2026, 9, 1)
DAY_2 = date(2026, 9, 2)
DAY_3 = date(2026, 9, 3)

SPU_A = 11
SPU_B = 22


def _sales_row(spu_pk: int, day: date, *, units_sold: int, sales_vnd: int) -> dict:
    """一行 `_SQL_ROI_SALES_DAILY` 事实（全部已结算，无未结算退款）。"""
    return {
        "spu_pk": spu_pk,
        "report_day": day,
        "order_count": 1,
        "units_sold": units_sold,
        "sales_vnd": Decimal(sales_vnd),
        "settled_net_vnd": Decimal(sales_vnd),
        "settled_sales_vnd": Decimal(sales_vnd),
        "unsettled_sales_vnd": Decimal(0),
        "confirmed_unsettled_refund_vnd": Decimal(0),
        "settled_order_count": 1,
    }


def _ad_row(
    spu_pk: int, day: date, *, spend_usd: int, ad_gmv_usd: int, ad_orders: int
) -> dict:
    """一行 `_SQL_ROI_AD_DAILY` 事实。"""
    return {
        "spu_pk": spu_pk,
        "report_day": day,
        "spend_usd": Decimal(spend_usd),
        "ad_gmv_usd": Decimal(ad_gmv_usd),
        "ad_orders": ad_orders,
    }


def _full_loss_row(
    spu_pk: int, day: date, *, cancelled_qty: int = 0, strict_qty: int = 0
) -> dict:
    """一行 `_SQL_ROI_PROJECTION_DAILY` 事实。"""
    return {
        "spu_pk": spu_pk,
        "report_day": day,
        "full_loss_cancelled_qty": cancelled_qty,
        "strict_full_loss_qty": strict_qty,
    }


def _facts() -> _daily_facts._DailyFacts:
    """三天的假事实，覆盖有广告消耗、无广告消耗、有严格全损三类日子。

    DAY_1  A 净收入 18,000 CNY、广告消耗 90 CNY、归因 GMV 1,800 CNY
           B 净收入  1,000 CNY、广告消耗 10 CNY、归因 GMV   500 CNY
    DAY_2  A 净收入  5,000 CNY，无广告
    DAY_3  A 严格全损 3 件：全部货本 0 < 全损成本 30 → 保留货本截断为 0
           B 净收入 1,000 CNY、严格全损 1 件、广告消耗 20 CNY、归因 GMV 400 CNY
    """
    return _daily_facts._DailyFacts(
        usd_cny=USD_CNY,
        usd_vnd=USD_VND,
        unit_cost_by_spu={SPU_A: UNIT_COST, SPU_B: UNIT_COST},
        fee_rate_by_spu={SPU_A: FEE_RATE, SPU_B: FEE_RATE},
        sales_rows=(
            _sales_row(SPU_A, DAY_1, units_sold=180, sales_vnd=1_800_000),
            _sales_row(SPU_B, DAY_1, units_sold=10, sales_vnd=100_000),
            _sales_row(SPU_A, DAY_2, units_sold=5, sales_vnd=500_000),
            _sales_row(SPU_A, DAY_3, units_sold=0, sales_vnd=0),
            _sales_row(SPU_B, DAY_3, units_sold=10, sales_vnd=100_000),
        ),
        ad_rows=(
            _ad_row(SPU_A, DAY_1, spend_usd=9, ad_gmv_usd=180, ad_orders=3),
            _ad_row(SPU_B, DAY_1, spend_usd=1, ad_gmv_usd=50, ad_orders=1),
            _ad_row(SPU_B, DAY_3, spend_usd=2, ad_gmv_usd=40, ad_orders=1),
        ),
        full_loss_rows=(
            _full_loss_row(SPU_A, DAY_1),
            _full_loss_row(SPU_B, DAY_1),
            _full_loss_row(SPU_A, DAY_2),
            _full_loss_row(SPU_A, DAY_3, strict_qty=3),
            _full_loss_row(SPU_B, DAY_3, strict_qty=1),
        ),
    )


def _roi_by_day(facts: _daily_facts._DailyFacts) -> dict[date, DailyRoi]:
    return {row.day: row for row in _daily_facts._daily_aggregates(facts).roi_by_day}


def _profit_by_day(facts: _daily_facts._DailyFacts) -> dict[date, Decimal]:
    return dict(_daily_facts._daily_aggregates(facts).profit_by_day)


def test_daily_roi_sums_numerators_and_denominators_before_dividing() -> None:
    rows = _roi_by_day(_facts())

    day1 = rows[DAY_1]
    # Σ(净收入 − 严格全损成本) ÷ Σ广告消耗 = 19,000 ÷ 100。
    assert day1.roi_real == Decimal(190)
    # 各 SPU 自身是 200 与 100；先平均会得到 150，不是 190。
    assert day1.roi_real != (Decimal(200) + Decimal(100)) / Decimal(2)
    # Σ广告归因 GMV ÷ Σ广告消耗 = 2,300 ÷ 100。
    assert day1.ad_system_actual_roi == Decimal(23)
    # 保本分母 = Σ(净收入 − 严格全损成本) − Σ保留货本 = 19,000 − 1,900。
    assert day1.roi_breakeven == Decimal(19000) / Decimal(17100)
    # 广告系统保本分母 = Σ(净收入 − 全部货本) = 16,200 + 900。
    assert day1.ad_system_breakeven_roi == Decimal(2300) / Decimal(17100)


def test_daily_roi_truncates_kept_cogs_per_spu_day() -> None:
    rows = _roi_by_day(_facts())

    day3 = rows[DAY_3]
    # 保留货本逐 (SPU, 天) 截断：A 全部货本 0 − 全损成本 30 → 0；B 100 − 10 = 90。
    # 先汇总再截断会得到 (0 + 100) − (30 + 10) = 60，保本分母变成 900。
    assert day3.roi_breakeven == Decimal(960) / Decimal(870)
    assert day3.roi_breakeven != Decimal(960) / Decimal(900)


def test_daily_roi_is_none_on_days_without_ad_spend() -> None:
    rows = _roi_by_day(_facts())

    day2 = rows[DAY_2]
    assert day2.roi_real is None
    assert day2.roi_breakeven is None
    assert day2.ad_system_actual_roi is None
    assert day2.ad_system_breakeven_roi is None


def test_daily_roi_counts_strict_full_loss_in_the_numerator() -> None:
    rows = _roi_by_day(_facts())

    day3 = rows[DAY_3]
    # A：净收入 0 − 全损成本 30 = −30；B：1,000 − 10 = 990 → 分子 960。
    assert day3.roi_real == Decimal(960) / Decimal(20)
    assert day3.roi_real == Decimal(48)


def test_daily_net_profit_is_unchanged_by_real_ad_and_full_loss_inputs() -> None:
    facts = _facts()
    profit = _profit_by_day(facts)

    # 净收入 − 全部货本 − 广告消耗，逐日手算。
    assert profit[DAY_1] == Decimal(17000)
    assert profit[DAY_2] == Decimal(4950)
    assert profit[DAY_3] == Decimal(880)

    # 改动前的输入：ad_gmv_usd / ad_orders / strict_full_loss_qty 全部硬传 0。
    zeroed = _daily_facts._DailyFacts(
        usd_cny=facts.usd_cny,
        usd_vnd=facts.usd_vnd,
        unit_cost_by_spu=facts.unit_cost_by_spu,
        fee_rate_by_spu=facts.fee_rate_by_spu,
        sales_rows=facts.sales_rows,
        ad_rows=tuple(
            {**row, "ad_gmv_usd": Decimal(0), "ad_orders": 0}
            for row in facts.ad_rows
        ),
        full_loss_rows=tuple(
            {**row, "strict_full_loss_qty": 0} for row in facts.full_loss_rows
        ),
    )
    assert _profit_by_day(zeroed) == profit


def test_single_spu_day_roi_matches_the_canonical_formula() -> None:
    """只有一个 SPU 的那天，按天 ROI 必须等于 v10 公式自己的 ROI。"""
    facts = _daily_facts._DailyFacts(
        usd_cny=USD_CNY,
        usd_vnd=USD_VND,
        unit_cost_by_spu={SPU_B: UNIT_COST},
        fee_rate_by_spu={SPU_B: FEE_RATE},
        sales_rows=(
            _sales_row(SPU_B, DAY_3, units_sold=10, sales_vnd=100_000),
        ),
        ad_rows=(
            _ad_row(SPU_B, DAY_3, spend_usd=2, ad_gmv_usd=40, ad_orders=1),
        ),
        full_loss_rows=(
            _full_loss_row(SPU_B, DAY_3, strict_qty=1),
        ),
    )
    expected = calculate(
        FormulaInput(
            spend_usd=Decimal(2),
            ad_gmv_usd=Decimal(40),
            ad_orders=1,
            order_count=1,
            cancelled_orders=0,
            domestic_cancelled_orders=0,
            overseas_cancelled_orders=0,
            units_sold=10,
            strict_full_loss_cancelled_qty=0,
            strict_full_loss_qty=1,
            strict_full_loss_order_count=0,
            refund_order_count=0,
            refund_only_qty=0,
            refund_return_qty=0,
            sales_vnd=Decimal(100_000),
            settled_net_vnd=Decimal(100_000),
            settled_sales_vnd=Decimal(100_000),
            unsettled_sales_vnd=Decimal(0),
            confirmed_unsettled_refund_vnd=Decimal(0),
            refund_only_vnd=Decimal(0),
            refund_return_vnd=Decimal(0),
            refund_cancelled_vnd=Decimal(0),
            cancelled_sales_vnd=Decimal(0),
            unit_cost_cny=UNIT_COST,
            usd_cny=USD_CNY,
            usd_vnd=USD_VND,
            unsettled_fee_rate=FEE_RATE,
        )
    )

    row = _roi_by_day(facts)[DAY_3]
    assert row.roi_real == expected.roi_real
    assert row.roi_breakeven == expected.roi_breakeven
    assert row.ad_system_actual_roi == expected.ad_system_actual_roi
    assert row.ad_system_breakeven_roi == expected.ad_system_breakeven_roi


def test_public_readers_share_the_same_daily_facts(monkeypatch) -> None:
    facts = _facts()
    monkeypatch.setattr(_daily_facts, "_read_daily_facts", lambda *args, **kwargs: facts)

    scope = ProfitScope(shop_pk=1, start_date=DAY_1, end_date=DAY_3)
    calculated_at = datetime(2026, 9, 4, tzinfo=UTC)

    # 取数已被替换，这里的 session 不会被使用。
    profit = read_daily_net_profit_in_snapshot(
        None, scope=scope, calculated_at=calculated_at
    )
    roi = read_daily_roi_in_snapshot(
        None, scope=scope, calculated_at=calculated_at
    )

    assert profit == (
        DailyNetProfit(day=DAY_1, net_profit_cny=Decimal(17000)),
        DailyNetProfit(day=DAY_2, net_profit_cny=Decimal(4950)),
        DailyNetProfit(day=DAY_3, net_profit_cny=Decimal(880)),
    )
    assert [row.day for row in roi] == [DAY_1, DAY_2, DAY_3]
    assert roi[0].roi_real == Decimal(190)
    assert roi[1].roi_real is None


def test_daily_projection_sql_shares_the_window_strict_full_loss_definition() -> None:
    daily = " ".join(_sql._SQL_ROI_PROJECTION_DAILY.text.split())
    scope_counts = " ".join(_SQL_ROI_PROJECTION_SCOPE_COUNTS.text.split())

    definition = (
        "coalesce(sum(confirmed_full_loss_qty) FILTER ( WHERE is_current_window), 0)"
    )
    assert definition in daily
    assert "AS strict_full_loss_qty" in daily
    # 窗口 totals 的 current_strict_full_loss_qty 必须是同一个定义。
    assert definition in scope_counts
    # 两条 SQL 共用同一个投影 CTE 链，定义不会各写一套。
    assert _sql._SQL_ROI_PROJECTION_BODY in _sql._SQL_ROI_PROJECTION_DAILY.text

class _EmptyCatalogSession:
    """A session whose catalog query returns no SPU row."""

    def execute(self, statement, params=None):
        return _EmptyCatalogRows()


class _EmptyCatalogRows:
    def mappings(self):
        return self

    def all(self):
        return []


class _CatalogSession:
    """A session whose catalog query returns one catalog row."""

    def execute(self, statement, params=None):
        return _CatalogRows(statement)


class _CatalogRows:
    def __init__(self, statement) -> None:
        self._statement = statement

    def mappings(self):
        return self

    def all(self):
        if str(self._statement) != "SELECT 1":
            return []
        return [
            {
                "spu_pk": 101,
                "shop_pk": 1,
                "spu_id": "SPU-A",
                "title": "spu a",
                "status": "activate",
                "main_image_url": None,
                "shop_id": "SELLER",
                "shop_name": "Shop",
            }
        ]


def _fx_basis() -> FxBasis:
    return FxBasis(
        snapshot_id=1,
        usd_cny=USD_CNY,
        cny_usd=Decimal(1) / USD_CNY,
        usd_vnd=USD_VND,
        as_of=datetime(2026, 9, 4, tzinfo=UTC),
    )


def test_empty_spu_selection_returns_no_daily_rows(monkeypatch) -> None:
    """空选择必须返回空元组，不能抛错（驾驶舱端点会 500）。"""
    monkeypatch.setattr(_context, "_resolve_fx_basis", lambda sess: _fx_basis())
    monkeypatch.setattr(
        _context, "_shop_reporting_timezone", lambda sess, **kwargs: UTC
    )

    scope = ProfitScope(shop_pk=1, start_date=DAY_1, end_date=DAY_3)
    calculated_at = datetime(2026, 9, 4, tzinfo=UTC)

    profit = read_daily_net_profit_in_snapshot(
        _EmptyCatalogSession(), scope=scope, calculated_at=calculated_at
    )
    roi = read_daily_roi_in_snapshot(
        _EmptyCatalogSession(), scope=scope, calculated_at=calculated_at
    )
    combined = read_daily_profit_and_roi_in_snapshot(
        _EmptyCatalogSession(), scope=scope, calculated_at=calculated_at
    )

    assert profit == ()
    assert roi == ()
    assert combined.net_profit == ()
    assert combined.roi == ()


def test_combined_reader_fetches_the_daily_facts_once(monkeypatch) -> None:
    """合并读者一次取数拿到两份结果；单用途读者给同一批结果。"""
    facts = _facts()
    calls: list[ProfitScope] = []

    def _fake_read_facts(sess, *, scope, calculated_at):
        calls.append(scope)
        return facts

    monkeypatch.setattr(_daily_facts, "_read_daily_facts", _fake_read_facts)

    scope = ProfitScope(shop_pk=1, start_date=DAY_1, end_date=DAY_3)
    calculated_at = datetime(2026, 9, 4, tzinfo=UTC)

    combined = read_daily_profit_and_roi_in_snapshot(
        None, scope=scope, calculated_at=calculated_at
    )

    # 一次取数，两份结果。
    assert len(calls) == 1
    assert combined.net_profit == (
        DailyNetProfit(day=DAY_1, net_profit_cny=Decimal(17000)),
        DailyNetProfit(day=DAY_2, net_profit_cny=Decimal(4950)),
        DailyNetProfit(day=DAY_3, net_profit_cny=Decimal(880)),
    )
    assert [row.day for row in combined.roi] == [DAY_1, DAY_2, DAY_3]
    assert combined.roi[0].roi_real == Decimal(190)

    assert (
        read_daily_net_profit_in_snapshot(
            None, scope=scope, calculated_at=calculated_at
        )
        == combined.net_profit
    )
    assert (
        read_daily_roi_in_snapshot(
            None, scope=scope, calculated_at=calculated_at
        )
        == combined.roi
    )


def test_the_daily_read_uses_the_wide_catalog_not_the_listing_catalog(
    monkeypatch,
) -> None:
    """按天读必须读大盘集合，不能读明细目录。

    明细目录带状态/spu_ids/focused/q 过滤；大盘目录只带店铺与授权范围，两者
    因此选出不同的 SPU 集合。
    """
    scope = ProfitScope(shop_pk=1, start_date=DAY_1, end_date=DAY_3)
    used: list[str] = []

    def _fake_wide(*, shop_pk, only_spu_pk=None):
        used.append("wide")
        return _query_reader.ReadQuery(
            text("SELECT 1"),
            {"shop_pk": shop_pk, "only_spu_pk": only_spu_pk},
        )

    def _boom(**kwargs):
        raise AssertionError("the daily read must not use the listing catalog")

    monkeypatch.setattr(_selection, "wide_spu_query", _fake_wide)
    monkeypatch.setattr(_selection, "selected_spu_query", _boom)
    monkeypatch.setattr(_context, "_resolve_fx_basis", lambda sess: _fx_basis())
    monkeypatch.setattr(
        _context, "_shop_reporting_timezone", lambda sess, **kwargs: UTC
    )
    monkeypatch.setattr(_context, "_load_shop_fee_estimates", lambda sess: {})
    monkeypatch.setattr(_context, "_resolve_costs_batch", lambda sess, pks: {})
    monkeypatch.setattr(
        _context,
        "_resolve_shop_fee",
        lambda shop_pk, **kwargs: ShopFeeRateEntry(
            shop_pk=shop_pk, shop_name=None, fee_rate=Decimal(0), source="shop_estimate"
        ),
    )

    facts = _daily_facts._read_daily_facts(
        _CatalogSession(),
        scope=scope,
        calculated_at=datetime(2026, 9, 4, tzinfo=UTC),
    )

    assert facts is not None
    assert used == ["wide"]
