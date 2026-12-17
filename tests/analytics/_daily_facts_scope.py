"""全 catalog 范围与非活跃 SPU 用例：all-status catalog 选择、总览未变、wide 日事实重建（由 tests/analytics/test_spu_profitability_daily_facts.py 无损拆分）。"""


from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.analytics._daily_facts_support import (
    _CALCULATED_AT,
    _END,
    _Q4,
    _START,
    _catalog_pks,
    _scope_for,
)
from tests.api import test_spu_roi_api as seeds
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    RowView,
    _daily,
    _query_reader,
    read_daily_net_profit_in_snapshot,
    read_formula_constants_in_snapshot,
    read_overview_in_snapshot,
    read_shop_daily_scope_counts_in_snapshot,
    read_spu_daily_facts_in_snapshot,
    scope_rows,
    sum_spu_daily_facts,
)
from tts_erp_v2.analytics.spu_profitability._formula_v10 import calculate


def test_scope_queries_use_the_all_status_catalog_selection(
    db_engine, daily_shop, monkeypatch
) -> None:
    """Pin: the totals are defined over every SPU of the shop.

    The scope-level distinct counts and the money totals cover every SPU of
    the scope's shop(s) regardless of the catalog status, because non-active
    SPUs carry real orders and ad spend.  They must not fall back to the
    subset of SPUs that produced a row (the row-activity rule) nor to the
    active-only catalog.  The rows and the row count stay the active
    catalog's.  This test fails if the totals are ever built with a smaller
    SPU set.
    """

    shop_pk, spus = daily_shop
    scope = _scope_for(shop_pk)
    captured: list[dict[str, Any]] = []
    original = _query_reader.read_batch

    def _capture(session, queries):
        captured.append(dict(queries))
        return original(session, queries)

    monkeypatch.setattr(_query_reader, "read_batch", _capture)
    with Session(db_engine) as session:
        read_overview_in_snapshot(
            session,
            scope=scope,
            view=RowView(limit=500),
            calculated_at=_CALCULATED_AT,
        )
        read_shop_daily_scope_counts_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT
        )
        active_pks = _catalog_pks(session, scope)
        all_status_pks = _daily.counting_scope_pks(session, scope)

    assert spus["d"] in all_status_pks
    assert spus["d"] not in active_pks
    assert set(active_pks) < set(all_status_pks)

    # The window path: the fact batch and the scope batch both cover every
    # SPU of the shop; the rows are filtered back to the active catalog.
    fact_batch = next(batch for batch in captured if "ads" in batch)
    scope_batch = next(batch for batch in captured if "orders" in batch)
    assert list(fact_batch["projection"].params["selected_pks"]) == all_status_pks
    # The projection chain is merged: the scope counters come from the same
    # statement as the per-SPU rows, so the scope batch no longer carries a
    # second projection statement.
    assert "projection" not in scope_batch

    # The daily scope counts use the same all-status selection.
    daily_batch = captured[-1]
    assert list(daily_batch["projection"].params["selected_pks"]) == all_status_pks

    scope_queries = [
        query
        for batch in captured
        for query in batch.values()
        if "pks" in query.params
    ]
    assert len(scope_queries) == 4
    for query in scope_queries:
        assert list(query.params["pks"]) == all_status_pks
        assert list(query.params["pks"]) != active_pks


