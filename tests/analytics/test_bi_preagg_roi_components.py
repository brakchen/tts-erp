"""按天四个 ROI 的分子分母分量：引擎、预聚合写入侧与读侧的一致性测试。

这些测试不连数据库：

* 引擎按天聚合同时产出四个 ROI 的分子分母分量，读者用同一套分量重算出的
  比值与引擎逐字相等；
* 跨店聚合是**先对分量求和再相除**，不等于各店比值的平均；
* 预聚合写入侧只调一次引擎日读（同一次取数），并把分量落到行上；
* 写入侧 SQL 与参数带上全部分量列。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from tts_erp_v2.analytics import bi_preagg
from tts_erp_v2.analytics import cockpit as cockpit_mod
from tts_erp_v2.analytics.bi_preagg import _plan as bi_preagg_plan
from tts_erp_v2.analytics.spu_profitability import (
    DailyNetProfit,
    DailyProfitAndRoi,
    DailyRoi,
    DailyRoiComponents,
    ProfitScope,
    _daily_facts,
)

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]

# 1 USD = 10 CNY，1 CNY = 100 VND：期望值可以逐项手算复核。
USD_CNY = Decimal(10)
USD_VND = Decimal(1000)
UNIT_COST = Decimal(10)
FEE_RATE = Decimal(0)

DAY = date(2026, 9, 1)
NEXT_DAY = date(2026, 9, 2)
SHOP_A_SPU = 11
SHOP_B_SPU = 22
NOW = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)

# 分量列名（写入侧 SQL、插入参数、读侧查询共用同一组名字）。
COMPONENT_COLUMNS = (
    "roi_nc_prime_cny",
    "roi_spend_cny",
    "roi_cogs_kept_cny",
    "roi_ad_gmv_cny",
    "roi_ad_max_spend_cny",
)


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


def _facts(
    spu_pk: int,
    *,
    units_sold: int,
    sales_vnd: int,
    spend_usd: int,
    ad_gmv_usd: int,
    ad_orders: int,
) -> _daily_facts._DailyFacts:
    """一个店铺一天的假事实。"""
    return _daily_facts._DailyFacts(
        usd_cny=USD_CNY,
        usd_vnd=USD_VND,
        unit_cost_by_spu={spu_pk: UNIT_COST},
        fee_rate_by_spu={spu_pk: FEE_RATE},
        sales_rows=(
            _sales_row(spu_pk, DAY, units_sold=units_sold, sales_vnd=sales_vnd),
        ),
        ad_rows=(
            _ad_row(
                spu_pk,
                DAY,
                spend_usd=spend_usd,
                ad_gmv_usd=ad_gmv_usd,
                ad_orders=ad_orders,
            ),
        ),
        full_loss_rows=(),
    )


def _shop_a() -> _daily_facts._DailyFacts:
    """店铺 A：净收入 18,000 CNY、广告消耗 90 CNY、归因 GMV 1,800 CNY。"""
    return _facts(
        SHOP_A_SPU,
        units_sold=180,
        sales_vnd=1_800_000,
        spend_usd=9,
        ad_gmv_usd=180,
        ad_orders=3,
    )


def _shop_b() -> _daily_facts._DailyFacts:
    """店铺 B：净收入 1,000 CNY、广告消耗 10 CNY、归因 GMV 500 CNY。"""
    return _facts(
        SHOP_B_SPU,
        units_sold=10,
        sales_vnd=100_000,
        spend_usd=1,
        ad_gmv_usd=50,
        ad_orders=1,
    )


def _merged(*shops: _daily_facts._DailyFacts) -> _daily_facts._DailyFacts:
    """把几家店的事实并成一组，等价于引擎对同一店铺集合的一次读取。"""
    return _daily_facts._DailyFacts(
        usd_cny=USD_CNY,
        usd_vnd=USD_VND,
        unit_cost_by_spu={
            spu_pk: cost
            for shop in shops
            for spu_pk, cost in shop.unit_cost_by_spu.items()
        },
        fee_rate_by_spu={
            spu_pk: rate
            for shop in shops
            for spu_pk, rate in shop.fee_rate_by_spu.items()
        },
        sales_rows=tuple(row for shop in shops for row in shop.sales_rows),
        ad_rows=tuple(row for shop in shops for row in shop.ad_rows),
        full_loss_rows=tuple(
            row for shop in shops for row in shop.full_loss_rows
        ),
    )


def _components(facts: _daily_facts._DailyFacts) -> dict[date, DailyRoiComponents]:
    """引擎按天聚合产出的分量。"""
    return dict(_daily_facts._daily_aggregates(facts).components_by_day)


def _engine_roi(facts: _daily_facts._DailyFacts) -> dict[date, DailyRoi]:
    """引擎按天聚合产出的四个 ROI。"""
    return {row.day: row for row in _daily_facts._daily_aggregates(facts).roi_by_day}


def _reader_roi(components: DailyRoiComponents) -> DailyRoi:
    """读侧：用同一套分量重算四个 ROI。"""
    return cockpit_mod._roi_from_components(
        day=components.day,
        nc_prime_cny=components.nc_prime_cny,
        spend_cny=components.spend_cny,
        cogs_kept_cny=components.cogs_kept_cny,
        ad_gmv_cny=components.ad_gmv_cny,
        ad_max_spend_cny=components.ad_max_spend_cny,
    )


class _StubResult:
    """假查询结果。"""

    def __init__(self, rows: list) -> None:
        self._rows = list(rows)

    def mappings(self) -> _StubResult:
        return self

    def all(self) -> list:
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _StubSession:
    """只记录 SQL 的假会话：事实 SQL 一律返回空结果。"""

    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement, params=None):
        self.statements.append(str(statement))
        return _StubResult([])

def _daily_result() -> DailyProfitAndRoi:
    """引擎日读的返回值（一天有事实、一天没有）。"""
    components = DailyRoiComponents(
        day=DAY,
        nc_prime_cny=Decimal(18000),
        spend_cny=Decimal(90),
        cogs_kept_cny=Decimal(1800),
        ad_gmv_cny=Decimal(1800),
        ad_max_spend_cny=Decimal(16200),
    )
    return DailyProfitAndRoi(
        net_profit=(DailyNetProfit(day=DAY, net_profit_cny=Decimal(16200)),),
        roi=(
            DailyRoi(
                day=DAY,
                roi_real=Decimal(200),
                roi_breakeven=Decimal(18000) / Decimal(16200),
                ad_system_actual_roi=Decimal(20),
                ad_system_breakeven_roi=Decimal(1800) / Decimal(16200),
            ),
        ),
        components=(components,),
    )


def test_engine_daily_aggregates_expose_the_roi_components() -> None:
    """引擎按天聚合同时给出四个 ROI 的分子分母。"""
    components = _components(_shop_a())[DAY]
    # 净收入 18,000 − 严格全损成本 0。
    assert components.nc_prime_cny == Decimal(18000)
    # 广告消耗 9 USD × 10 = 90 CNY。
    assert components.spend_cny == Decimal(90)
    # 保留货本 = 全部货本 180 × 10 = 1,800（无严格全损，不截断）。
    assert components.cogs_kept_cny == Decimal(1800)
    # 广告归因 GMV 180 USD × 10 = 1,800 CNY。
    assert components.ad_gmv_cny == Decimal(1800)
    # 广告保本上限消耗 = 净收入 18,000 − 全部货本 1,800。
    assert components.ad_max_spend_cny == Decimal(16200)


def test_reader_reproduces_the_engine_ratio_from_the_stored_components() -> None:
    """读侧用分量重算出的四个 ROI 与引擎逐字相等。"""
    facts = _shop_a()
    engine = _engine_roi(facts)[DAY]
    reader = _reader_roi(_components(facts)[DAY])
    assert reader.roi_real == engine.roi_real
    assert reader.roi_breakeven == engine.roi_breakeven
    assert reader.ad_system_actual_roi == engine.ad_system_actual_roi
    assert reader.ad_system_breakeven_roi == engine.ad_system_breakeven_roi
    # 顺手把数值本身锁住。
    assert engine.roi_real == Decimal(200)
    assert engine.ad_system_actual_roi == Decimal(20)


def test_cross_shop_aggregation_sums_the_components_before_dividing() -> None:
    """跨店先求和再相除；不是各店比值的平均。"""
    shop_a, shop_b = _shop_a(), _shop_b()
    merged = _merged(shop_a, shop_b)
    engine = _engine_roi(merged)[DAY]
    parts_a = _components(shop_a)[DAY]
    parts_b = _components(shop_b)[DAY]
    total = DailyRoiComponents(
        day=DAY,
        nc_prime_cny=parts_a.nc_prime_cny + parts_b.nc_prime_cny,
        spend_cny=parts_a.spend_cny + parts_b.spend_cny,
        cogs_kept_cny=parts_a.cogs_kept_cny + parts_b.cogs_kept_cny,
        ad_gmv_cny=parts_a.ad_gmv_cny + parts_b.ad_gmv_cny,
        ad_max_spend_cny=parts_a.ad_max_spend_cny + parts_b.ad_max_spend_cny,
    )
    reader = _reader_roi(total)
    assert reader.roi_real == engine.roi_real
    assert reader.roi_breakeven == engine.roi_breakeven
    assert reader.ad_system_actual_roi == engine.ad_system_actual_roi
    assert reader.ad_system_breakeven_roi == engine.ad_system_breakeven_roi
    # Σ分子 ÷ Σ分母 = 19,000 ÷ 100 = 190；各店比值的平均是 150。
    assert engine.roi_real == Decimal(190)
    assert engine.roi_real != (
        _engine_roi(shop_a)[DAY].roi_real + _engine_roi(shop_b)[DAY].roi_real
    ) / Decimal(2)


def test_reader_keeps_none_when_the_denominator_has_no_solution() -> None:
    """没有广告消耗的一天：四个 ROI 都是 null（写入侧不塞 0 伪造有解）。"""
    empty = DailyRoiComponents(
        day=DAY,
        nc_prime_cny=Decimal(0),
        spend_cny=Decimal(0),
        cogs_kept_cny=Decimal(0),
        ad_gmv_cny=Decimal(0),
        ad_max_spend_cny=Decimal(0),
    )
    reader = _reader_roi(empty)
    assert reader.roi_real is None
    assert reader.roi_breakeven is None
    assert reader.ad_system_actual_roi is None
    assert reader.ad_system_breakeven_roi is None


def test_reader_keeps_roi_breakeven_none_when_its_denominator_is_not_positive() -> None:
    """保本分母（nc_prime − cogs_kept）≤ 0：roi_breakeven 为 null。

    读侧路径：其余三个 ROI 各自按自己的条件判定，不因为保本无解而一起变 null。
    """
    reader = _reader_roi(
        DailyRoiComponents(
            day=DAY,
            nc_prime_cny=Decimal(100),
            spend_cny=Decimal(50),
            cogs_kept_cny=Decimal(100),
            ad_gmv_cny=Decimal(200),
            ad_max_spend_cny=Decimal(100),
        )
    )
    # spend > 0：roi_real 与 ad_system_actual_roi 有解。
    assert reader.roi_real == Decimal(2)
    assert reader.ad_system_actual_roi == Decimal(4)
    # nc_prime − cogs_kept = 0，不大于 0：保本无解。
    assert reader.roi_breakeven is None
    # ad_max_spend > 0 且 ad_gmv > 0：广告保本有解。
    assert reader.ad_system_breakeven_roi == Decimal(2)


def test_reader_keeps_ad_system_breakeven_none_when_the_ad_gmv_is_zero() -> None:
    """ad_gmv = 0：ad_system_breakeven_roi 为 null。

    读侧路径：ad_max_spend > 0 也不够，归因 GMV 为 0 时广告保本比值无解。
    """
    reader = _reader_roi(
        DailyRoiComponents(
            day=DAY,
            nc_prime_cny=Decimal(100),
            spend_cny=Decimal(50),
            cogs_kept_cny=Decimal(10),
            ad_gmv_cny=Decimal(0),
            ad_max_spend_cny=Decimal(100),
        )
    )
    assert reader.roi_real == Decimal(2)
    assert reader.roi_breakeven == Decimal(100) / Decimal(90)
    assert reader.ad_system_actual_roi == Decimal(0)
    assert reader.ad_system_breakeven_roi is None

def test_write_side_reads_the_engine_daily_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """写入侧换成合并读取器：同一窗口的日事实 SQL 净增 0 次。"""
    calls: list[object] = []

    def fake_daily_read(session, *, scope, calculated_at):
        calls.append(scope)
        return _daily_result()

    monkeypatch.setattr(
        bi_preagg_plan, "read_daily_profit_and_roi_in_snapshot", fake_daily_read
    )
    session = _StubSession()
    bi_preagg._shop_day_rows(
        session,
        shop_pk=1,
        seller_id="TEST_SELLER",
        platform="tiktok",
        zone=UTC,
        start=DAY,
        end=NEXT_DAY,
        calculated_at=NOW,
    )
    assert len(calls) == 1
    # 「净增事实查询 0」是不变量，不是「某个模块属性不存在」：引擎侧的共用取数
    # 由 test_the_daily_readers_share_one_facts_fetch 锁住。


def test_the_daily_readers_share_one_facts_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """引擎侧不变量：净利日读与 ROI 日读共用一次事实取数。

    「净增事实查询 0」是行为不变式——多要一个产品不多发一条事实 SQL。用
    「模块属性不存在」去证明它测的是对象缺失，不是行为（将来为别的用途重新
    import 就会误报）。
    """
    fetches: list[object] = []

    def fake_facts(sess, *, scope, calculated_at):
        fetches.append(scope)
        return _shop_a()

    monkeypatch.setattr(_daily_facts, "_read_daily_facts", fake_facts)
    scope = ProfitScope(shop_pk=1, start_date=DAY, end_date=NEXT_DAY)
    session = _StubSession()

    net_profit = _daily_facts._read_daily_net_profit(session, scope=scope, calculated_at=NOW)
    assert len(fetches) == 1

    both = _daily_facts._read_daily_profit_and_roi(session, scope=scope, calculated_at=NOW)
    # 多要四个 ROI 没有多发事实 SQL：还是一次取数。
    assert len(fetches) == 2
    # 净利日读转发到同一个读取器，两边的净利是同一份。
    assert net_profit == both.net_profit


def test_write_side_stores_the_engine_components_on_the_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """落库的分量就是引擎当天的分子分母。"""
    monkeypatch.setattr(
        bi_preagg_plan,
        "read_daily_profit_and_roi_in_snapshot",
        lambda *args, **kwargs: _daily_result(),
    )
    session = _StubSession()
    rows = bi_preagg._shop_day_rows(
        session,
        shop_pk=1,
        seller_id="TEST_SELLER",
        platform="tiktok",
        zone=UTC,
        start=DAY,
        end=NEXT_DAY,
        calculated_at=NOW,
    )
    assert len(rows) == 2
    first, second = rows
    assert first.report_day == DAY
    assert first.net_profit_cny == Decimal(16200)
    assert first.roi_nc_prime_cny == Decimal(18000)
    assert first.roi_spend_cny == Decimal(90)
    assert first.roi_cogs_kept_cny == Decimal(1800)
    assert first.roi_ad_gmv_cny == Decimal(1800)
    assert first.roi_ad_max_spend_cny == Decimal(16200)
    # 没有事实的那天是零填充，不是伪造的比值。
    assert second.report_day == NEXT_DAY
    assert second.net_profit_cny == Decimal(0)
    assert second.roi_spend_cny == Decimal(0)
    assert second.roi_ad_gmv_cny == Decimal(0)
    assert second.has_activity is False


def test_insert_sql_and_parameters_carry_every_component() -> None:
    """写入侧 SQL、插入参数与读侧查询带上同一组分量列。"""
    for column in COMPONENT_COLUMNS:
        assert column in bi_preagg._INSERT_SQL
        assert f":{column}" in bi_preagg._INSERT_SQL
        assert column in cockpit_mod._PREAGG_ROWS_SQL

    captured: list[dict] = []

    class _CaptureSession(_StubSession):
        def execute(self, statement, params=None):
            captured.append(params[0])
            return _StubResult([])

    row = bi_preagg.ShopDayRow(
        shop_pk=1,
        report_day=DAY,
        gmv_vnd=Decimal(0),
        order_count=0,
        ad_spend_usd=Decimal(0),
        net_profit_cny=Decimal(0),
        has_activity=False,
        roi_nc_prime_cny=Decimal(1),
        roi_spend_cny=Decimal(2),
        roi_cogs_kept_cny=Decimal(3),
        roi_ad_gmv_cny=Decimal(4),
        roi_ad_max_spend_cny=Decimal(5),
    )
    plan = bi_preagg.PreaggPlan(
        calculated_at=NOW,
        usd_cny=Decimal(7),
        vnd_per_cny=Decimal(3000),
        windows=(),
        skipped_shops=(),
    )
    bi_preagg._insert_rows(_CaptureSession(), [row], plan=plan)
    assert captured[0]["roi_nc_prime_cny"] == Decimal(1)
    assert captured[0]["roi_spend_cny"] == Decimal(2)
    assert captured[0]["roi_cogs_kept_cny"] == Decimal(3)
    assert captured[0]["roi_ad_gmv_cny"] == Decimal(4)
    assert captured[0]["roi_ad_max_spend_cny"] == Decimal(5)
