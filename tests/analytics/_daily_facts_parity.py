"""日事实与窗口事实的一致性用例：逐字段求和、公式重建、范围行数与行数复现（由 tests/analytics/test_spu_profitability_daily_facts.py 无损拆分）。"""


from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from tests.analytics._daily_facts_support import (
    _CALCULATED_AT,
    _WINDOW_TO_DAILY,
    _catalog_pks,
    _scope_for,
    _sum_daily,
    _window_facts,
    _window_scope_facts,
)
from tts_erp_v2.analytics.spu_profitability import (
    RowView,
    read_formula_constants_in_snapshot,
    read_overview_in_snapshot,
    read_shop_daily_scope_counts_in_snapshot,
    read_spu_daily_facts_in_snapshot,
    scope_rows,
    sum_spu_daily_facts,
)
from tts_erp_v2.analytics.spu_profitability._formula_v10 import calculate


def test_daily_facts_sum_to_the_window_facts_field_by_field(
    db_engine, daily_shop
) -> None:
    """The daily facts of one SPU add up to the window facts of that SPU.

    Every additive formula input is compared, per SPU and per field, with the
    value the window path reads.  The daily query splits the same rows by the
    same order timestamp the window filter uses, so no order is counted twice
    and no order is lost.
    """

    shop_pk, spus = daily_shop
    scope = _scope_for(shop_pk)
    with Session(db_engine) as session:
        facts = read_spu_daily_facts_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT
        )
        window = _window_facts(session, scope=scope, shop_pk=shop_pk)

    assert facts
    assert {fact.report_day for fact in facts} == {
        date(2026, 9, 1),
        date(2026, 9, 2),
        date(2026, 9, 3),
    }
    sums = _sum_daily(facts)
    for source, mapping in _WINDOW_TO_DAILY.items():
        for spu_pk, window_row in window[source].items():
            daily = sums.get(spu_pk, {})
            for column, field in mapping.items():
                assert daily.get(field, 0) == (window_row[column] or 0), (
                    source,
                    column,
                    spu_pk,
                )

    a = sums[spus["a"]]
    assert a["spend_usd"] == Decimal("14.00")
    assert a["ad_orders"] == 7
    assert a["order_count"] == 2
    assert a["units_sold"] == 3
    assert a["sales_vnd"] == Decimal(1316500)
    assert a["cancelled_orders"] == 2
    assert a["refund_order_count"] == 1
    assert a["refund_only_qty"] == 1
    assert a["refund_cancelled_qty"] == 2
    assert a["refund_cancelled_missing_lines"] == 1
    # Strict full loss = completed and (returned to seller, or delivered /
    # arrived overseas with a refund that covers the whole order GMV).  The
    # refunded order A2 is DELIVERED and its completed case refunds 263300,
    # which is its whole order GMV, so it counts next to the returned-to-
    # seller order A4.  Only A4 is CANCELLED, so the cancelled quantity stays 1.
    assert a["strict_full_loss_qty"] == 2
    assert a["strict_full_loss_order_count"] == 2
    assert a["strict_full_loss_cancelled_qty"] == 1

    b = sums[spus["b"]]
    assert b["spend_usd"] == Decimal("2.50")
    assert b["order_count"] == 2
    assert b["units_sold"] == 4
    assert b["sales_vnd"] == Decimal(1843100)
    assert b["cancelled_orders"] == 0
    assert b["refund_order_count"] == 0
    assert b["strict_full_loss_order_count"] == 0

    assert spus["c"] not in sums


def test_daily_facts_rebuild_the_window_formula_output(
    db_engine, daily_shop
) -> None:
    """Summing the daily facts and calling calculate() rebuilds the window row.

    The engine stays the owner of the formula: the read side only sums the
    additive facts and hands them to the engine's own calculate().
    """

    shop_pk, spus = daily_shop
    scope = _scope_for(shop_pk)
    with Session(db_engine) as session:
        facts = read_spu_daily_facts_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT
        )
        constants = read_formula_constants_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT
        )
        overview = read_overview_in_snapshot(
            session,
            scope=scope,
            view=RowView(limit=500),
            calculated_at=_CALCULATED_AT,
        )

    rows = {item.spu_pk: item for item in overview.items}
    assert set(rows) == {spus["a"], spus["b"]}
    for spu_pk, row in rows.items():
        spu_facts = [fact for fact in facts if fact.spu_pk == spu_pk]
        assert spu_facts
        spu_constants = constants.for_spu(spu_pk)
        assert spu_constants is not None
        output = calculate(
            sum_spu_daily_facts(
                spu_facts, constants=spu_constants, fx=constants.fx
            )
        )
        assert output.spend_cny == row.spend
        assert output.ad_gmv_cny == row.gmv_ad
        assert output.sales_cny == row.sales
        assert output.effective_sales_cny == row.effective_sales
        assert output.gmv_sales_cny == row.gmv_sales
        assert output.net_revenue_cny == row.net_revenue
        assert output.net_profit_cny == row.net_profit
        assert output.platform_fee_cny == row.platform_fee
        assert output.strict_full_loss_cost_cny == row.strict_full_loss_cost
        assert output.cogs_all_cny == row.cogs_total
        assert output.roi_real == row.roi_real
        assert output.roi_breakeven == row.roi_breakeven
        assert output.cpa_cny == row.cpa
        assert output.ad_system_actual_roi == row.ad_system_actual_roi
        assert output.total_orders == row.total_orders
        assert output.effective_order_count == row.effective_order_count
        assert output.refund_order_count == row.refund_order_count
        assert (
            output.strict_full_loss_order_count
            == row.strict_full_loss_order_count
        )
        assert spu_constants.unit_cost_cny == row.unit_cost_used
        assert spu_constants.unsettled_fee_rate == row.fee_rate_used
        assert spu_constants.cost_source == row.cost_source
        assert spu_constants.fee_source == row.fee_source


