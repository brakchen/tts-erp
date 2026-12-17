"""驾驶舱模型利润测试：售后、退货、丢件与取消的生命周期估值 — 由 test_cockpit_model_profit.py 无损拆分而来。"""


from __future__ import annotations


from contextlib import nullcontext
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from tests.analytics.test_forecast_settlement import _tx
from tests.api.test_bi_cockpit import _seed_cancelled_full_loss
from tests.api.test_outstanding_profit import CUT, HOUR, NOW, _observe, _run
from tts_erp_v2.analytics import cockpit, shop_comparison, spu_profitability
from tts_erp_v2.db.models import (
    ChannelAccount,
    SalesOrderLine,
)
from tts_erp_v2.db.models.after_sales import Case
from tts_erp_v2.db.models.fulfillment import Shipment, TrackingEvent
from tts_erp_v2.db.models.procurement import ManualProductCost
from tts_erp_v2.db.models.profit_forecast import (
    ProfitForecastOutcome,
)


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


def _event(session, order, *codes):
    shipment = Shipment(
        order_pk=order.id, external_package_id=f"TEST_{uuid4()}", synced_at=CUT
    )
    session.add(shipment)
    session.flush()
    for index, code in enumerate(codes):
        session.add(
            TrackingEvent(
                shipment_id=shipment.id,
                external_event_key=f"TEST_{uuid4()}",
                action_code=code,
                event_at=CUT - (len(codes) - index) * HOUR,
                synced_at=CUT,
            )
        )


def _case(session, order, *, cancelled=False):
    session.add(
        Case(
            order_pk=order.id,
            shop_pk=order.shop_pk,
            external_case_id=f"TEST_{uuid4()}",
            case_type="CANCELLATION" if cancelled else "REFUND_ONLY",
            status="CANCELLATION_REQUEST_COMPLETE"
            if cancelled
            else "RETURN_OR_REFUND_REQUEST_PENDING",
            synced_at=CUT + 2 * HOUR,
            updated_at_source=CUT + HOUR,
        )
    )


def test_paid_cancelled_return_and_locked_sale_share_one_ad_charge(db_session, read):
    store = _store(db_session, 3)
    db_session.add(ManualProductCost(spu_pk=store[1], unit_cost=30, currency="CNY"))
    _observe(db_session, _order(db_session, store, BEFORE), 2)
    returned = _order(db_session, store, BEFORE)
    returned.status = "CANCELLED"
    returned.cancelled_at = CUT
    _event(db_session, returned, 38301, 80101)
    _tx(db_session, returned, CUT, 500000)
    _tx(db_session, returned, CUT + HOUR, -522500, refund=-500000, component=False)
    _ad(db_session, store, 10, 1)

    # Locked sale 40000/4000 - 2, raw adjustment leaves -22500/5000,
    # lost inventory costs 30 and the shop pays 7 in ads once.
    expected = [0, 0, Decimal("-33.5"), 0]
    rows = _check_both(read, {store[0]: expected, None: expected}, reconciled=True)
    _quality(rows[store[0]], covered=2)
    assert rows[store[0]]["current"]["orders"] == "1"
    assert Decimal(rows[store[0]]["current"]["cost"]) == 39

    # Restricting forecast coverage must not undo the accounting correction.
    day = date(2026, 12, 10)
    shop = {
        "shop_pk": store[0],
        "shop_id": db_session.get(ChannelAccount, store[0]).shop_id,
    }
    for include, start in ((False, None), (True, day + DAY)):
        days = shop_comparison.read_shop_days(
            db_session,
            shop,
            start=day,
            end=day + DAY,
            now=NOW,
            zone=spu_profitability.REPORTING_TIMEZONE,
            rates=(Decimal(7), Decimal(5000)),
            include_forecast=include,
            forecast_start=start,
        )
        assert days[day].net_profit == Decimal("-33.5")
        assert days[day].forecast.quality()["total_count"] == 0


