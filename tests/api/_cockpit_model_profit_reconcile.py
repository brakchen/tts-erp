"""驾驶舱模型利润测试：订单实收对账、迟到的日任务与历史区间 — 由 test_cockpit_model_profit.py 无损拆分而来。"""


from __future__ import annotations


from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal

import pytest

from tests.analytics.test_forecast_settlement import _tx
from tests.api.test_outstanding_profit import CUT, HOUR, NOW, _observe, _run
from tts_erp_v2.analytics import cockpit, spu_profitability
from tts_erp_v2.analytics.forecast_audit import settlement
from tts_erp_v2.analytics.forecast_audit.pricing import Prices
from tts_erp_v2.db.models.procurement import ManualProductCost


from tests.api._cockpit_model_profit_shared import (
    BEFORE,
    DAY,
    MIDNIGHT,
    _ad,
    _check_both,
    _order,
    _predict,
    _quality,
    _store,
)


def test_latest_official_orders_and_actuals_reconcile_across_shops_and_days(
    db_session, read
):
    a, b, outside = (_store(db_session, n) for n in (3, 4, 9))
    shops = [a[0], b[0], outside[0]]
    sold = _order(db_session, a, BEFORE, lines=2)
    open_order = _order(db_session, a, BEFORE, lines=2)
    booked = _order(db_session, a, MIDNIGHT)
    reopened = _order(db_session, b, MIDNIGHT)
    other = _order(db_session, outside, MIDNIGHT)
    # The same order appears in two official snapshots and several excluded runs.
    _predict(db_session, _run(db_session, shops, count=1, hour=0), open_order, 200)
    latest = _run(db_session, shops, count=5, hour=1)
    _predict(db_session, latest, sold, 77)
    _predict(db_session, latest, open_order, 22)
    _predict(db_session, latest, booked, -3, processing=True)
    _predict(db_session, latest, reopened, 31)
    _predict(db_session, latest, other, 500)
    for hour, opts in [
        (2, {"official": False}),
        (3, {"strategy": "other"}),
        (4, {"basis": "restated"}),
        (6, {}),
    ]:
        _predict(
            db_session,
            _run(db_session, shops, count=1, hour=hour, **opts),
            open_order,
            300 + hour,
        )
    _observe(db_session, sold, 2)  # 40000 / locked 4000 - 2 = 8, replacing 77
    _observe(db_session, sold, 6, "pending")  # not yet visible
    _observe(db_session, reopened, 2)
    _observe(db_session, reopened, 3, "provisional")
    _ad(db_session, a, 9, 2)  # advertising alone is a negative day
    _ad(db_session, a, 10, 1)
    _ad(db_session, a, 11, 2)
    _ad(db_session, b, 11, 1)
    # A: 8 + 22 - 7 on the 10th. On the 11th: -3 - 14 and B: 31 - 7.
    # The all-shop prediction only covers comparison stores (3 through 8).
    rows = _check_both(
        read, {a[0]: [0, -14, 23, -17], b[0]: [0, 0, 0, 24], None: [0, -14, 23, 7]}
    )
    _quality(rows[None], covered=4)
    _quality(rows[None]["days"][1])  # ad-only day
    _quality(rows[None]["days"][2], covered=2)
    # Only the unbilled order uses the baseline fee on the ordinary side.
    # Locked sale 8 + (200 * 0.692 - 80) - 7 ads, versus 8 + 22 - 7.
    mixed = rows[a[0]]["days"][2]["values"]
    assert Decimal(mixed["profit"]) == Decimal("59.4")
    assert Decimal(mixed["forecast"]) == 23


def test_missing_order_preserves_other_shops_days_and_ad_spend(db_session, read):
    a, b = (_store(db_session, n) for n in (3, 4))
    shops = [a[0], b[0]]
    removed = _order(db_session, a, BEFORE)
    _predict(db_session, _run(db_session, shops, count=1, hour=1), removed, 99)
    latest = _run(db_session, shops, count=2, hour=2)
    _predict(db_session, latest, _order(db_session, a, MIDNIGHT), 16)
    _predict(db_session, latest, _order(db_session, b, BEFORE), 32)
    _ad(db_session, a, 10, 1)
    # The tenth is unavailable at A alone. A's ad spend is still a real cost
    # in the A period (16 - 7) and the combined day (32 - 7). Never use 99.
    rows = _check_both(
        read,
        {a[0]: [0, 0, None, 16], b[0]: [0, 0, 32, 0], None: [0, 0, 25, 16]},
        partial_totals={a[0]: 9},
    )
    _quality(rows[a[0]]["days"][2], missing=1)
    _quality(rows[a[0]], covered=1, missing=1)
    _quality(rows[None]["days"][2], covered=1, missing=1)


def test_orders_before_the_audit_only_paid_bills_are_actual(db_session, read):
    store = _store(db_session, 3)
    db_session.add(ManualProductCost(spu_pk=store[1], unit_cost=40, currency="CNY"))
    settled = _order(db_session, store, BEFORE)
    pending = _order(db_session, store, MIDNIGHT)
    _tx(db_session, settled, CUT, 500000, refund=-10000)
    _tx(db_session, pending, CUT, 500000, status="PROCESSING")
    _ad(db_session, store, 10, 1)
    # 500000 / current 5000 - 40 purchase cost - 7 ad spend.
    # The refund is already included in the settlement net.
    rows = _check_both(
        read, {store[0]: [0, 0, 53, 60], None: [0, 0, 53, 60]}, reconciled=True
    )
    _quality(rows[None]["days"][2], covered=1)
    _quality(rows[None]["days"][3], estimated=1)
    _quality(rows[store[0]], covered=1, estimated=1)