def test_shop_daily_scope_counts_sum_to_the_window_scope_counts(
    db_engine, daily_shop
) -> None:
    """The daily scope counts add up to the window scope counts.

    Both sides are defined over the same all-status catalog selection, so the
    daily counts do not depend on which SPUs produced a row.
    """

    shop_pk, _ = daily_shop
    scope = _scope_for(shop_pk)
    with Session(db_engine) as session:
        daily = read_shop_daily_scope_counts_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT
        )
        window = _window_scope_facts(session, scope=scope, shop_pk=shop_pk)

    totals = {
        "order_count": 0,
        "cancelled_order_count": 0,
        "domestic_cancelled_order_count": 0,
        "overseas_cancelled_order_count": 0,
        "refund_order_count": 0,
        "current_strict_full_loss_order_count": 0,
        "gmv_vnd": Decimal(0),
    }
    for row in daily:
        totals["order_count"] += row.order_count
        totals["cancelled_order_count"] += row.cancelled_order_count
        totals["domestic_cancelled_order_count"] += (
            row.domestic_cancelled_order_count
        )
        totals["overseas_cancelled_order_count"] += (
            row.overseas_cancelled_order_count
        )
        totals["refund_order_count"] += row.refund_order_count
        totals["current_strict_full_loss_order_count"] += (
            row.current_strict_full_loss_order_count
        )
        totals["gmv_vnd"] += row.gmv_vnd

    assert totals["order_count"] == window["orders"]["order_count"]
    assert (
        totals["cancelled_order_count"]
        == window["orders"]["cancelled_order_count"]
    )
    assert (
        totals["domestic_cancelled_order_count"]
        == window["orders"]["domestic_cancelled_order_count"]
    )
    assert (
        totals["overseas_cancelled_order_count"]
        == window["orders"]["overseas_cancelled_order_count"]
    )
    assert totals["gmv_vnd"] == window["orders"]["gmv"]
    assert (
        totals["refund_order_count"] == window["refunds"]["refund_order_count"]
    )
    assert (
        totals["current_strict_full_loss_order_count"]
        == window["projection"]["current_strict_full_loss_order_count"]
    )

    assert totals["order_count"] == 4
    assert totals["cancelled_order_count"] == 3
    assert totals["domestic_cancelled_order_count"] == 3
    assert totals["overseas_cancelled_order_count"] == 0
    assert totals["refund_order_count"] == 2
    # A2 and A4 of SPU A plus D1, the delivered and fully refunded order of
    # the non-active SPU D that the all-status selection keeps.
    assert totals["current_strict_full_loss_order_count"] == 3
    assert totals["gmv_vnd"] == Decimal(4081150)
    assert {row.report_day for row in daily} == {
        date(2026, 9, 1),
        date(2026, 9, 2),
        date(2026, 9, 3),
    }


def test_daily_facts_reproduce_the_scope_row_count(
    db_engine, daily_shop
) -> None:
    """The daily facts reproduce which SPUs keep a row.

    A SPU keeps its row when it has an ad, sales, row-status or refund fact
    or at least one strict full-loss order.  SPU C is in the catalog without
    any activity, so it never produces a row.  totals.row_count no longer
    follows that row rule: it counts every SPU of the wide set.
    """

    shop_pk, spus = daily_shop
    scope = _scope_for(shop_pk)
    with Session(db_engine) as session:
        facts = read_spu_daily_facts_in_snapshot(
            session, scope=scope, calculated_at=_CALCULATED_AT
        )
        catalog_pks = _catalog_pks(session, scope)
        overview = read_overview_in_snapshot(
            session,
            scope=scope,
            view=RowView(limit=500),
            calculated_at=_CALCULATED_AT,
        )

    assert spus["c"] in catalog_pks
    rows = scope_rows(catalog_pks, facts, include_without_activity=False)
    assert rows == (spus["a"], spus["b"])
    # totals.row_count 按宽集合统计（不按活动范围裁剪）：店铺内全部 SPU。
    assert overview.totals.row_count == 4
