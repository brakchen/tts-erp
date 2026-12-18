"""大盘 totals 与明细 items 的 SPU 集合拆分（人工裁定 2026-12-07）。

目录过滤（状态 / spu_ids / focused / q / include_all）只作用于明细；大盘
``totals`` 用同一 shop_pk、同一授权范围内、窗口内有活动的全部 SPU。

这些用例不连数据库：把批量事实读取换成按查询名分发的假实现，跑的是真实的
引擎选择逻辑、真实的 v10 公式与真实的行级加总。假目录读按查询参数复刻
``_SQL_SELECTED_CATALOG`` 的过滤条件，所以"明细被目录过滤收窄、大盘不被收窄"
是被真实断言的，不是被假数据预设的。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from tts_erp_v2.analytics.spu_profitability import (
    ExactIdsSelection,
    ProfitScope,
    RowView,
    _context,
    _query_reader,
    _sql,
    read_daily_roi_in_snapshot,
    read_overview_in_snapshot,
)
from tts_erp_v2.analytics.spu_profitability._types import FxBasis, ShopFeeRateEntry
from tts_erp_v2.commerce.shop_access import authorized_shop_clause

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]

# 1 USD = 10 CNY，1 CNY = 100 VND：期望值可以逐项手算复核。
USD_CNY = Decimal(10)
USD_VND = Decimal(1000)
UNIT_COST = Decimal(10)
FEE_RATE = Decimal(0)

SHOP_PK = 7
SHOP_ID = "TEST_SHOP"
DAY_1 = date(2026, 9, 1)
CALCULATED_AT = datetime(2026, 9, 2, tzinfo=UTC)

ACTIVE_SPU_PK = 101
ACTIVE_SPU_ID = "SPU-ACTIVE"
DEACTIVATED_SPU_PK = 102
DEACTIVATED_SPU_ID = "SPU-DEACTIVATED"

# 手算口径（vnd_per_cny = 100，货本 10 CNY/件，费率 0）：
#   启用 SPU：净收入 1,000 CNY、货本 100、广告消耗 10 → 净利 890
#   停用 SPU：净收入 2,000 CNY、货本 200、广告消耗 20 → 净利 1,780
#   大盘合计：广告消耗 30、净收入 3,000、货本 300、净利 2,670
#   大盘 ROI：实际 3,000/30 = 100；保本 3,000/(3,000-300)；广告保本 3,000/2,700
WIDE_SPEND = Decimal(30)
WIDE_NET_REVENUE = Decimal(3000)
WIDE_NET_PROFIT = Decimal(2670)


def _fx_basis() -> FxBasis:
    return FxBasis(
        snapshot_id=1,
        usd_cny=USD_CNY,
        cny_usd=Decimal(1) / USD_CNY,
        usd_vnd=USD_VND,
        as_of=CALCULATED_AT,
    )


def _catalog_rows() -> list[dict[str, Any]]:
    """店铺目录：一个 activate、一个 deactivate，都属于同一个店铺。"""
    return [
        {
            "spu_pk": ACTIVE_SPU_PK,
            "shop_pk": SHOP_PK,
            "spu_id": ACTIVE_SPU_ID,
            "title": "active spu",
            "status": "activate",
            "main_image_url": None,
            "shop_id": SHOP_ID,
            "shop_name": "Test Shop",
            "focused": True,
        },
        {
            "spu_pk": DEACTIVATED_SPU_PK,
            "shop_pk": SHOP_PK,
            "spu_id": DEACTIVATED_SPU_ID,
            "title": "deactivated spu",
            "status": "deactivate",
            "main_image_url": None,
            "shop_id": SHOP_ID,
            "shop_name": "Test Shop",
            "focused": False,
        },
    ]


def _sales_row(spu_pk: int, *, units_sold: int, sales_vnd: int) -> dict[str, Any]:
    """一行 ``_SQL_ROI_SALES`` 事实（全部已结算，无未结算退款）。"""
    return {
        "spu_pk": spu_pk,
        "order_count": 1,
        "units_sold": units_sold,
        "sales_vnd": Decimal(sales_vnd),
        "settled_net_vnd": Decimal(sales_vnd),
        "settled_sales_vnd": Decimal(sales_vnd),
        "unsettled_sales_vnd": Decimal(0),
        "confirmed_unsettled_refund_vnd": Decimal(0),
        "settled_order_count": 1,
    }


def _ad_row(spu_pk: int, *, spend_usd: int, gmv_ad_usd: int) -> dict[str, Any]:
    """一行 ``_SQL_ROI_AD`` 事实。"""
    return {
        "spu_pk": spu_pk,
        "ad_count": 1,
        "spend": Decimal(spend_usd),
        "gmv_ad": Decimal(gmv_ad_usd),
        "ad_orders": 1,
        "ad_first_day": DAY_1,
        "ad_last_day": DAY_1,
    }


def _daily_sales_row(spu_pk: int, *, units_sold: int, sales_vnd: int) -> dict[str, Any]:
    """一行 ``_SQL_ROI_SALES_DAILY`` 事实。"""
    return {
        "spu_pk": spu_pk,
        "report_day": DAY_1,
        "order_count": 1,
        "units_sold": units_sold,
        "sales_vnd": Decimal(sales_vnd),
        "settled_net_vnd": Decimal(sales_vnd),
        "settled_sales_vnd": Decimal(sales_vnd),
        "unsettled_sales_vnd": Decimal(0),
        "confirmed_unsettled_refund_vnd": Decimal(0),
        "settled_order_count": 1,
    }


def _daily_ad_row(spu_pk: int, *, spend_usd: int, gmv_ad_usd: int) -> dict[str, Any]:
    """一行 ``_SQL_ROI_AD_DAILY`` 事实。"""
    return {
        "spu_pk": spu_pk,
        "report_day": DAY_1,
        "spend_usd": Decimal(spend_usd),
        "ad_gmv_usd": Decimal(gmv_ad_usd),
        "ad_orders": 1,
    }


def _daily_full_loss_row(spu_pk: int) -> dict[str, Any]:
    """一行 ``_SQL_ROI_PROJECTION_DAILY`` 事实（无全损）。"""
    return {
        "spu_pk": spu_pk,
        "report_day": DAY_1,
        "full_loss_cancelled_qty": 0,
        "strict_full_loss_qty": 0,
    }


def _costs_rows() -> list[dict[str, Any]]:
    return [
        {
            "spu_pk": spu_pk,
            "record_id": spu_pk,
            "unit_cost": UNIT_COST,
            "currency": "CNY",
        }
        for spu_pk in (ACTIVE_SPU_PK, DEACTIVATED_SPU_PK)
    ]


def _filter_catalog(
    rows: list[dict[str, Any]], params: dict[str, Any], *, wide: bool
) -> list[dict[str, Any]]:
    """按查询参数复刻目录 SQL 的过滤条件。

    宽集合只受店铺与授权范围约束；明细集合额外受状态、spu_ids、focused 与
    搜索词约束。授权条件在真库里由 ``authorized_shop_clause`` 保证，这里
    的假目录已经只包含授权店铺的 SPU。
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        if params.get("shop_pk") is not None and row["shop_pk"] != params["shop_pk"]:
            continue
        if (
            params.get("only_spu_pk") is not None
            and row["spu_pk"] != params["only_spu_pk"]
        ):
            continue
        if not wide:
            needle = params.get("q")
            if needle and needle.casefold() not in str(row["spu_id"]).casefold():
                continue
            spu_ids = params.get("spu_ids")
            if spu_ids is not None and row["spu_id"] not in spu_ids:
                continue
            if params.get("focused_scope") and not row["focused"]:
                continue
            if params.get("active_only") and row["status"] != "activate":
                continue
            if params.get("delisted_only") and row["status"] != "deactivate":
                continue
        out.append(row)
    return out


