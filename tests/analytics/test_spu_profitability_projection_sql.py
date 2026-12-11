"""Guard for the projected-profit CTE materialization behind the cockpit.

生产只读实测（2026-12-07）：中间 CTE 链被 PostgreSQL 内联后，单条投影查询出现
184 个 SubPlan 节点、62 次 `fulfillment.shipments` 全表扫，执行 16,485 ms；显式
`MATERIALIZED` 后降到 199 ms / 5 个 SubPlan / 3 次全表扫，payload 逐字段一致。
依据见 `docs/testing/cockpit-projection-performance-2026-12-07.md`。

这个测试只读 SQL 文本，不连数据库；目的是让后续重构不会静默去掉物化。
"""

from __future__ import annotations

import re

import pytest

from tests.support.spu_projection_scope_counts import _SQL_ROI_PROJECTION_SCOPE_COUNTS
from tts_erp_v2.analytics.spu_profitability import _implementation as impl

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]

# 每层只被引用一次、会被内联的中间 CTE，必须显式物化。
_MATERIALIZED_CHAIN = (
    "order_facts",
    "exposed_orders",
    "completed_orders",
    "classified_orders",
)

# 实测多物化一层没有收益（199 ms → 216 ms），保持内联。
_NOT_MATERIALIZED = ("line_facts", "completed_case_orders")

_CLAUSES = (
    ("_SQL_ROI_PROJECTION", impl._SQL_ROI_PROJECTION),
    ("_SQL_ROI_PROJECTION_DAILY", impl._SQL_ROI_PROJECTION_DAILY),
    ("_SQL_ROI_PROJECTION_SCOPE_COUNTS", _SQL_ROI_PROJECTION_SCOPE_COUNTS),
)


def _cte_materialized(sql: str, name: str) -> bool:
    match = re.search(rf"^\s*{name}\s+AS\s+(MATERIALIZED\s+)?\(", sql, re.MULTILINE)
    assert match is not None, f"{name} CTE definition not found"
    return bool(match.group(1))


@pytest.mark.parametrize("clause_name", [name for name, _ in _CLAUSES])
@pytest.mark.parametrize("cte", _MATERIALIZED_CHAIN)
def test_projection_chain_ctes_stay_materialized(clause_name: str, cte: str) -> None:
    clause = dict(_CLAUSES)[clause_name]
    assert _cte_materialized(clause.text, cte), (
        f"{clause_name} must declare {cte} AS MATERIALIZED"
    )


@pytest.mark.parametrize("clause_name", [name for name, _ in _CLAUSES])
@pytest.mark.parametrize("cte", _NOT_MATERIALIZED)
def test_unmeasured_ctes_stay_inline(clause_name: str, cte: str) -> None:
    clause = dict(_CLAUSES)[clause_name]
    assert not _cte_materialized(clause.text, cte), (
        f"{clause_name} must not materialize {cte}"
    )
