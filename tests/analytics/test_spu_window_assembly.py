"""Unit tests for the window formula/projection assembly seam.

The assembly module is the single owner of "fact rows + costs/fee/FX ->
FormulaInput / ProjectionInput" for the window engine, the listing reader and
the cockpit shop-daily forecasts; these tests pin the mapping itself.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from tts_erp_v2.analytics.spu_profitability._assembly import (
    assemble_projection,
    row_int,
    shop_daily_formula_input,
    spu_window_facts_from_rows,
)
from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    FormulaInput,
    FormulaOutput,
    ProjectionInput,
    calculate,
)

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]

VND_PER_CNY = Decimal(3800)


def test_row_int_coercion() -> None:
    assert row_int(None) == 0
    assert row_int(7) == 7
    assert row_int(Decimal(3)) == 3
    assert row_int("not-a-number") == 0


def test_window_facts_missing_rows_are_zero() -> None:
    facts = spu_window_facts_from_rows()
    assert facts.order_count == 0
    assert facts.spend_usd == Decimal(0)
    assert facts.strict_full_loss_qty == 0
    assert facts.ad_first_day is None


def test_window_facts_from_rows_maps_each_source() -> None:
    facts = spu_window_facts_from_rows(
        ad={
            "spend": "12.5",
            "gmv_ad": Decimal("99.5"),
            "ad_orders": 4,
            "ad_count": 2,
            "ad_first_day": date(2026, 1, 1),
            "ad_last_day": date(2026, 1, 2),
        },
        sales={
            "order_count": 11,
            "settled_order_count": 6,
            "units_sold": 13,
            "sales_vnd": 1000,
            "settled_net_vnd": 900,
            "settled_sales_vnd": 800,
            "unsettled_sales_vnd": 200,
            "confirmed_unsettled_refund_vnd": 20,
        },
        row_status={
            "cancelled_order_count": 3,
            "domestic_cancelled_order_count": 1,
            "overseas_cancelled_order_count": 2,
            "refund_order_count": 5,
            "cancelled_sales": Decimal(77),
        },
        refunds={
            "refund_only_qty": 2,
            "refund_return_qty": 1,
            "refund_cancelled_qty": 4,
            "refund_cancelled_missing_lines": 1,
            "refund_only_amount": 10,
            "refund_return_amount": 30,
            "refund_cancelled_amount": 40,
        },
        full_loss={
            "current_strict_full_loss_cancelled_qty": 2,
            "current_strict_full_loss_qty": 3,
            "current_strict_full_loss_order_count": 1,
        },
    )
    assert facts.spend_usd == Decimal("12.5")
    assert facts.ad_gmv_usd == Decimal("99.5")
    assert facts.ad_orders == 4
    assert facts.ad_count == 2
    assert facts.ad_first_day == date(2026, 1, 1)
    assert facts.order_count == 11
    assert facts.settled_order_count == 6
    assert facts.cancelled_orders == 3
    assert facts.domestic_cancelled_orders == 1
    assert facts.overseas_cancelled_orders == 2
    assert facts.refund_order_count == 5
    assert facts.cancelled_sales_vnd == Decimal(77)
    assert facts.refund_cancelled_qty == 4
    assert facts.refund_cancelled_missing_lines == 1
    assert facts.refund_only_vnd == Decimal(10)
    assert facts.strict_full_loss_cancelled_qty == 2
    assert facts.strict_full_loss_qty == 3
    assert facts.strict_full_loss_order_count == 1


def test_window_facts_formula_input_uses_given_cost_fx_fee() -> None:
    facts = spu_window_facts_from_rows(sales={"order_count": 9})
    formula_input = facts.formula_input(
        unit_cost_cny=Decimal("8.5"),
        usd_cny=Decimal("7.1"),
        usd_vnd=Decimal(25000),
        fee_rate=Decimal("0.05"),
    )
    assert isinstance(formula_input, FormulaInput)
    assert formula_input.order_count == 9
    assert formula_input.unit_cost_cny == Decimal("8.5")
    assert formula_input.usd_cny == Decimal("7.1")
    assert formula_input.usd_vnd == Decimal(25000)
    assert formula_input.unsettled_fee_rate == Decimal("0.05")


def test_shop_daily_formula_input_maps_loss_keys_and_zeroes_rest() -> None:
    formula_input = shop_daily_formula_input(
        sales={
            "order_count": 7,
            "units_sold": 8,
            "sales_vnd": 500,
            "settled_net_vnd": 450,
            "settled_sales_vnd": 400,
            "unsettled_sales_vnd": 100,
            "confirmed_unsettled_refund_vnd": 5,
        },
        full_loss={
            "full_loss_cancelled_qty": 3,
            "current_strict_full_loss_qty": 4,
        },
        unit_cost_cny=Decimal(6),
        vnd_per_cny=VND_PER_CNY,
        fee_rate=Decimal("0.04"),
    )
    assert formula_input.order_count == 7
    assert formula_input.units_sold == 8
    assert formula_input.sales_vnd == Decimal(500)
    assert formula_input.strict_full_loss_cancelled_qty == 3
    assert formula_input.strict_full_loss_qty == 4
    # Shop-daily reads no ads/refunds/row-status facts: they stay zero.
    assert formula_input.spend_usd == Decimal(0)
    assert formula_input.ad_gmv_usd == Decimal(0)
    assert formula_input.cancelled_orders == 0
    assert formula_input.refund_only_vnd == Decimal(0)
    assert formula_input.strict_full_loss_order_count == 0
    # No FX snapshot: usd_cny is 1 and usd_vnd is the VND-per-CNY rate.
    assert formula_input.usd_cny == Decimal(1)
    assert formula_input.usd_vnd == VND_PER_CNY


def _formula_output() -> FormulaOutput:
    return calculate(
        FormulaInput(
            spend_usd=Decimal(0),
            ad_gmv_usd=Decimal(0),
            ad_orders=0,
            order_count=1,
            cancelled_orders=0,
            domestic_cancelled_orders=0,
            overseas_cancelled_orders=0,
            units_sold=2,
            strict_full_loss_cancelled_qty=0,
            strict_full_loss_qty=1,
            strict_full_loss_order_count=0,
            refund_order_count=0,
            refund_only_qty=0,
            refund_return_qty=0,
            sales_vnd=Decimal(7600),
            settled_net_vnd=Decimal(3800),
            settled_sales_vnd=Decimal(3800),
            unsettled_sales_vnd=Decimal(3800),
            confirmed_unsettled_refund_vnd=Decimal(0),
            refund_only_vnd=Decimal(0),
            refund_return_vnd=Decimal(0),
            refund_cancelled_vnd=Decimal(0),
            cancelled_sales_vnd=Decimal(0),
            unit_cost_cny=Decimal(10),
            usd_cny=Decimal(1),
            usd_vnd=VND_PER_CNY,
            unsettled_fee_rate=Decimal("0.05"),
        )
    )


def test_assemble_projection_missing_row_keeps_formula_fields() -> None:
    formula = _formula_output()
    assembled = assemble_projection(
        None, formula=formula, fee_rate=Decimal("0.05"), vnd_per_cny=VND_PER_CNY
    )
    proj_in = assembled.input
    assert isinstance(proj_in, ProjectionInput)
    assert proj_in.projection_basis_order_count == 0
    assert proj_in.unsettled_order_count == 0
    assert proj_in.settled_net_cny == formula.settled_net_cny
    assert proj_in.current_net_profit_cny == formula.net_profit_cny
    assert proj_in.unsettled_sales_after_fee_cny == (
        formula.unsettled_sales_cny * Decimal("0.95")
    )
    assert assembled.unresolved_unsettled_sales_cny == Decimal(0)


def test_assemble_projection_converts_vnd_and_applies_fee() -> None:
    formula = _formula_output()
    assembled = assemble_projection(
        {
            "projection_basis_order_count": 12,
            "projection_basis_qty": 15,
            "projection_basis_sales_vnd": 38000,
            "unresolved_unsettled_qty": 2,
            "unresolved_unsettled_sales_vnd": 7600,
            "unresolved_full_loss_exposure_qty": 1,
            "current_strict_full_loss_qty": 4,
        },
        formula=formula,
        fee_rate=Decimal("0.10"),
        vnd_per_cny=VND_PER_CNY,
    )
    proj_in = assembled.input
    assert proj_in.projection_basis_order_count == 12
    assert proj_in.projection_basis_qty == Decimal(15)
    assert proj_in.projection_basis_sales_cny == Decimal(10)
    # COGS derives from the formula's unit cost.
    assert proj_in.unresolved_unsettled_cogs_cny == Decimal(20)
    assert proj_in.unresolved_full_loss_exposure_cogs_cny == Decimal(10)
    # After-fee amounts apply (1 - fee); the exposed extras stay pre-fee.
    assert proj_in.unresolved_unsettled_sales_after_fee_cny == Decimal("1.8")
    assert assembled.unresolved_unsettled_sales_cny == Decimal(2)
    assert proj_in.observed_full_loss_qty == Decimal(4)
