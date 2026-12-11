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

from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api import test_spu_roi_api as seeds
from tests.support.spu_projection_scope_counts import _SQL_ROI_PROJECTION_SCOPE_COUNTS
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    RowView,
    _context,
    _daily,
    _query_reader,
    _sql,
    read_daily_net_profit_in_snapshot,
    read_formula_constants_in_snapshot,
    read_overview_in_snapshot,
    read_shop_daily_scope_counts_in_snapshot,
    read_spu_daily_facts_in_snapshot,
    scope_rows,
    sum_spu_daily_facts,
)
from tts_erp_v2.analytics.spu_profitability._formula_v10 import calculate
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_integration]

_SELLER = "TEST_DAILY_SELLER"
_SPU_A = "TEST_DAILY_SPU_A"
_SPU_B = "TEST_DAILY_SPU_B"
_SPU_C = "TEST_DAILY_SPU_C"
_SPU_D = "TEST_DAILY_SPU_D"
_START = date(2026, 9, 1)
_END = date(2026, 9, 3)
# The projection window rolls with calculated_at; the frozen clock keeps the
# seeded September orders inside the projection sample window for ever.
_CALCULATED_AT = seeds._PROJECTION_FROZEN_NOW
_Q4 = Decimal("0.0001")

# Window SQL column -> daily fact field.  Every column listed here is
# additive by day: the daily query splits the same rows by the same order
# timestamp the window filter uses, so one order lands in exactly one day.
_WINDOW_TO_DAILY = {
    "ad": {
        "spend": "spend_usd",
        "gmv_ad": "ad_gmv_usd",
        "ad_orders": "ad_orders",
    },
    "sales": {
        "order_count": "order_count",
        "units_sold": "units_sold",
        "sales_vnd": "sales_vnd",
        "settled_net_vnd": "settled_net_vnd",
        "settled_sales_vnd": "settled_sales_vnd",
        "unsettled_sales_vnd": "unsettled_sales_vnd",
        "confirmed_unsettled_refund_vnd": "confirmed_unsettled_refund_vnd",
        "settled_order_count": "settled_order_count",
    },
    "row_status": {
        "cancelled_order_count": "cancelled_orders",
        "domestic_cancelled_order_count": "domestic_cancelled_orders",
        "overseas_cancelled_order_count": "overseas_cancelled_orders",
        "cancelled_sales": "cancelled_sales_vnd",
        "refund_order_count": "refund_order_count",
    },
    "refunds": {
        "refund_only_qty": "refund_only_qty",
        "refund_only_amount": "refund_only_vnd",
        "refund_return_qty": "refund_return_qty",
        "refund_return_amount": "refund_return_vnd",
        "refund_cancelled_qty": "refund_cancelled_qty",
        "refund_cancelled_amount": "refund_cancelled_vnd",
        "refund_cancelled_missing_lines": "refund_cancelled_missing_lines",
    },
    "projection": {
        "current_strict_full_loss_cancelled_qty": "strict_full_loss_cancelled_qty",
        "current_strict_full_loss_qty": "strict_full_loss_qty",
        "current_strict_full_loss_order_count": "strict_full_loss_order_count",
    },
}

_DAILY_ADDITIVE_FIELDS = (
    "spend_usd",
    "ad_gmv_usd",
    "ad_orders",
    "order_count",
    "settled_order_count",
    "cancelled_orders",
    "domestic_cancelled_orders",
    "overseas_cancelled_orders",
    "units_sold",
    "strict_full_loss_cancelled_qty",
    "strict_full_loss_qty",
    "strict_full_loss_order_count",
    "refund_order_count",
    "refund_only_qty",
    "refund_return_qty",
    "refund_cancelled_qty",
    "refund_cancelled_missing_lines",
    "sales_vnd",
    "settled_net_vnd",
    "settled_sales_vnd",
    "unsettled_sales_vnd",
    "confirmed_unsettled_refund_vnd",
    "refund_only_vnd",
    "refund_return_vnd",
    "refund_cancelled_vnd",
    "cancelled_sales_vnd",
)


def _wipe(db_engine) -> None:
    seeds._wipe(db_engine)
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM commerce.products_spu "
                "WHERE spu_id LIKE 'TEST_DAILY_%'"
            )
        )
        conn.execute(
            text(
                "DELETE FROM commerce.shops "
                "WHERE shop_id LIKE 'TEST_DAILY_%'"
            )
        )
        conn.execute(
            text(
                "DELETE FROM integration.credentials "
                "WHERE external_account_id LIKE 'TEST_DAILY_%'"
            )
        )