@pytest.mark.parametrize(
    "fee, expected", [(-10000, "5.5"), (-40000, "-2"), (-50000, "-4.5")]
)
def test_new_paid_fee_after_confirmation_keeps_original_fx_and_cost(
    db_session, read, monkeypatch, fee, expected
):
    store = _store(db_session, 3)
    sold = _order(db_session, store, BEFORE)
    _predict(db_session, _run(db_session, [store[0]], count=1), sold, 77)
    prices = Prices(
        Decimal(4000),
        "TEST_FX",
        CUT,
        "TEST_COSTS",
        {},
        {store: (Decimal(2), "manual", "TEST_MANUAL")},
        {},
    )
    monkeypatch.setattr(settlement, "load_prices", lambda *_: prices)
    _tx(db_session, sold, CUT, 40000)
    settlement.sync_outcomes(db_session, observed_at=CUT + HOUR)
    _check_both(read, {store[0]: [0, 0, 8, 0]}, reconciled=True)
    # A negative transaction arrives without any refund case or tracking event.
    _tx(db_session, sold, CUT + 2 * HOUR, fee, component=False)
    amounts = {store[0]: [0, 0, Decimal(expected), 0]}
    _check_both(read, amounts, reconciled=True)
    settlement.sync_outcomes(db_session, observed_at=CUT + 3 * HOUR)
    _check_both(read, amounts, reconciled=True)
    # The payout label can remain provisional while the corrected price
    # is verified. The original FX and the latest verified cost both apply.
    prices.quotes[store] = (Decimal(5), "manual", "TEST_CORRECTION")
    settlement.sync_outcomes(db_session, observed_at=CUT + 4 * HOUR)
    _check_both(read, {store[0]: [0, 0, Decimal(expected) - 3, 0]}, reconciled=True)


def test_payment_since_close_and_reopening_supersede_previous_values(db_session, read):
    store = _store(db_session, 3)
    paid = _order(db_session, store, BEFORE)
    reopened = _order(db_session, store, MIDNIGHT)
    _predict(db_session, _run(db_session, [store[0]], count=1), paid, 99)
    _observe(db_session, paid, 1, "pending")
    _tx(db_session, paid, CUT + 3 * HOUR, 350000)
    _tx(db_session, reopened, CUT, 500000)
    _observe(db_session, reopened, 1)
    _observe(db_session, reopened, 3, "provisional")
    # The earlier bill is no longer sufficient to value the reopened order.
    _check_both(read, {store[0]: [0, 0, 30, None]}, partial_totals={store[0]: 30})


def test_delayed_daily_run_does_not_silently_use_stale_forecasts(
    db_session, read, monkeypatch
):
    store = _store(db_session, 3)
    old = _run(db_session, [store[0]], count=1)
    _predict(db_session, old, _order(db_session, store, BEFORE), 88)
    for module in (cockpit, spu_profitability):
        monkeypatch.setattr(
            module, "consistent_read_snapshot", lambda _: nullcontext(NOW + DAY)
        )
    _check_both(read, {store[0]: [0, 0, None, 0]})


def test_all_history_can_end_at_vietnam_yesterday_without_clipping_custom_ranges(
    db_session, read
):
    store = _store(db_session, 3)
    yesterday = _order(db_session, store, CUT - timedelta(seconds=1))
    _predict(db_session, _run(db_session, [store[0]], count=1), yesterday, 27)
    _order(db_session, store, CUT)
    _ad(db_session, store, 12, 2)
    # NOW is still Dec 11 UTC. In Vietnam CUT is already Dec 12 at midnight.
    history = {"start_date": None, "end_date": None, "through_yesterday": True}
    row = read("shop-comparison", period="all", **history)["rows"][0]
    body = read("cockpit", profit_basis="shop_comparison", **history)
    assert [day["date"] for day in row["days"]] == ["2026-12-11"]
    assert [point["date"] for point in body["series"]] == ["2026-12-11"]
    assert row["current"]["orders"] == "1"
    assert body["totals"]["order_count"] == 1
    assert Decimal(row["current"]["forecast"]) == 27
    assert Decimal(body["series"][0]["forecast_profit"]) == 27
    _quality(row, covered=1)
    # The original API and explicitly selected dates can still include today.
    for params in (
        {"start_date": None, "end_date": None},
        {"start_date": "2026-12-11", "end_date": "2026-12-12"},
    ):
        row = read("shop-comparison", period="all", **params)["rows"][0]
        body = read("cockpit", profit_basis="shop_comparison", **params)
        assert row["days"][-1]["date"] == body["series"][-1]["date"] == "2026-12-12"
        assert Decimal(row["current"]["forecast"]) == 13
        assert body["series"][-1]["forecast_profit"] is None
        _quality(row, covered=1, missing=1)