def test_lost_parcel_cost_and_later_compensation_on_creation_day(db_session, read):
    store = _store(db_session, 3)
    db_session.add(ManualProductCost(spu_pk=store[1], unit_cost=68, currency="CNY"))
    lost = _order(db_session, store, BEFORE)
    lost.status = "CANCELLED"
    lost.cancelled_at = CUT
    lost.shipped_at = CUT - 3 * HOUR
    _event(db_session, lost, 38301, 100101)
    _case(db_session, lost, cancelled=True)
    _tx(db_session, lost, CUT, 0, refund=-500000)
    _ad(db_session, store, 10, 1)
    rows = _check_both(read, {store[0]: [0, 0, -75, 0]}, reconciled=True)
    assert rows[store[0]]["current"]["orders"] == "0"
    _quality(rows[store[0]], covered=1)

    # Later compensation must supersede the confirmed zero receipt, still
    # using locked FX (120000 / 4000) and deducting inventory only once.
    db_session.add(
        ProfitForecastOutcome(
            order_pk=lost.id,
            shop_pk=lost.shop_pk,
            observed_at=CUT + 2 * HOUR,
            status="confirmed",
            outcome="full_loss",
            net_vnd=0,
            cost_cny=68,
            fx_vnd_per_cny=4000,
            evidence={"reason_codes": ["package_lost", "payment_paid"]},
        )
    )
    _tx(db_session, lost, CUT + 3 * HOUR, 120000)
    rows = _check_both(read, {store[0]: [0, 0, -45, 0]}, reconciled=True)
    _quality(rows[store[0]], covered=1)

    # Even when the order feed corrects the loss to a delivery before the
    # tracking feed catches up, a fresh payout must still be visible.
    lost.status = "COMPLETED"
    lost.cancelled_at = None
    lost.delivered_at = CUT + 3 * HOUR
    _tx(db_session, lost, CUT + 4 * HOUR, 240000)
    rows = _check_both(read, {store[0]: [0, 0, 15, 0]}, reconciled=True)
    _quality(rows[store[0]], covered=1)


def test_verified_loss_overrides_pre_loss_forecast_before_payment(db_session, read):
    store = _store(db_session, 3)
    db_session.add(ManualProductCost(spu_pk=store[1], unit_cost=68, currency="CNY"))
    run = _run(db_session, [store[0]], count=2)
    for created, amount in [(BEFORE, 27), (MIDNIGHT, 0)]:
        order = _order(db_session, store, created)
        _predict(db_session, run, order, amount, processing=amount == 0)
        order.status = "CANCELLED"
        order.cancelled_at = CUT
        _event(db_session, order, 100101)
        if amount == 0:
            _tx(db_session, order, CUT, 10000, status="PROCESSING")
    rows = _check_both(read, {store[0]: [0, 0, -68, -66]})
    _quality(rows[store[0]], estimated=2)


def test_loss_keeps_manual_price_over_default(db_session, read):
    store = _store(db_session, 3)
    run = _run(db_session, [store[0]], count=2)
    for day, source in [(BEFORE, "manual"), (MIDNIGHT, "shop_median")]:
        order = _order(db_session, store, day)
        line_pk = db_session.scalar(
            select(SalesOrderLine.id).where(SalesOrderLine.order_pk == order.id)
        )
        _predict(
            db_session,
            run,
            order,
            0,
            processing=True,
            cost=68,
            features={
                "lines": [
                    {"line_pk": line_pk, "spu_pk": store[1], "qty": 1, "source": source}
                ]
            },
        )
        order.status = "CANCELLED"
        order.cancelled_at = CUT
        _event(db_session, order, 100101)
        _tx(db_session, order, CUT, 0, status="PROCESSING")
    rows = _check_both(read, {store[0]: [0, 0, -68, -40]})
    _quality(rows[store[0]], estimated=2)


def test_unbilled_return_keeps_verified_cost_and_independent_forecast(db_session, read):
    store = _store(db_session, 3)
    order = _order(db_session, store, BEFORE)
    line_pk = db_session.scalar(
        select(SalesOrderLine.id).where(SalesOrderLine.order_pk == order.id)
    )
    _predict(
        db_session,
        _run(db_session, [store[0]], count=1),
        order,
        -71,
        cost=68,
        features={
            "lines": [
                {"line_pk": line_pk, "spu_pk": store[1], "qty": 1, "source": "manual"}
            ]
        },
    )
    order.status = "CANCELLED"
    order.cancelled_at = CUT
    _event(db_session, order, 38301, 80101)
    rows = _check_both(read, {store[0]: [0, 0, -71, 0]})
    assert Decimal(rows[store[0]]["current"]["profit"]) == -68
    assert Decimal(rows[store[0]]["current"]["cost"]) == 68
    _quality(rows[store[0]], covered=1)