@pytest.fixture(autouse=True)
def _isolate_daily_rows(db_engine):
    """Own the TEST_DAILY_ namespace and the USD FX snapshot of this module."""

    _wipe(db_engine)
    seeds._seed_fx(db_engine)
    yield
    _wipe(db_engine)
    seeds._del_fx(db_engine)


def _line_id(session, external_line_id: str) -> int:
    return int(
        session.execute(
            text(
                "SELECT id FROM commerce.sales_order_lines "
                "WHERE external_line_id = :ext LIMIT 1"
            ),
            {"ext": external_line_id},
        ).scalar_one()
    )


def _seed_returned_to_seller(session, order_pk: int, label: str) -> None:
    """Give one order the terminal loss evidence the projection looks for."""

    shipment_id = session.execute(
        text(
            "INSERT INTO fulfillment.shipments "
            "(order_pk, external_package_id, status) "
            "VALUES (:order_pk, :pkg, 'RETURNED_TO_SELLER') RETURNING id"
        ),
        {"order_pk": order_pk, "pkg": f"TEST_DAILY_PKG_{label}"},
    ).scalar_one()
    session.execute(
        text(
            "INSERT INTO fulfillment.tracking_events "
            "(shipment_id, external_event_key, action_code, event_at, description) "
            "VALUES (:shipment_id, :key, 80101, now(), "
            "'Your package was returned to seller by the shipping provider.')"
        ),
        {
            "shipment_id": shipment_id,
            "key": f"TEST_DAILY_EVENT_{label}",
        },
    )


