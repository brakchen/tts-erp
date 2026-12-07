"""大盘（宽集合）目录读的授权边界守卫。

大盘集合不受任何目录过滤影响（目录状态、``spu_ids``、``focused``、``q``、
``include_all``、``listed_only``、``delisted_only``），但授权不是目录过滤：
授权子句、店铺范围与 ``only_spu_pk`` 必须留在宽集合的 SQL 里。宽集合一旦越权，
授权外店铺的 SPU 会进 totals。

现有假目录用例读不到真 SQL（它们只按参数复刻目录过滤条件），所以越权会静默
通过。这里单独守这条安全边界：断言的是 SQL 文本，不连数据库。

删掉 ``_SQL_WIDE_CATALOG`` 的授权子句、店铺范围或 ``only_spu_pk`` 约束，下面
这些用例会红。
"""

from __future__ import annotations

import pytest

from tts_erp_v2.analytics.spu_profitability import _selection as selection
from tts_erp_v2.commerce.shop_access import authorized_shop_clause

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]

#: 目录过滤谓词：只属于明细集合，宽集合一个都不能带。
CATALOG_PREDICATES = (
    ":q",
    ":spu_ids",
    ":focused_scope",
    ":active_only",
    ":delisted_only",
)

#: 授权与范围约束：不是目录过滤，宽集合必须保留。
#: 断言的是约束表达式本身，不只是参数名——参数名只是名字，约束才是边界。
SCOPE_CONSTRAINTS = (
    "cp.shop_pk = CAST(:shop_pk AS bigint)",
    "cp.id = CAST(:only_spu_pk AS bigint)",
)

SCOPE_PREDICATES = (":shop_pk", ":only_spu_pk")


def _wide_sql() -> str:
    """宽集合目录读的 SQL 文本。"""
    return str(selection._SQL_WIDE_CATALOG)


def _listing_sql() -> str:
    """明细目录读的 SQL 文本。"""
    return str(selection._SQL_SELECTED_CATALOG)


def test_the_wide_catalog_sql_keeps_the_authorization_clause() -> None:
    """宽集合必须带授权子句：删掉它就是大盘越权。"""
    assert authorized_shop_clause("s") in _wide_sql()


def test_the_wide_catalog_sql_keeps_the_shop_scope() -> None:
    """店铺范围与 only_spu_pk 是范围约束，必须逐条留在 SQL 里。"""
    sql = _wide_sql()
    for constraint in SCOPE_CONSTRAINTS:
        assert constraint in sql, constraint
    for marker in SCOPE_PREDICATES:
        assert marker in sql, marker


def test_the_wide_catalog_sql_carries_no_catalog_predicate() -> None:
    """宽集合不带任何目录过滤谓词。"""
    sql = _wide_sql()
    for marker in CATALOG_PREDICATES:
        assert marker not in sql, marker


def test_the_wide_catalog_sql_drops_exactly_the_catalog_predicates() -> None:
    """宽集合 = 明细集合去掉 5 个目录谓词；授权与范围约束两边都在。"""
    wide = _wide_sql()
    listing = _listing_sql()
    for marker in CATALOG_PREDICATES:
        assert marker in listing, marker
        assert marker not in wide, marker
    for constraint in SCOPE_CONSTRAINTS:
        assert constraint in listing, constraint
        assert constraint in wide, constraint
    assert authorized_shop_clause("s") in listing
    assert authorized_shop_clause("s") in wide


def test_the_wide_query_builder_returns_the_authorized_statement() -> None:
    """``wide_spu_query`` 用的就是带授权子句的那条 SQL。"""
    query = selection.wide_spu_query(shop_pk=7, only_spu_pk=11)
    sql = str(query.statement)
    assert sql == _wide_sql()
    assert authorized_shop_clause("s") in sql
    for constraint in SCOPE_CONSTRAINTS:
        assert constraint in sql, constraint
    for marker in CATALOG_PREDICATES:
        assert marker not in sql, marker