def test_paid_order_without_product_link_keeps_its_known_cash(db_session, read):
    store = _store(db_session, 3)
    order = _order(db_session, store, BEFORE)
    line = db_session.scalar(
        select(SalesOrderLine).where(SalesOrderLine.order_pk == order.id)
    )
    line.spu_pk = None
    _tx(db_session, order, CUT, 450000, component=False)
    # A raw-only paid sale still uses the default cost (90 - 40).
    rows = _check_both(read, {store[0]: [0, 0, 50, 0]}, reconciled=True)
    assert rows[store[0]]["unlinkedLines"] == rows[store[0]]["defaultPriceLines"] == 1
    _quality(rows[store[0]], estimated=1)


def test_stale_parcel_scan_cannot_reprice_completed_sale(db_session, read):
    store = _store(db_session, 3)
    order = _order(db_session, store, BEFORE)
    order.status = "COMPLETED"
    line_pk = db_session.scalar(
        select(SalesOrderLine.id).where(SalesOrderLine.order_pk == order.id)
    )
    _predict(
        db_session,
        _run(db_session, [store[0]], count=1),
        order,
        5,
        cost=68,
        features={
            "lines": [
                {"line_pk": line_pk, "spu_pk": store[1], "qty": 1, "source": "manual"}
            ]
        },
    )
    _event(db_session, order, 100101)
    _tx(db_session, order, CUT, 450000)
    # Ordinary sales keep current cockpit pricing (90 - 40).
    rows = _check_both(read, {store[0]: [0, 0, 50, 0]}, reconciled=True)
    _quality(rows[store[0]], estimated=1)


def test_refund_keeps_cost_after_paid_order_leaves_latest_pool(
    db_session, read, monkeypatch
):
    store = _store(db_session, 3)
    order = _order(db_session, store, BEFORE)
    line_pk = db_session.scalar(
        select(SalesOrderLine.id).where(SalesOrderLine.order_pk == order.id)
    )
    for hour, cost, official in [(1, 68, True), (2, 90, False)]:
        _predict(
            db_session,
            _run(db_session, [store[0]], count=1, hour=hour, official=official),
            order,
            70,
            cost=cost,
            features={
                "lines": [
                    {
                        "line_pk": line_pk,
                        "spu_pk": store[1],
                        "qty": 1,
                        "source": "manual",
                    }
                ]
            },
        )
    _tx(db_session, order, CUT + HOUR, 450000)
    db_session.add(
        Case(
            order_pk=order.id,
            shop_pk=order.shop_pk,
            external_case_id=f"TEST_{uuid4()}",
            case_type="REFUND_ONLY",
            status="RETURN_OR_REFUND_REQUEST_SUCCESS",
            refund_amount=500000,
            currency="VND",
            updated_at_source=CUT + HOUR,
            synced_at=CUT + 2 * HOUR,
        )
    )
    # The next official batch contains no prediction for this paid order.
    monkeypatch.setattr("tests.api.test_outstanding_profit.CUT", CUT + DAY)
    _run(db_session, [store[0]], count=0)
    for instant in (NOW, NOW + DAY):
        for module in (cockpit, spu_profitability):
            monkeypatch.setattr(
                module, "consistent_read_snapshot", lambda _, t=instant: nullcontext(t)
            )
        rows = _check_both(read, {store[0]: [0, 0, -68, 0]})
        _quality(rows[store[0]], estimated=1)


def test_processing_cancellations_are_estimates_and_recovery_can_be_zero(
    db_session, read
):
    store = _store(db_session, 3)
    db_session.add(ManualProductCost(spu_pk=store[1], unit_cost=30, currency="CNY"))
    returned = _order(db_session, store, BEFORE)
    returned.status = "CANCELLED"
    returned.cancelled_at = CUT
    _event(db_session, returned, 38301, 80101)
    _tx(db_session, returned, CUT, 500000)
    _tx(
        db_session,
        returned,
        CUT + HOUR,
        -522500,
        refund=-500000,
        status="PROCESSING",
    )
    early = _order(db_session, store, MIDNIGHT)
    early.status = "CANCELLED"
    early.cancelled_at = CUT
    _case(db_session, early, cancelled=True)
    _tx(db_session, early, CUT + HOUR, 0, refund=-500000, status="PROCESSING")
    # Combined net -22500 / 5000 and cost 30. The other day has just the
    # pre-dispatch cancellation, which must count even with no paid orders.
    rows = _check_both(read, {store[0]: [0, 0, Decimal("-34.5"), 0]})
    _quality(rows[store[0]], estimated=2)
    for entry in rows[store[0]]["days"][2:]:
        _quality(entry, estimated=1)


