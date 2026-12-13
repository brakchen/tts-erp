"""Revenue and inventory must use the same orders and prices as profit."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from tts_erp_v2.analytics.forecast_audit.operating import _model_cost, _value
from tts_erp_v2.analytics.forecast_audit.quality import (
    CurrentProfit,
    ForecastTotal,
    Valuation,
)
from tts_erp_v2.analytics.forecast_audit.settlement import Bill, _Facts


@pytest.mark.parametrize(
    ("selected", "recovery", "expected"),
    [
        ("v14", "0.125", Decimal(35)),
        ("v14", "1", Decimal(0)),
        ("v14", None, None),
        ("v14", "NaN", None),
        ("v14", "1.1", None),
        ("cat", "0.125", Decimal(40)),
        ("status_mid", "1", Decimal(40)),
        ("processing", None, Decimal(40)),
    ],
)
def test_only_selected_v14_uses_recovery_probability(selected, recovery, expected):
    row = SimpleNamespace(
        model_cost=Decimal(40),
        selected_model=selected,
        recovery_probability=recovery,
        model_cancelled=False,
    )
    assert _model_cost(row) == expected


@pytest.mark.parametrize(
    ("age", "statement", "expected"),
    [("-1", "0.0000", 0), ("0", "0", 40), ("-1", "-5000", 40), ("-1", None, None)],
)
def test_processing_uses_original_statement_and_frozen_location(
    age, statement, expected
):
    row = SimpleNamespace(
        model_cost=Decimal(40),
        selected_model="processing",
        model_cancelled=True,
        model_overseas_age=age,
        statement_net_vnd=statement,
    )
    assert _model_cost(row) == expected


def test_confirmed_and_provisional_costs_follow_the_selected_valuation():
    row = SimpleNamespace(
        expected_cny=Decimal(50),
        model_cost=Decimal(40),
        selected_model="status",
        open_case=False,
        outcome="sale",
        cost_cny=Decimal(10),
        net_vnd=Decimal(160000),
        fx_vnd_per_cny=Decimal(4000),
        status="confirmed",
    )
    kwargs = {
        "cancelled": False,
        "package_lost": False,
        "return_loss": False,
        "cost": Decimal(30),
        "default_cost": False,
        "sales": None,
        "fx": Decimal(5000),
    }
    assert _value(row, _Facts(), None, confirmed=True, **kwargs) == Valuation(
        Decimal(30), cost=Decimal(10), current=CurrentProfit(Decimal(30), Decimal(10))
    )
    row.outcome = "recovered"
    row.net_vnd = Decimal(0)
    assert _value(row, _Facts(), None, confirmed=True, **kwargs) == Valuation(
        Decimal(0), cost=Decimal(0), current=CurrentProfit(Decimal(0), Decimal(0))
    )
    row.model_cost = row.expected_cny = None
    bill = Bill(False, Decimal(100000), (), reason_codes=("payment_processing",))
    assert _value(row, _Facts(), bill, confirmed=False, **kwargs) == Valuation(
        Decimal(-10),
        estimated=True,
        cost=Decimal(30),
        current=CurrentProfit(Decimal(-10), Decimal(30)),
    )
    row.expected_cny = Decimal(14)
    row.model_cost = Decimal(24)
    assert _value(row, _Facts(), bill, confirmed=False, **kwargs) == Valuation(
        Decimal(14), cost=Decimal(24), current=CurrentProfit(Decimal(-10), Decimal(30))
    )


def test_partial_totals_omit_unvalued_orders_but_retain_all_ads():
    total = ForecastTotal()
    assert total.profit(Decimal(7)) == -7
    assert total.projected_net_revenue == total.projected_cogs_total == 0
    missing = ForecastTotal()
    missing.record(Valuation(None, cost=Decimal(90)))
    assert missing.projected_cogs_total is missing.projected_net_revenue is None
    total.record(Valuation(Decimal(6), cost=Decimal(25)))
    total.record(Valuation(Decimal(-10), estimated=True, cost=Decimal(10)))
    total.add(missing)
    assert total.projected_cogs_total == 35
    assert total.projected_net_revenue == 31
    assert total.profit(Decimal(7)) == -11
    assert (total.covered, total.estimated, total.missing) == (1, 1, 1)
    unsplit = ForecastTotal()
    unsplit.record(Valuation(Decimal(8)))
    total.add(unsplit)
    assert total.profit(Decimal(7)) == -3
    assert total.projected_cogs_total is total.projected_net_revenue is None