class _Row(dict):
    """一行结果：既支持字典取值，也支持属性取值（引擎两种都用）。"""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class _FakeRows:
    """只实现引擎用到的几个结果集方法。"""

    def __init__(self, rows: list[dict[str, Any]]):
        self._rows = [_Row(row) for row in rows]

    def mappings(self) -> _FakeRows:
        return self

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def scalar(self) -> Any:
        row = self.first()
        if row is None:
            return None
        return next(iter(row.values()), None)

    def one(self) -> dict[str, Any]:
        return self._rows[0]

    def __iter__(self):
        return iter(self._rows)


class _FakeSession:
    """执行引擎与按天读发出的语句，记录每一次取数。"""

    def __init__(self) -> None:
        self.catalog = _catalog_rows()
        self.executed: list[tuple[Any, dict[str, Any]]] = []
        self.batches: list[dict[str, Any]] = []

    def execute(self, statement, params=None) -> _FakeRows:
        params = dict(params or {})
        self.executed.append((statement, params))
        return _FakeRows(self._rows_for(statement, params))

    def _rows_for(
        self, statement: Any, params: dict[str, Any]
    ) -> list[dict[str, Any]]:
        sql = str(statement)
        if "SELECT region FROM commerce.shops" in sql:
            return [{"region": "VN"}]
        if "SELECT 1 FROM commerce.shops" in sql:
            return [{"authorized": 1}]
        if statement is _sql._SQL_ROI_SALES_DAILY:
            return [
                _daily_sales_row(ACTIVE_SPU_PK, units_sold=10, sales_vnd=100_000),
                _daily_sales_row(
                    DEACTIVATED_SPU_PK, units_sold=20, sales_vnd=200_000
                ),
            ]
        if statement is _sql._SQL_ROI_AD_DAILY:
            return [
                _daily_ad_row(ACTIVE_SPU_PK, spend_usd=1, gmv_ad_usd=100),
                _daily_ad_row(DEACTIVATED_SPU_PK, spend_usd=2, gmv_ad_usd=200),
            ]
        if statement is _sql._SQL_ROI_PROJECTION_DAILY:
            return [
                _daily_full_loss_row(ACTIVE_SPU_PK),
                _daily_full_loss_row(DEACTIVATED_SPU_PK),
            ]
        if "spu_pks" in params:
            return _costs_rows()
        if "active_only" in params:
            return _filter_catalog(self.catalog, params, wide=False)
        return _filter_catalog(self.catalog, params, wide=True)