def test_non_active_spu_orders_are_in_the_totals_but_not_in_the_rows(
    db_engine, daily_shop
) -> None:
    """A non-active SPU has no row, but its orders and money count in the totals.

    Non-active SPUs carry real orders and ad spend.  The rows and the row
    count stay the active catalog's, while the scope-level distinct counts
    and the money totals cover every SPU of the shop regardless of the
    catalog status.
    """

    shop_pk, spus = daily_shop
    scope = _scope_for(shop_pk)
    with Session(db_engine) as session:
        overview = read_overview_in_snapshot(
            session,
            scope=scope,
            view=RowView(limit=500),
            calculated_at=_CALCULATED_AT,
        )
        whole_catalog = read_overview_in_snapshot(
            session,
            scope=ProfitScope(
                shop_pk=shop_pk,
                start_date=_START,
                end_date=_END,
                include_inactive=True,
            ),
            view=RowView(limit=500),
            calculated_at=_CALCULATED_AT,
        )

    assert spus["d"] not in {item.spu_pk for item in overview.items}
    assert spus["d"] in {item.spu_pk for item in whole_catalog.items}
    assert overview.total == 2
    assert overview.totals.row_count == 4
    assert overview.totals.order_count == 4
    assert overview.totals.cancelled_order_count == 3
    assert overview.totals.domestic_cancelled_order_count == 3
    assert overview.totals.overseas_cancelled_order_count == 0
    assert overview.totals.refund_order_count == 2
    assert overview.totals.total_orders == 7
    expected_gmv = (
        Decimal(4081150) * Decimal("6.7686473") / Decimal(26330)
    ).quantize(_Q4, rounding=ROUND_HALF_UP)
    assert (
        overview.totals.gmv.quantize(_Q4, rounding=ROUND_HALF_UP) == expected_gmv
    )
    # 金额与计数同口径：totals 的金额等于全目录（全部状态）口径的金额。
    for field in (
        "spend",
        "sales",
        "effective_sales",
        "refund_net_amount",
        "strict_full_loss_cost",
        "net_revenue",
        "cogs_total",
        "net_profit",
        "gmv",
    ):
        assert getattr(overview.totals, field) == getattr(
            whole_catalog.totals, field
        ), field
    assert overview.totals.order_count == whole_catalog.totals.order_count


def test_read_overview_totals_and_daily_net_profit_are_unchanged(
    db_engine,
) -> None:
    """The window path still returns the values the engine tests expect.

    The canonical scenario A is unchanged: the same net profit, the same ad
    ROI and the same daily net profit series the engine produced before the
    daily facts existed.
    """

    with Session(db_engine) as seed_session:
        spu_pk = seeds._seed(seed_session, seeds._seed_scenario_a)
        shop_pk = int(
            seed_session.execute(
                text(
                    "SELECT shop_pk FROM commerce.products_spu WHERE id = :pk"
                ),
                {"pk": spu_pk},
            ).scalar_one()
        )

    with Session(db_engine) as session:
        overview = read_overview_in_snapshot(
            session,
            scope=ProfitScope(shop_pk=shop_pk),
            view=RowView(search="TEST_ROI_SPU_A"),
            calculated_at=_CALCULATED_AT,
        )
        daily_profit = read_daily_net_profit_in_snapshot(
            session,
            scope=ProfitScope(shop_pk=shop_pk),
            calculated_at=_CALCULATED_AT,
        )

    assert overview.total == 1
    assert overview.totals.row_count == 1
    assert overview.items[0].net_profit.quantize(
        _Q4, rounding=ROUND_HALF_UP
    ) == Decimal(seeds.m4(seeds.scenario_a_net_profit_cny()))
    assert overview.items[0].ad_system_actual_roi == Decimal(5)
    assert overview.items[0].ad_system_max_ad_spend.quantize(
        _Q4, rounding=ROUND_HALF_UP
    ) == Decimal(seeds.m4(seeds.scenario_a_max_ad_spend_cny()))
    assert overview.totals.ad_system_remaining_ad_spend_capacity.quantize(
        _Q4, rounding=ROUND_HALF_UP
    ) == Decimal(seeds.m4(seeds.scenario_a_net_profit_cny()))
    assert overview.basis.rubric_version == "v10"
    assert overview.basis.display_currency == "CNY"

    # The daily net profit path is untouched: one day, the seeded order, the
    # settled and unsettled sales of the window.
    assert [entry.day for entry in daily_profit] == [date(2026, 9, 1)]
    expected = (
        (Decimal(2633000) - Decimal(526600))
        * (Decimal(1) - Decimal("0.308"))
        / (Decimal(26330) / Decimal("6.7686473"))
        - Decimal(5) * Decimal(40)
        - Decimal(10) * Decimal("6.7686473")
    ).quantize(_Q4, rounding=ROUND_HALF_UP)
    assert daily_profit[0].net_profit_cny.quantize(
        _Q4, rounding=ROUND_HALF_UP
    ) == expected