def test_processing_zero_survives_an_inconclusive_audit(db_session, read):
    store = _store(db_session, 3)
    db_session.add(ManualProductCost(spu_pk=store[1], unit_cost=30, currency="CNY"))
    order = _order(db_session, store, BEFORE)
    _tx(db_session, order, CUT, 0, status="PROCESSING")
    db_session.add(
        ProfitForecastOutcome(
            order_pk=order.id,
            shop_pk=order.shop_pk,
            observed_at=CUT + HOUR,
            status="provisional",
            net_vnd=0,
            cost_cny=30,
            evidence={"reason_codes": ["payment_processing", "unresolved_outcome"]},
        )
    )
    rows = _check_both(read, {store[0]: [0, 0, -30, 0]})
    _quality(rows[store[0]], estimated=1)


def test_cancelled_success_pending_needs_loss_evidence(db_session, read):
    store = _store(db_session, 3)
    db_session.add(ManualProductCost(spu_pk=store[1], unit_cost=30, currency="CNY"))
    for day in (BEFORE, MIDNIGHT):
        order = _order(db_session, store, day)
        order.status = "CANCELLED"
        order.cancelled_at = CUT
        order.shipped_at = CUT - 2 * HOUR
        if day == BEFORE:
            _event(db_session, order, 100101)
        _tx(db_session, order, CUT, 450000)
        db_session.add(
            Case(
                order_pk=order.id,
                shop_pk=order.shop_pk,
                external_case_id=f"TEST_{uuid4()}",
                case_type="REFUND_ONLY",
                status="RETURN_OR_REFUND_REQUEST_SUCCESS",
                refund_amount=500000,
                currency="VND",
                updated_at_source=CUT + HOUR,
                synced_at=CUT + 2 * HOUR,
            )
        )
    rows = _check_both(
        read, {store[0]: [0, 0, -30, None]}, partial_totals={store[0]: -30}
    )
    _quality(rows[store[0]], estimated=1, missing=1)


def test_processing_requires_a_usable_amount_currency_and_quantity(db_session, read):
    store = _store(db_session, 3)
    wrong_currency = _order(db_session, store, BEFORE)
    _tx(db_session, wrong_currency, CUT, 25, status="PROCESSING", currency="USD")
    no_quantity = _order(db_session, store, MIDNIGHT)
    line = db_session.scalar(
        select(SalesOrderLine).where(SalesOrderLine.order_pk == no_quantity.id)
    )
    line.quantity = None
    _tx(db_session, no_quantity, CUT, 350000, status="PROCESSING")
    rows = _check_both(read, {store[0]: [0, 0, None, None]})
    _quality(rows[store[0]], missing=2)


def test_refund_success_estimates_until_the_adjustment_is_in_the_bill(db_session, read):
    store = _store(db_session, 3)
    db_session.add(ManualProductCost(spu_pk=store[1], unit_cost=30, currency="CNY"))
    order = _order(db_session, store, BEFORE)
    order.status = "COMPLETED"
    order.delivered_at = CUT - 2 * HOUR
    _tx(db_session, order, CUT, 450000)
    db_session.add(
        Case(
            order_pk=order.id,
            shop_pk=order.shop_pk,
            external_case_id=f"TEST_{uuid4()}",
            case_type="REFUND_ONLY",
            status="RETURN_OR_REFUND_REQUEST_SUCCESS",
            refund_amount=500000,
            currency="VND",
            updated_at_source=CUT + HOUR,
            synced_at=CUT + 2 * HOUR,
        )
    )
    rows = _check_both(read, {store[0]: [0, 0, -30, 0]}, reconciled=True)
    _quality(rows[store[0]], estimated=1)
    # Updated net includes the refund and a 10000 VND fee. Never deduct
    # either the requested amount or the CUSTOMER_REFUND component again.
    _tx(db_session, order, CUT + 3 * HOUR, -460000, refund=-500000)
    rows = _check_both(read, {store[0]: [0, 0, -32, 0]}, reconciled=True)
    _quality(rows[store[0]], covered=1)

    # A reopened receipt carries the exchange rate from first confirmation.
    # Even before the next audit, use 4000 rather than today's 5000.
    _observe(db_session, order, 1, "provisional")
    rows = _check_both(read, {store[0]: [0, 0, Decimal("-32.5"), 0]}, reconciled=True)
    _quality(rows[store[0]], covered=1)