def _rows_for_query(name: str, query: Any) -> list[dict[str, Any]]:
    """按查询名分发窗口读的事实行。"""
    if name == "fee_table":
        return [{"exists": True}]
    if name == "price_table":
        return [{"exists": False}]
    if name == "shop":
        return [{"id": query.params["shop_pk"]}]
    if name == "catalog":
        return _filter_catalog(_catalog_rows(), dict(query.params), wide=False)
    if name == "wide_catalog":
        return _filter_catalog(_catalog_rows(), dict(query.params), wide=True)
    if name == "ads":
        return [
            _ad_row(ACTIVE_SPU_PK, spend_usd=1, gmv_ad_usd=100),
            _ad_row(DEACTIVATED_SPU_PK, spend_usd=2, gmv_ad_usd=200),
        ]
    if name == "sales":
        return [
            _sales_row(ACTIVE_SPU_PK, units_sold=10, sales_vnd=100_000),
            _sales_row(DEACTIVATED_SPU_PK, units_sold=20, sales_vnd=200_000),
        ]
    if name == "costs":
        return _costs_rows()
    if name == "window":
        return [{"first_day": DAY_1, "last_day": DAY_1}]
    if name == "data_window":
        return [{"first_day": DAY_1, "last_day": DAY_1}]
    if name == "unattributed":
        return [{"n": 0}]
    if name == "orders":
        return [
            {
                "order_count": 2,
                "cancelled_order_count": 0,
                "domestic_cancelled_order_count": 0,
                "overseas_cancelled_order_count": 0,
                "gmv": Decimal(300_000),
            }
        ]
    if name == "refunds":
        if query.statement is _sql._SQL_ROI_REFUND_SCOPE:
            return [{"refund_order_count": 0, "return_refund_order_count": 0}]
        return []
    return []