@pytest.fixture
def daily_shop(db_engine) -> tuple[int, dict[str, int]]:
    """One shop with four SPUs over three local days.

    SPU A carries ad spend, a settled order, a refunded order, a cancelled
    order and a terminal full loss across three days.  SPU B shares the
    settled order with SPU A (cross-SPU distinct counts) and owns an order
    on the third day.  SPU C is in the catalog without any activity, so it
    never produces a row.  SPU D is not active (DELETED), so it never
    produces a row either, but its orders still count in the scope totals.
    """

    with Session(db_engine) as session:
        shop_pk = seeds._seed_shop(session, _SELLER)
        spu_a = seeds._seed_spu(session, shop_pk, _SPU_A)
        spu_b = seeds._seed_spu(session, shop_pk, _SPU_B)
        spu_c = seeds._seed_spu(session, shop_pk, _SPU_C)
        spu_d = seeds._seed_spu(session, shop_pk, _SPU_D, status="DELETED")

        seeds._seed_ad_dump(
            session,
            seller=_SELLER,
            product_id=_SPU_A,
            campaign_id="TEST_DAILY_CAMP_A1",
            spend="10.00",
            orders="5",
            gmv="50.00",
            day="2026-09-01",
        )
        seeds._seed_ad_dump(
            session,
            seller=_SELLER,
            product_id=_SPU_A,
            campaign_id="TEST_DAILY_CAMP_A2",
            spend="4.00",
            orders="2",
            gmv="20.00",
            day="2026-09-02",
        )
        seeds._seed_ad_dump(
            session,
            seller=_SELLER,
            product_id=_SPU_B,
            campaign_id="TEST_DAILY_CAMP_B1",
            spend="2.50",
            orders="1",
            gmv="10.00",
            day="2026-09-03",
        )

        order_a1 = seeds._seed_order_line(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_a,
            order_id="TEST_DAILY_ORDER_A1",
            status="DELIVERED",
            line_ext="TEST_DAILY_LINE_A1",
            qty="2",
            unit_price="526600",
            paid=True,
            paid_iso="2026-09-01T08:00:00+00:00",
            order_iso="2026-09-01T08:00:00+00:00",
        )
        seeds._seed_extra_order_line(
            session,
            order_id="TEST_DAILY_ORDER_A1",
            spu_pk=spu_b,
            line_ext="TEST_DAILY_LINE_A1_B",
            qty="1",
            unit_price="263300",
        )
        seeds._seed_settlement(
            session,
            order_pk=order_a1,
            external_id="TEST_DAILY_TXN_A1",
            amount_vnd="1000000",
        )

        order_a2 = seeds._seed_order_line(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_a,
            order_id="TEST_DAILY_ORDER_A2",
            status="DELIVERED",
            line_ext="TEST_DAILY_LINE_A2",
            qty="1",
            unit_price="263300",
            paid=True,
            paid_iso="2026-09-02T08:00:00+00:00",
            order_iso="2026-09-02T08:00:00+00:00",
        )
        seeds._seed_case(
            session,
            shop_pk=shop_pk,
            order_pk=order_a2,
            ext_case="TEST_DAILY_CASE_A2",
            case_type="REFUND_ONLY",
            status="RETURN_OR_REFUND_REQUEST_COMPLETE",
            lines=[
                (
                    _line_id(session, "TEST_DAILY_LINE_A2"),
                    "TEST_DAILY_CLINE_A2",
                    "1",
                    "263300",
                )
            ],
        )

        order_a3 = seeds._seed_order_line(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_a,
            order_id="TEST_DAILY_ORDER_A3",
            status="CANCELLED",
            line_ext="TEST_DAILY_LINE_A3",
            qty="2",
            unit_price="131650",
            paid=True,
            paid_iso="2026-09-02T09:00:00+00:00",
            order_iso="2026-09-02T09:00:00+00:00",
        )
        seeds._seed_case(
            session,
            shop_pk=shop_pk,
            order_pk=order_a3,
            ext_case="TEST_DAILY_CASE_A3",
            case_type="CANCELLATION",
            status="CANCELLATION_REQUEST_COMPLETE",
            lines=[
                (
                    _line_id(session, "TEST_DAILY_LINE_A3"),
                    "TEST_DAILY_CLINE_A3",
                    "1",
                    "131650",
                ),
                (
                    _line_id(session, "TEST_DAILY_LINE_A3"),
                    "TEST_DAILY_CLINE_A3_B",
                    "1",
                    None,
                ),
            ],
        )

        order_a4 = seeds._seed_order_line(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_a,
            order_id="TEST_DAILY_ORDER_A4",
            status="CANCELLED",
            line_ext="TEST_DAILY_LINE_A4",
            qty="1",
            unit_price="263300",
            paid=True,
            paid_iso="2026-09-03T08:00:00+00:00",
            order_iso="2026-09-03T08:00:00+00:00",
        )
        _seed_returned_to_seller(session, order_a4, "A4")

        seeds._seed_order_line(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_b,
            order_id="TEST_DAILY_ORDER_B1",
            status="DELIVERED",
            line_ext="TEST_DAILY_LINE_B1",
            qty="3",
            unit_price="526600",
            paid=True,
            paid_iso="2026-09-03T09:00:00+00:00",
            order_iso="2026-09-03T09:00:00+00:00",
        )

        order_d1 = seeds._seed_order_line(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_d,
            order_id="TEST_DAILY_ORDER_D1",
            status="DELIVERED",
            line_ext="TEST_DAILY_LINE_D1",
            qty="1",
            unit_price="263300",
            paid=True,
            paid_iso="2026-09-02T08:00:00+00:00",
            order_iso="2026-09-02T08:00:00+00:00",
        )
        seeds._seed_case(
            session,
            shop_pk=shop_pk,
            order_pk=order_d1,
            ext_case="TEST_DAILY_CASE_D1",
            case_type="REFUND_ONLY",
            status="RETURN_OR_REFUND_REQUEST_COMPLETE",
            lines=[
                (
                    _line_id(session, "TEST_DAILY_LINE_D1"),
                    "TEST_DAILY_CLINE_D1",
                    "1",
                    "263300",
                )
            ],
        )
        seeds._seed_order_line(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_d,
            order_id="TEST_DAILY_ORDER_D2",
            status="CANCELLED",
            line_ext="TEST_DAILY_LINE_D2",
            qty="1",
            unit_price="131650",
            paid=True,
            paid_iso="2026-09-03T08:00:00+00:00",
            order_iso="2026-09-03T08:00:00+00:00",
        )

        session.commit()
    return shop_pk, {"a": spu_a, "b": spu_b, "c": spu_c, "d": spu_d}


def _scope_for(shop_pk: int) -> ProfitScope:
    return ProfitScope(shop_pk=shop_pk, start_date=_START, end_date=_END)


def _catalog_pks(session, scope: ProfitScope) -> list[int]:
    return [
        int(cat["spu_pk"]) for cat in _daily.daily_scope_catalog(session, scope)
    ]