def test_cancellations_without_model_require_evidence_of_recovery(db_session, read):
    store = _store(db_session, 3)
    for day in (8, 9, 10, 11):
        order = _order(db_session, store, MIDNIGHT - (11 - day) * DAY)
        order.status = "CANCELLED"
        order.cancelled_at = CUT - HOUR
        _case(db_session, order, cancelled=True)
        if day > 8:
            order.shipped_at = CUT - 2 * HOUR
        if day in (9, 10):
            _event(db_session, order, 110101)
            _tx(db_session, order, CUT, 0)
        if day == 10:
            _observe(db_session, order, 2, "provisional")
    _ad(db_session, store, 8, 1)
    _seed_cancelled_full_loss(
        db_session,
        shop_pk=store[0],
        spu_pk=store[1],
        order_id="TEST_PROFIT_CANCELLED_LOSS",
        at=BEFORE,
    )
    _check_both(read, {store[0]: [-7, 0, -40, None]}, partial_totals={store[0]: -47})
    _predict(db_session, _run(db_session, [store[0]], count=1), order, -9)
    _check_both(read, {store[0]: [-7, 0, -40, -9]})


def test_dispatched_cancellation_without_recovery_is_not_free(db_session, read):
    store = _store(db_session, 3)
    for day in (10, 11):
        order = _order(db_session, store, MIDNIGHT - (11 - day) * DAY)
        order.status = "CANCELLED"
        order.cancelled_at = CUT - HOUR
        _case(db_session, order, cancelled=True)
        if day == 10:
            _event(db_session, order, 38301)  # missing order-level timestamps
        else:
            order.shipped_at = CUT - 3 * HOUR
            _tx(db_session, order, CUT, -15000)
    _check_both(read, {store[0]: [0, 0, None, None]})


def test_cancellation_cannot_revive_old_payout_or_ignore_refund(db_session, read):
    store = _store(db_session, 3)
    loss = _order(db_session, store, BEFORE)
    loss.status = "CANCELLED"
    loss.cancelled_at = CUT
    _event(db_session, loss, 38301)
    _event(db_session, loss, 80101)
    _tx(db_session, loss, CUT, 500000)
    _observe(db_session, loss, 3, "provisional")

    refunded = _order(db_session, store, MIDNIGHT)
    refunded.status = "CANCELLED"
    refunded.cancelled_at = CUT
    _case(db_session, refunded, cancelled=True)
    db_session.add(
        Case(
            order_pk=refunded.id,
            shop_pk=refunded.shop_pk,
            external_case_id=f"TEST_{uuid4()}",
            case_type="REFUND_ONLY",
            status="RETURN_OR_REFUND_REQUEST_COMPLETE",
            synced_at=CUT + HOUR,
        )
    )
    _check_both(read, {store[0]: [0, 0, None, None]})
    _predict(db_session, _run(db_session, [store[0]], count=1), loss, -33)
    _observe(db_session, refunded, 3, "pending")
    _check_both(read, {store[0]: [0, 0, -33, None]}, partial_totals={store[0]: -33})


def test_terminal_inventory_loss_survives_first_audit(db_session, read):
    store = _store(db_session, 3)
    paid = _order(db_session, store, BEFORE)
    unbilled = _order(db_session, store, MIDNIGHT)
    for order in (paid, unbilled):
        order.status = "CANCELLED"
        order.cancelled_at = CUT
        _event(db_session, order, 80101)
    _event(db_session, unbilled, 38301)
    _tx(db_session, paid, CUT, 0)
    _check_both(read, {store[0]: [0, 0, -40, -40]})
    _observe(db_session, paid, 2, "provisional")
    _observe(db_session, unbilled, 2, "pending")
    _check_both(read, {store[0]: [0, 0, -40, -40]})


def test_paid_estimated_cost_and_live_refund_have_distinct_values(db_session, read):
    store = _store(db_session, 3)
    estimated = _order(db_session, store, BEFORE)
    _tx(db_session, estimated, CUT, 500000)
    db_session.add(
        ProfitForecastOutcome(
            order_pk=estimated.id,
            shop_pk=estimated.shop_pk,
            observed_at=CUT + HOUR,
            status="provisional",
            outcome="sale",
            net_vnd=500000,
            cost_cny=40,
            evidence={"reason_codes": ["payment_paid", "estimated_cost"]},
        )
    )
    unarchived = _order(db_session, store, MIDNIGHT)
    _tx(db_session, unarchived, CUT, 500000)
    _case(db_session, unarchived)
    _check_both(read, {store[0]: [0, 0, 60, None]}, partial_totals={store[0]: 60})
