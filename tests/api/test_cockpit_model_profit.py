"""Reconcile the two cockpit views against the same isolated ERP facts."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from tests.analytics.test_forecast_settlement import _tx
from tests.api.test_bi_cockpit import _seed_ad, _seed_cancelled_full_loss, _seed_spu
from tests.api.test_outstanding_profit import CUT, HOUR, NOW, _observe, _run, _shop
from tts_erp_v2.analytics import cockpit, spu_profitability
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.db.models import (
    ChannelAccount,
    ChannelProduct,
    SalesOrder,
    SalesOrderLine,
)
from tts_erp_v2.db.models.after_sales import Case
from tts_erp_v2.db.models.fulfillment import Shipment, TrackingEvent
from tts_erp_v2.db.models.fx import ExchangeRate, ExchangeRateSnapshot
from tts_erp_v2.db.models.profit_forecast import (
    ProfitForecastOrder,
    ProfitForecastOutcome,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
DAY = timedelta(days=1)
# Same UTC date. The second instant is midnight on December 11 in Vietnam.
BEFORE = CUT - DAY - timedelta(seconds=1)
MIDNIGHT = CUT - DAY


@pytest.fixture
def read(api_client, readonly_key, db_session, monkeypatch):
    # Use real HTTP handlers and the rollback fixture's uncommitted data.
    monkeypatch.setitem(
        api_client.app.dependency_overrides, get_session, lambda: db_session
    )
    # Both the outer request and the nested SPU overview use this transaction.
    for module in (cockpit, spu_profitability):
        monkeypatch.setattr(
            module, "consistent_read_snapshot", lambda _: nullcontext(NOW)
        )
    snapshot = ExchangeRateSnapshot(
        base_code="USD",
        upstream_last_update=CUT - 3 * HOUR,
        fetched_at=CUT - HOUR,
        rates_count=3,
    )
    db_session.add(snapshot)
    db_session.flush()
    for currency, rate in (("USD", 1), ("CNY", 7), ("VND", 35000)):
        db_session.add(
            ExchangeRate(
                snapshot_id=snapshot.id,
                base_code="USD",
                target_code=currency,
                rate=Decimal(rate),
            )
        )
    db_session.flush()

    def get(path: str, **params):
        db_session.flush()
        response = api_client.get(
            "/v2/bi/" + path,
            params={"start_date": "2026-12-08", "end_date": "2026-12-11", **params},
            headers={"X-API-Key": readonly_key},
        )
        assert response.status_code == 200, response.text
        return response.json()

    return get


def _store(session: Session, number: int) -> tuple[int, int]:
    key = _shop(session, f"TEST_PROFIT_{number}")
    session.get(ChannelAccount, key).shop_alias = f"{number}店-TEST_PROFIT"
    spu = _seed_spu(session, key, spu_id=f"TEST_PROFIT_SPU_{number}")
    return key, spu


def _order(
    session: Session, store: tuple[int, int], created: datetime, *, lines: int = 1
) -> SalesOrder:
    shop, spu = store
    order = SalesOrder(
        shop_pk=shop,
        order_id=f"TEST_PROFIT_{uuid4()}",
        status="DELIVERED",
        currency="VND",
        order_time=created,
        paid_at=CUT - HOUR,
        synced_at=created,
    )
    session.add(order)
    session.flush()
    for i in range(lines):
        session.add(
            SalesOrderLine(
                order_pk=order.id,
                external_line_id=f"TEST_PROFIT_{order.id}_{i}",
                spu_pk=spu,
                quantity=Decimal(1),
                unit_price=Decimal(500000),
                currency="VND",
                synced_at=created,
            )
        )
    session.flush()
    return order


def _predict(
    session: Session,
    run: UUID,
    order: SalesOrder,
    amount: int,
    *,
    processing: bool = False,
) -> None:
    selected = "processing" if processing else "status_mid"
    session.add(
        ProfitForecastOrder(
            run_id=run,
            shop_pk=order.shop_pk,
            order_pk=order.id,
            stage="SIGNED",
            signed_age=0,
            bucket="processing" if processing else "unbilled",
            gmv_cny=100,
            cost_cny=40,
            fx_vnd_per_cny=4000,
            expected_cny=amount,
            stress_cny=amount if processing else amount - 5,
            loss_probability=None if processing else Decimal("0.2"),
            selected_model=selected,
            features={},
            candidates={
                selected: {"expected_cny": str(amount)},
                "v14": {"expected_cny": "999"},
            },
        )
    )
    session.flush()


def _ad(session: Session, store: tuple[int, int], day: int, dollars: int) -> None:
    key, spu = store
    _seed_ad(
        session,
        day=date(2026, 12, day),
        spend=str(dollars),
        seller=session.get(ChannelAccount, key).shop_id,
        product=session.get(ChannelProduct, spu).spu_id,
    )


def _check_both(read, expected: dict[int | None, list[int | None]]) -> None:
    rows = {row["shopPk"]: row for row in read("shop-comparison")["rows"]}
    for shop, amounts in expected.items():
        row = rows[shop]
        dashboard = read(
            "cockpit",
            profit_basis="shop_comparison",
            **({"shop_pk": shop} if shop is not None else {}),
        )
        assert dashboard["range"]["timezone"] == "Asia/Ho_Chi_Minh"
        assert len(dashboard["series"]) == len(row["days"]) == 4
        for i, (point, entry, value) in enumerate(
            zip(dashboard["series"], row["days"], amounts, strict=True)
        ):
            assert point["date"] == entry["date"] == date(2026, 12, 8 + i).isoformat()
            if value is None:
                assert point["forecast_profit"] is entry["values"]["forecast"] is None
            else:
                assert (
                    Decimal(point["forecast_profit"])
                    == Decimal(entry["values"]["forecast"])
                    == value
                )
        if None in amounts:
            assert row["current"]["forecast"] is None
        else:
            assert Decimal(row["current"]["forecast"]) == sum(amounts)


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
    _check_both(
        read, {a[0]: [0, -14, 23, -17], b[0]: [0, 0, 0, 24], None: [0, -14, 23, 7]}
    )


def test_incomplete_day_is_a_gap_and_never_uses_an_older_pool(db_session, read):
    a, b = (_store(db_session, n) for n in (3, 4))
    shops = [a[0], b[0]]
    removed = _order(db_session, a, BEFORE)
    _predict(db_session, _run(db_session, shops, count=1, hour=1), removed, 99)
    latest = _run(db_session, shops, count=2, hour=2)
    _predict(db_session, latest, _order(db_session, a, MIDNIGHT), 16)
    _predict(db_session, latest, _order(db_session, b, BEFORE), 32)
    _ad(db_session, a, 10, 1)
    _check_both(
        read, {a[0]: [0, 0, None, 16], b[0]: [0, 0, 32, 0], None: [0, 0, None, 16]}
    )


def test_orders_before_the_audit_only_paid_bills_are_actual(db_session, read):
    store = _store(db_session, 3)
    settled = _order(db_session, store, BEFORE)
    pending = _order(db_session, store, MIDNIGHT)
    _tx(db_session, settled, CUT, 500000, refund=-10000)
    _tx(db_session, pending, CUT, 500000, status="PROCESSING")
    _ad(db_session, store, 10, 1)
    # 500000 / current 5000 - 40 default purchase cost - 7 ad spend.
    # The refund is already included in the settlement net.
    _check_both(read, {store[0]: [0, 0, 53, None], None: [0, 0, 53, None]})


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
    _check_both(read, {store[0]: [0, 0, 30, None]})


def _event(session, order, code):
    shipment = Shipment(
        order_pk=order.id, external_package_id=f"TEST_{uuid4()}", synced_at=CUT
    )
    session.add(shipment)
    session.flush()
    session.add(
        TrackingEvent(
            shipment_id=shipment.id,
            external_event_key=f"TEST_{uuid4()}",
            action_code=code,
            event_at=CUT - HOUR,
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
    _check_both(read, {store[0]: [-7, 0, -40, None]})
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
    _check_both(read, {store[0]: [0, 0, -33, None]})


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
    _check_both(read, {store[0]: [0, 0, 60, None]})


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
