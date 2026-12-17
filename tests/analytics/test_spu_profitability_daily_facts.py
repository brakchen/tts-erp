"""Parity tests for the SPU daily facts behind the cockpit day pre-aggregation.

The engine stays the only owner of the v10 formula.  These tests prove:

1. Summing the per-(shop, SPU, day) facts of one scope reproduces the window
   facts the window path uses, field by field.
2. Summing the per-(shop, day) scope counts reproduces the window scope
   counts, and the daily facts reproduce the scope row count.
3. The scope counts are defined over the scope catalog selection, never over
   the subset of SPUs that produced a row, so a day pre-aggregation job does
   not have to know the query window's row set.
4. The window path itself is unchanged: read_overview still returns the same
   values the existing engine tests expect.

Only the isolated runner may execute this module; it needs a real PostgreSQL
database.
"""


from __future__ import annotations

from tests.analytics._daily_facts_parity import (
    RowView,
    calculate,
    read_formula_constants_in_snapshot,
    read_overview_in_snapshot,
    read_shop_daily_scope_counts_in_snapshot,
    read_spu_daily_facts_in_snapshot,
    scope_rows,
    sum_spu_daily_facts,
    test_daily_facts_rebuild_the_window_formula_output,
    test_daily_facts_reproduce_the_scope_row_count,
    test_daily_facts_sum_to_the_window_facts_field_by_field,
    test_shop_daily_scope_counts_sum_to_the_window_scope_counts,
)
from tests.analytics._daily_facts_scope import (
    ROUND_HALF_UP,
    _query_reader,
    read_daily_net_profit_in_snapshot,
    test_daily_readers_and_row_rule_keep_the_whole_catalog,
    test_non_active_spu_orders_are_in_the_totals_but_not_in_the_rows,
    test_read_overview_totals_and_daily_net_profit_are_unchanged,
    test_scope_queries_use_the_all_status_catalog_selection,
    test_wide_daily_facts_and_constants_cover_non_active_spus,
    test_wide_daily_facts_rebuild_the_window_totals_of_non_active_spus,
)
from tests.analytics._daily_facts_support import (
    _CALCULATED_AT,
    _DAILY_ADDITIVE_FIELDS,
    _END,
    _Q4,
    _SELLER,
    _SPU_A,
    _SPU_B,
    _SPU_C,
    _SPU_D,
    _SQL_ROI_PROJECTION_SCOPE_COUNTS,
    _START,
    _WINDOW_TO_DAILY,
    PAID_SALES_ORDER_STATUSES,
    Any,
    Decimal,
    ProfitScope,
    Session,
    _catalog_pks,
    _context,
    _daily,
    _isolate_daily_rows,
    _line_id,
    _scope_for,
    _seed_returned_to_seller,
    _sql,
    _sum_daily,
    _window_facts,
    _window_scope_facts,
    _wipe,
    daily_shop,
    date,
    defaultdict,
    pytest,
    pytestmark,
    seeds,
    text,
)

__all__ = [
    "PAID_SALES_ORDER_STATUSES",
    "ROUND_HALF_UP",
    "_CALCULATED_AT",
    "_DAILY_ADDITIVE_FIELDS",
    "_END",
    "_Q4",
    "_SELLER",
    "_SPU_A",
    "_SPU_B",
    "_SPU_C",
    "_SPU_D",
    "_SQL_ROI_PROJECTION_SCOPE_COUNTS",
    "_START",
    "_WINDOW_TO_DAILY",
    "Any",
    "Decimal",
    "ProfitScope",
    "RowView",
    "Session",
    "_catalog_pks",
    "_context",
    "_daily",
    "_isolate_daily_rows",
    "_line_id",
    "_query_reader",
    "_scope_for",
    "_seed_returned_to_seller",
    "_sql",
    "_sum_daily",
    "_window_facts",
    "_window_scope_facts",
    "_wipe",
    "calculate",
    "daily_shop",
    "date",
    "defaultdict",
    "pytest",
    "pytestmark",
    "read_daily_net_profit_in_snapshot",
    "read_formula_constants_in_snapshot",
    "read_overview_in_snapshot",
    "read_shop_daily_scope_counts_in_snapshot",
    "read_spu_daily_facts_in_snapshot",
    "scope_rows",
    "seeds",
    "sum_spu_daily_facts",
    "test_daily_facts_rebuild_the_window_formula_output",
    "test_daily_facts_reproduce_the_scope_row_count",
    "test_daily_facts_sum_to_the_window_facts_field_by_field",
    "test_daily_readers_and_row_rule_keep_the_whole_catalog",
    "test_non_active_spu_orders_are_in_the_totals_but_not_in_the_rows",
    "test_read_overview_totals_and_daily_net_profit_are_unchanged",
    "test_scope_queries_use_the_all_status_catalog_selection",
    "test_shop_daily_scope_counts_sum_to_the_window_scope_counts",
    "test_wide_daily_facts_and_constants_cover_non_active_spus",
    "test_wide_daily_facts_rebuild_the_window_totals_of_non_active_spus",
    "text",
]
