"""Reconcile the two cockpit views against the same isolated ERP facts."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.analytics.test_forecast_settlement import _tx
from tests.api.test_bi_cockpit import _seed_ad, _seed_cancelled_full_loss, _seed_spu
from tests.api.test_outstanding_profit import CUT, HOUR, NOW, _observe, _run, _shop
from tts_erp_v2.analytics import cockpit, shop_comparison, spu_profitability
from tts_erp_v2.analytics.forecast_audit import settlement
from tts_erp_v2.analytics.forecast_audit.pricing import Prices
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
from tts_erp_v2.db.models.procurement import ManualProductCost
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
        query = {"start_date": "2026-12-08", "end_date": "2026-12-11", **params}
        response = api_client.get(
            "/v2/bi/" + path,
            params={key: value for key, value in query.items() if value is not None},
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
    cost: int = 40,
    features: dict | None = None,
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
            cost_cny=cost,
            fx_vnd_per_cny=4000,
            expected_cny=amount,
            stress_cny=amount if processing else amount - 5,
            loss_probability=None if processing else Decimal("0.2"),
            selected_model=selected,
            features=features or {},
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


def _quality(
    record: dict, *, covered: int = 0, estimated: int = 0, missing: int = 0
) -> None:
    quality = record["forecast_quality"]
    total = covered + estimated + missing
    assert quality["total_count"] == total
    assert quality["covered_count"] == covered
    assert quality["estimated_count"] == estimated
    assert quality["missing_count"] == missing
    if total:
        assert isinstance(quality["coverage_rate"], str)
        assert Decimal(quality["coverage_rate"]) == Decimal(covered) / total
    else:
        assert quality["coverage_rate"] is None


def _check_both(
    read,
    expected: dict[int | None, list[int | Decimal | None]],
    *,
    partial_totals: dict[int | None, int] | None = None,
    reconciled: bool = False,
) -> dict[int | None, dict]:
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
            assert point["forecast_quality"] == entry["forecast_quality"]
            if value is None:
                assert point["forecast_profit"] is entry["values"]["forecast"] is None
            else:
                assert (
                    Decimal(point["forecast_profit"])
                    == Decimal(entry["values"]["forecast"])
                    == value
                )
                if reconciled:
                    assert (
                        Decimal(point["net_profit"])
                        == Decimal(entry["values"]["profit"])
                        == value
                    )
        if partial_totals and shop in partial_totals:
            assert Decimal(row["current"]["forecast"]) == partial_totals[shop]
        elif None in amounts:
            assert row["current"]["forecast"] is None
        else:
            assert Decimal(row["current"]["forecast"]) == sum(amounts)
        if reconciled:
            assert (
                Decimal(dashboard["totals"]["net_profit"])
                == Decimal(row["current"]["profit"])
                == Decimal(row["current"]["forecast"])
            )
    return rows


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


def test_loss_keeps_matched_purchase_price_over_default(db_session, read):
    store = _store(db_session, 3)
    run = _run(db_session, [store[0]], count=2)
    for day, source in [(BEFORE, "purchase"), (MIDNIGHT, "shop_median")]:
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
                {"line_pk": line_pk, "spu_pk": store[1], "qty": 1, "source": "purchase"}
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
                {"line_pk": line_pk, "spu_pk": store[1], "qty": 1, "source": "purchase"}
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
                        "source": "purchase",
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