@pytest.fixture()
def session(monkeypatch) -> _FakeSession:
    """一个不连数据库的引擎会话：批量读取与单条读取都返回假事实。"""
    fake = _FakeSession()

    def _fake_read_batch(sess, queries):
        fake.batches.append(dict(queries))
        return {name: _rows_for_query(name, query) for name, query in queries.items()}

    monkeypatch.setattr(_context, "_resolve_fx_basis", lambda sess: _fx_basis())
    monkeypatch.setattr(
        _context,
        "_resolve_shop_fee",
        lambda shop_pk, **kwargs: ShopFeeRateEntry(
            shop_pk=shop_pk,
            shop_name=kwargs.get("shop_name"),
            fee_rate=FEE_RATE,
            source="shop_estimate",
        ),
    )
    monkeypatch.setattr(_context, "_load_shop_fee_estimates", lambda sess: {})
    monkeypatch.setattr(_query_reader, "read_batch", _fake_read_batch)
    return fake


def _scope(**kwargs: Any) -> ProfitScope:
    return ProfitScope(shop_pk=SHOP_PK, start_date=DAY_1, end_date=DAY_1, **kwargs)


def test_default_request_lists_only_active_spus_while_totals_cover_both(session):
    """默认请求：明细只有 activate 的 SPU，totals 含 activate 与 deactivate。"""
    overview = read_overview_in_snapshot(
        session,
        scope=_scope(),
        view=RowView(),
        calculated_at=CALCULATED_AT,
    )

    assert [row.spu_id for row in overview.items] == [ACTIVE_SPU_ID]
    assert overview.total == 1
    assert overview.totals.row_count == 2
    assert overview.totals.spend == WIDE_SPEND
    assert overview.totals.net_revenue == WIDE_NET_REVENUE
    assert overview.totals.net_profit == WIDE_NET_PROFIT


def test_spu_ids_narrow_the_rows_but_not_the_totals(session):
    """spu_ids 只指向 activate 的 SPU：明细被收窄，totals 仍是整个大盘。"""
    overview = read_overview_in_snapshot(
        session,
        scope=_scope(selection=ExactIdsSelection((ACTIVE_SPU_ID,))),
        view=RowView(),
        calculated_at=CALCULATED_AT,
    )

    assert [row.spu_id for row in overview.items] == [ACTIVE_SPU_ID]
    assert overview.total == 1
    assert overview.totals.row_count == 2
    assert overview.totals.spend == WIDE_SPEND
    assert overview.totals.net_profit == WIDE_NET_PROFIT


def test_total_and_totals_row_count_are_two_different_numbers(session):
    """明细行数与大盘 SPU 数允许不相等，这是设计意图。"""
    overview = read_overview_in_snapshot(
        session,
        scope=_scope(),
        view=RowView(),
        calculated_at=CALCULATED_AT,
    )

    assert overview.total == 1
    assert overview.totals.row_count == 2
    assert overview.total != overview.totals.row_count