def _window_facts(
    session, *, scope: ProfitScope, shop_pk: int
) -> dict[str, dict[int, Any]]:
    """Read the window facts with the engine's own window SQL."""

    reporting_tz = _context._shop_reporting_timezone(session, shop_pk=shop_pk)
    ws_dt, we_dt = _context._window_dates(
        scope.start_date, scope.end_date, reporting_tz
    )
    catalog = _daily.daily_scope_catalog(session, scope)
    selected_pks = [int(cat["spu_pk"]) for cat in catalog]
    seller_ids = sorted(
        {str(cat["shop_id"]) for cat in catalog if cat.get("shop_id")}
    )
    ad_start, ad_end = _context._ad_window_dates(scope.start_date, scope.end_date)
    common = {
        "selected_pks": selected_pks,
        "selected_seller_ids": seller_ids,
        "ws": ws_dt,
        "we": we_dt,
        "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        "st0": _context._CASE_COMPLETED_STATUSES[0],
        "st1": _context._CASE_COMPLETED_STATUSES[1],
    }
    projection_params = _daily.daily_projection_params(
        selected_pks=selected_pks,
        reporting_tz=reporting_tz,
        ws_dt=ws_dt,
        we_dt=we_dt,
        body_ws_dt=None,
        body_we_dt=None,
        calculated_at=_CALCULATED_AT,
    )
    rows = {
        "ad": session.execute(
            _sql._SQL_ROI_AD,
            {**common, "ad_start": ad_start, "ad_end": ad_end},
        )
        .mappings()
        .all(),
        "sales": session.execute(_sql._SQL_ROI_SALES, common).mappings().all(),
        "row_status": session.execute(
            _sql._SQL_ROI_ROW_STATUS,
            {**common, "ac": _context._TRACK_ACTION_CODE_OVERSEAS},
        )
        .mappings()
        .all(),
        "refunds": session.execute(_sql._SQL_ROI_REFUNDS, common)
        .mappings()
        .all(),
        "projection": session.execute(
            _sql._SQL_ROI_PROJECTION, projection_params
        )
        .mappings()
        .all(),
    }
    # The merged projection statement groups by GROUPING SETS ((spu_pk), ()),
    # so it also returns one all-scope row with spu_pk IS NULL. Production skips
    # that row when it builds the per-SPU map (see _projection_scope_counts);
    # the window facts compared here are the per-SPU rows only.
    return {
        name: {int(row["spu_pk"]): row for row in values if row["spu_pk"] is not None}
        for name, values in rows.items()
    }


def _window_scope_facts(
    session, *, scope: ProfitScope, shop_pk: int
) -> dict[str, Any]:
    """Read the window scope counts with the engine's own scope SQL."""

    reporting_tz = _context._shop_reporting_timezone(session, shop_pk=shop_pk)
    ws_dt, we_dt = _context._window_dates(
        scope.start_date, scope.end_date, reporting_tz
    )
    selected_pks = _daily.counting_scope_pks(session, scope)
    scope_params = {
        "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        "pks": selected_pks,
        "st0": _context._CASE_COMPLETED_STATUSES[0],
        "st1": _context._CASE_COMPLETED_STATUSES[1],
        "ac": _context._TRACK_ACTION_CODE_OVERSEAS,
        "ws": ws_dt,
        "we": we_dt,
    }
    projection_params = _daily.daily_projection_params(
        selected_pks=selected_pks,
        reporting_tz=reporting_tz,
        ws_dt=ws_dt,
        we_dt=we_dt,
        body_ws_dt=None,
        body_we_dt=None,
        calculated_at=_CALCULATED_AT,
    )
    return {
        "orders": session.execute(
            _sql._SQL_ROI_ORDER_SCOPE, scope_params
        )
        .mappings()
        .one(),
        "refunds": session.execute(
            _sql._SQL_ROI_REFUND_SCOPE, scope_params
        )
        .mappings()
        .one(),
        "projection": session.execute(
            _SQL_ROI_PROJECTION_SCOPE_COUNTS, projection_params
        )
        .mappings()
        .one(),
    }


def _sum_daily(facts) -> dict[int, dict[str, Any]]:
    """Sum the daily facts of every SPU, field by field."""

    sums: dict[int, dict[str, Any]] = defaultdict(dict)
    for fact in facts:
        bucket = sums[fact.spu_pk]
        for name in _DAILY_ADDITIVE_FIELDS:
            bucket[name] = bucket.get(name, 0) + getattr(fact, name)
    return dict(sums)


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
