"""日事实口径常量、隔离夹具与窗口/日事实投影 helpers（由 tests/analytics/test_spu_profitability_daily_facts.py 无损拆分）。"""


from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api import test_spu_roi_api as seeds
from tests.support.spu_projection_scope_counts import _SQL_ROI_PROJECTION_SCOPE_COUNTS
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    _context,
    _daily,
    _sql,
)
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
