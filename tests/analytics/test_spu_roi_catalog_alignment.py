"""spu-roi 接口的状态与活动筛选独立，并复用盈利引擎的目录查询。

两条读取路径的目录 SQL 逐字相同,差异只可能来自目录选择参数:驾驶舱走
``read_overview_in_snapshot``,已上线接口走 ``read_legacy_overview``。这些用例
不连数据库:把 ``_query_spu_roi`` 换成假实现,捕获两条路径实际使用的目录参数
与目录查询。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any

import pytest

from tts_erp_v2.analytics import spu_roi as spu_roi_adapter
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    RowView,
    _compat,
    read_overview_in_snapshot,
)
from tts_erp_v2.analytics.spu_profitability import _implementation as impl
from tts_erp_v2.commerce.shop_access import authorized_shop_clause

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]

DAY_1 = date(2026, 9, 1)
DAY_3 = date(2026, 9, 3)
CALCULATED_AT = datetime(2026, 9, 4, tzinfo=UTC)
SHOP_PK = 7


@contextmanager
def _fake_snapshot(session: Any) -> Iterator[datetime]:
    """替代只读快照:目录口径用例不需要事务隔离。"""
    yield CALCULATED_AT


@pytest.fixture()
def catalog_calls(monkeypatch) -> list[dict[str, Any]]:
    """捕获每次目录读取实际使用的选择参数。"""
    calls: list[dict[str, Any]] = []

    def _fake_query_spu_roi(session, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(impl, "_query_spu_roi", _fake_query_spu_roi)
    monkeypatch.setattr(_compat, "consistent_read_snapshot", _fake_snapshot)
    return calls


def _endpoint_read(calls, scope, *, listed_only=False, delisted_only=False):
    """跑一次已上线接口的读取路径,返回它实际用的目录参数。"""
    _compat.read_legacy_overview(
        None,
        scope=scope,
        view=RowView(),
        fee_rate=None,
        listed_only=listed_only,
        delisted_only=delisted_only,
    )
    return calls[-1]


def _catalog_query(scope: ProfitScope, flags: dict[str, Any]):
    query = impl.selected_spu_query(
        selection=scope.effective_selection,
        shop_pk=scope.shop_pk,
        catalog_search=None,
        active_only=bool(flags["active_only"]),
    )
    return query.statement, query.params


def test_wire_include_all_maps_to_the_rows_without_activity(catalog_calls):
    """include_all 只控制无活动目录行，默认搜索不限制商品状态。"""
    scope = spu_roi_adapter._scope(SHOP_PK, True, DAY_1, DAY_3)
    assert scope.include_inactive is True
    assert scope.include_without_activity is True

    flags = _endpoint_read(catalog_calls, scope)
    assert flags["active_only"] is False
    assert flags["include_without_activity"] is True


def test_default_request_and_all_status_engine_scope_select_the_same_spu_set(catalog_calls):
    """默认请求与明确放开状态的引擎调用一致，仍按窗口活动裁剪。"""
    endpoint_scope = spu_roi_adapter._scope(SHOP_PK, False, DAY_1, DAY_3)
    cockpit_scope = ProfitScope(
        shop_pk=SHOP_PK, start_date=DAY_1, end_date=DAY_3, include_inactive=True
    )

    endpoint = _endpoint_read(catalog_calls, endpoint_scope)
    read_overview_in_snapshot(
        None, scope=cockpit_scope, view=RowView(), calculated_at=CALCULATED_AT
    )
    cockpit = catalog_calls[-1]

    assert endpoint["active_only"] is False
    assert endpoint["include_without_activity"] is False
    for key in (
        "active_only",
        "include_without_activity",
        "shop_pk",
        "selection",
        "delisted_only",
    ):
        assert endpoint[key] == cockpit[key]
    # 同一批 SPU:目录查询语句与参数逐字相同
    assert _catalog_query(endpoint_scope, endpoint) == _catalog_query(
        cockpit_scope, cockpit
    )
    # 明细目录可显式按状态过滤;大盘集合不带任何目录过滤。
    window_active_only, window_without_activity = impl._scope_catalog_flags(
        endpoint_scope
    )
    assert window_active_only is endpoint["active_only"]
    assert window_without_activity is endpoint["include_without_activity"]
    # 宽集合目录读：SQL 文本里没有目录过滤谓词，但保留授权与店铺范围。
    # 断言 SQL 文本而不是 params —— wide_spu_query 把参数写死，断言 params
    # 等于按构造恒真。
    wide_query = impl.wide_spu_query(shop_pk=endpoint_scope.shop_pk)
    wide_sql = str(wide_query.statement)
    listing_sql = str(
        impl.selected_spu_query(
            selection=endpoint_scope.effective_selection,
            shop_pk=endpoint_scope.shop_pk,
            catalog_search=None,
            active_only=bool(endpoint["active_only"]),
        ).statement
    )
    for marker in (
        ":q",
        ":spu_ids",
        ":focused_scope",
        ":active_only",
        ":delisted_only",
    ):
        assert marker in listing_sql, marker
        assert marker not in wide_sql, marker
    assert authorized_shop_clause("s") in wide_sql
    assert ":shop_pk" in wide_sql
    assert ":only_spu_pk" in wide_sql


def test_listed_and_delisted_filters_keep_their_semantics(catalog_calls):
    """listed_only / delisted_only 的语义不变。"""
    scope = spu_roi_adapter._scope(SHOP_PK, False, DAY_1, DAY_3)

    listed = _endpoint_read(catalog_calls, scope, listed_only=True)
    assert listed["active_only"] is True
    assert listed["include_without_activity"] is False

    delisted = _endpoint_read(catalog_calls, scope, delisted_only=True)
    assert delisted["active_only"] is False
    assert delisted["delisted_only"] is True


def test_include_inactive_scope_still_drops_the_status_filter(catalog_calls):
    """引擎公开语义不变:include_inactive=True 仍然不按目录状态裁剪。"""
    scope = ProfitScope(
        shop_pk=SHOP_PK,
        start_date=DAY_1,
        end_date=DAY_3,
        include_inactive=True,
    )
    read_overview_in_snapshot(
        None, scope=scope, view=RowView(), calculated_at=CALCULATED_AT
    )
    flags = catalog_calls[-1]
    assert flags["active_only"] is False
    assert flags["include_without_activity"] is False


@pytest.mark.parametrize("include_all", [False, True])
@pytest.mark.parametrize("focused", [False, True])
def test_status_neutral_scope_keeps_activity_and_selection_independent(
    catalog_calls, include_all, focused
):
    scope = spu_roi_adapter._scope(
        SHOP_PK, include_all, DAY_1, DAY_3,
        None if focused else ("TEST_SELLER_DEACTIVATED",), focused=focused,
    )
    flags = _endpoint_read(catalog_calls, scope)
    assert flags["active_only"] is False
    assert flags["delisted_only"] is False
    assert flags["include_without_activity"] is include_all
    assert flags["selection"] == scope.effective_selection