def test_daily_roi_equals_the_cockpit_totals_of_the_same_window(session):
    """按天四个 ROI 必须与同窗口 totals 逐项精确相等（Decimal 相等）。"""
    scope = _scope()
    overview = read_overview_in_snapshot(
        session,
        scope=scope,
        view=RowView(),
        calculated_at=CALCULATED_AT,
    )
    roi = read_daily_roi_in_snapshot(
        session, scope=scope, calculated_at=CALCULATED_AT
    )

    assert len(roi) == 1
    day = roi[0]
    assert day.day == DAY_1
    assert day.roi_real == overview.totals.roi_real
    assert day.roi_breakeven == overview.totals.roi_breakeven
    assert day.ad_system_actual_roi == overview.totals.ad_system_actual_roi
    assert day.ad_system_breakeven_roi == overview.totals.ad_system_breakeven_roi


def test_the_daily_read_uses_the_wide_spu_set(session):
    """按天读的取数范围必须是大盘集合（含 deactivate 的 SPU）。"""
    scope = _scope()
    read_daily_roi_in_snapshot(session, scope=scope, calculated_at=CALCULATED_AT)

    daily_calls = [
        params
        for statement, params in session.executed
        if statement is _sql._SQL_ROI_SALES_DAILY
    ]
    assert daily_calls
    assert daily_calls[0]["selected_pks"] == [ACTIVE_SPU_PK, DEACTIVATED_SPU_PK]


def test_the_window_fact_fetch_runs_once_over_the_union(session):
    """事实只取一次，范围是明细集合与大盘集合的并集。"""
    read_overview_in_snapshot(
        session,
        scope=_scope(selection=ExactIdsSelection((ACTIVE_SPU_ID,))),
        view=RowView(),
        calculated_at=CALCULATED_AT,
    )

    fact_batches = [batch for batch in session.batches if "sales" in batch]
    assert len(fact_batches) == 1
    assert fact_batches[0]["sales"].params["selected_pks"] == [
        ACTIVE_SPU_PK,
        DEACTIVATED_SPU_PK,
    ]


def test_the_search_text_narrows_the_rows_but_not_the_totals(session):
    """搜索词只改明细行，不改大盘 totals。"""
    overview = read_overview_in_snapshot(
        session,
        scope=_scope(),
        view=RowView(search=ACTIVE_SPU_ID),
        calculated_at=CALCULATED_AT,
    )

    assert [row.spu_id for row in overview.items] == [ACTIVE_SPU_ID]
    assert overview.total == 1
    assert overview.totals.row_count == 2
    assert overview.totals.spend == WIDE_SPEND

def test_the_listing_catalog_keeps_its_status_filter(session):
    """明细的目录读仍然按状态过滤，大盘目录读不带任何目录过滤。

    口径写在 SQL 文本里，所以主要断言 SQL：只查 params 的**键集合**是
    按构造恒真的（``wide_spu_query`` 的参数键固定为 ``shop_pk`` /
    ``only_spu_pk``），查不出「目录谓词被加回宽集合」。参数**值**仍然
    来自调用方，所以另外断言引擎确实把 scope 的 ``shop_pk`` 绑进去了。
    """
    read_overview_in_snapshot(
        session,
        scope=_scope(),
        view=RowView(),
        calculated_at=CALCULATED_AT,
    )

    preflight = session.batches[0]
    listing_sql = str(preflight["catalog"].statement)
    wide_sql = str(preflight["wide_catalog"].statement)

    # 明细目录读带状态过滤。
    assert ":active_only" in listing_sql
    # 大盘目录读不带任何目录过滤：这 5 个谓词一个都不能出现。
    for marker in (
        ":q",
        ":spu_ids",
        ":focused_scope",
        ":active_only",
        ":delisted_only",
    ):
        assert marker not in wide_sql, marker
    # 授权不是目录过滤：授权子句与店铺范围仍然在。
    assert authorized_shop_clause("s") in wide_sql
    assert ":shop_pk" in wide_sql
    assert ":only_spu_pk" in wide_sql
    # 参数值来自调用方：引擎必须把 scope 的店铺绑进宽集合查询。
    assert preflight["wide_catalog"].params["shop_pk"] == SHOP_PK