def test_daily_readers_and_row_rule_keep_the_whole_catalog(
    db_engine, daily_shop
) -> None:
    """The daily readers and the row rule keep every catalog SPU when asked.

    ``include_inactive`` reads the whole catalog regardless of status and
    ``include_without_activity`` keeps the SPUs that have no fact at all, so
    one pre-aggregation job can serve every reader. Formula constants use
    the shared measured-fee / baseline resolver.
    """

    shop_pk, spus = daily_shop
    scope = ProfitScope(
        shop_pk=shop_pk,
        start_date=_START,
        end_date=_END,
        include_inactive=True,
    )
    with Session(db_engine) as session:
        facts = read_spu_daily_facts_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT
        )
        constants = read_formula_constants_in_snapshot(
            session,
            scope=scope,
            calculated_at=_CALCULATED_AT,
        )

    fact_pks = {fact.spu_pk for fact in facts}
    assert spus["d"] in fact_pks
    assert spus["c"] not in fact_pks
    catalog_pks = (spus["a"], spus["b"], spus["c"], spus["d"])
    assert scope_rows(
        catalog_pks, facts, include_without_activity=True
    ) == catalog_pks
    assert {entry.spu_pk for entry in constants.by_spu} == set(catalog_pks)
    assert {entry.fee_source for entry in constants.by_spu} == {"baseline"}
    assert {entry.unsettled_fee_rate for entry in constants.by_spu} == {
        seeds.FEE_BASELINE
    }


def test_wide_daily_facts_and_constants_cover_non_active_spus(
    db_engine, daily_shop
) -> None:
    """宽集合（大盘）口径覆盖非在售 SPU；默认口径（明细集合）不变。

    窗口 totals 是宽集合求和（row_count 含 DELETED 的 SPU）：若日级事实只覆盖
    在售集合，非在售但仍有订单的 SPU 就会从 totals 里漏掉。
    """

    shop_pk, spus = daily_shop
    scope = _scope_for(shop_pk)
    with Session(db_engine) as session:
        listed = read_spu_daily_facts_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT
        )
        wide = read_spu_daily_facts_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT, wide=True
        )
        listed_constants = read_formula_constants_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT
        )
        wide_constants = read_formula_constants_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT, wide=True
        )

    listed_pks = {fact.spu_pk for fact in listed}
    wide_pks = {fact.spu_pk for fact in wide}
    # 默认口径仍然只覆盖明细集合（在售）。
    assert spus["d"] not in listed_pks
    assert listed_constants.for_spu(spus["d"]) is None
    # 宽集合覆盖非在售 SPU：它有订单，因此有事实，也有自己的成本与费率常量。
    assert spus["d"] in wide_pks
    assert wide_constants.for_spu(spus["d"]) is not None
    # 宽集合是明细集合的超集。
    assert listed_pks <= wide_pks


def test_wide_daily_facts_rebuild_the_window_totals_of_non_active_spus(
    db_engine, daily_shop
) -> None:
    """宽集合的日级事实求和后，窗口 totals 与引擎现算逐字段相等。

    这一条是 PR2b 的口径护栏：作业按宽集合落库，读侧才能重建出与窗口
    read_overview 相同的 totals（含非在售 SPU 的金额）。
    """

    shop_pk, spus = daily_shop
    scope = _scope_for(shop_pk)
    with Session(db_engine) as session:
        wide = read_spu_daily_facts_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT, wide=True
        )
        constants = read_formula_constants_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT, wide=True
        )
        overview = read_overview_in_snapshot(
            session,
            scope=scope,
            view=RowView(limit=500),
            calculated_at=_CALCULATED_AT,
        )

    by_spu: dict[int, list] = defaultdict(list)
    for fact in wide:
        by_spu[fact.spu_pk].append(fact)
    totals = {
        "spend": Decimal(0),
        "sales": Decimal(0),
        "net_revenue": Decimal(0),
        "net_profit": Decimal(0),
    }
    for spu_pk, facts in by_spu.items():
        entry = constants.for_spu(spu_pk)
        assert entry is not None
        output = calculate(
            sum_spu_daily_facts(facts, constants=entry, fx=constants.fx)
        )
        totals["spend"] += output.spend_cny
        totals["sales"] += output.sales_cny
        totals["net_revenue"] += output.net_revenue_cny
        totals["net_profit"] += output.net_profit_cny

    # 宽集合包含非在售 SPU：它的金额进了 totals。
    assert spus["d"] in by_spu
    for field, expected in (
        ("spend", overview.totals.spend),
        ("sales", overview.totals.sales),
        ("net_revenue", overview.totals.net_revenue),
        ("net_profit", overview.totals.net_profit),
    ):
        assert totals[field] == expected, field
