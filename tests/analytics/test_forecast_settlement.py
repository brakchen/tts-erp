"""Synthetic ERP statements observed from multiple forecast runs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from tts_erp_v2.analytics.forecast_audit import settlement
from tts_erp_v2.analytics.forecast_audit.pricing import Prices
from tts_erp_v2.analytics.forecast_audit.settlement import load_ledger, sync_outcomes
from tts_erp_v2.db.models.after_sales import Case
from tts_erp_v2.db.models.commerce import (
    ChannelAccount,
    ChannelProduct,
    SalesOrder,
    SalesOrderLine,
)
from tts_erp_v2.db.models.finance import (
    SettlementComponent,
    SettlementStatement,
    SettlementTransaction,
)
from tts_erp_v2.db.models.fulfillment import Shipment, TrackingEvent
from tts_erp_v2.db.models.integration import RawRecord
from tts_erp_v2.db.models.profit_forecast import (
    ProfitForecastOrder,
    ProfitForecastOutcome,
    ProfitForecastRun,
)
from tts_erp_v2.jobs.tiktok.finance import _store_raw

CUT = datetime(2099, 10, 9, 17, tzinfo=UTC)
DAY = timedelta(days=1)
STATEMENTS = "/finance/202309/statements"


def _add(session, instance):
    session.add(instance)
    session.flush()
    return instance


@pytest.fixture
def archived(db_session, monkeypatch):
    shop = _add(
        db_session, ChannelAccount(platform="tiktok", shop_id="TEST_AUDIT_SETTLE")
    )
    product = _add(
        db_session, ChannelProduct(shop_pk=shop.id, spu_id="TEST_AUDIT_SETTLE_PRODUCT")
    )
    order = _add(
        db_session,
        SalesOrder(
            shop_pk=shop.id,
            order_id="TEST_AUDIT_ORDER",
            currency="VND",
            status="DELIVERED",
            order_time=CUT - 5 * DAY,
            delivered_at=CUT - DAY,
        ),
    )
    line = _add(
        db_session,
        SalesOrderLine(
            order_pk=order.id,
            external_line_id="TEST_AUDIT_LINE",
            spu_pk=product.id,
            quantity=Decimal(2),
            unit_price=Decimal(100000),
            currency="VND",
        ),
    )
    for day in [CUT - DAY, CUT]:
        run = _add(
            db_session,
            ProfitForecastRun(
                run_id=uuid4(),
                as_of_date=day.date(),
                cutoff_at=day,
                model_version="TEST_V15",
                strategy="age_half",
                valuation_basis="as_of",
                cost_as_of=day,
                input_hash="e" * 64,
                manifest={},
                order_count=1,
            ),
        )
        _add(
            db_session,
            ProfitForecastOrder(
                run_id=run.run_id,
                order_pk=order.id,
                shop_pk=shop.id,
                stage="SIGNED",
                bucket="unbilled",
                signed_age=0,
                gmv_cny=50,
                cost_cny=20,
                fx_vnd_per_cny=4000,
                expected_cny=18,
                stress_cny=15,
                loss_probability=Decimal("0.2"),
                selected_model="TEST_Model",
                features={},
                candidates={},
            ),
        )
    quotes = {(shop.id, product.id): (Decimal(10), "manual", "manual/1")}
    prices = Prices(Decimal(4000), "TEST_FX1", CUT, "TEST_COSTS", {}, quotes, {})
    monkeypatch.setattr(settlement, "load_prices", lambda *_: prices)
    return order, line, quotes


def _status(session, statement, when, status):
    return _add(
        session,
        RawRecord(
            endpoint=STATEMENTS,
            external_id=statement.external_statement_id,
            captured_at=when,
            synced_at=when,
            payload={"payment_status": status},
        ),
    )


def _tx(
    session,
    order,
    when,
    amount,
    *,
    status="PAID",
    currency="VND",
    refund=0,
    component=True,
    line=None,
    case=None,
):
    key = "TEST_" + uuid4().hex
    st = _add(
        session,
        SettlementStatement(
            external_statement_id=key,
            statement_time=when,
            synced_at=when,
            currency=currency,
        ),
    )
    if status:
        st.raw_record_id = _status(session, st, when, status).id
    tx = _add(
        session,
        SettlementTransaction(
            settlement_statement_id=st.id,
            external_transaction_id=key,
            order_pk=order.id if case is None else None,
            sales_order_line_id=line.id if line else None,
            after_sales_case_id=case.id if case else None,
            synced_at=when,
        ),
    )
    if amount is not None:
        tx.raw_record_id = _add(
            session,
            RawRecord(
                endpoint=f"{STATEMENTS}/{key}/statement_transactions",
                external_id=key,
                captured_at=when,
                synced_at=when,
                payload={
                    "order_id": order.order_id,
                    "transaction_id": key,
                    "settlement_amount": str(amount),
                    "customer_refund_amount": str(refund),
                    "currency": currency,
                },
            ),
        ).id
        if component:
            for name, value in (("SETTLEMENT", amount), ("CUSTOMER_REFUND", refund)):
                _add(
                    session,
                    SettlementComponent(
                        transaction_id=tx.id,
                        component_code=name,
                        amount=value,
                        currency=currency,
                        created_at=when,
                        updated_at=when,
                    ),
                )
    session.flush()
    return st, tx


def _history(session, order):
    return session.scalars(
        select(ProfitForecastOutcome)
        .where(ProfitForecastOutcome.order_pk == order.id)
        .order_by(ProfitForecastOutcome.observed_at)
    ).all()


def test_payment_cutoff_raw_only_and_reopened_adjustment(db_session, archived):
    order, line, _ = archived
    st, tx = _tx(db_session, order, CUT, 160000, status="PROCESSING", component=False)
    _status(db_session, st, CUT + 2 * DAY, "PAID")
    assert load_ledger(db_session, [order.id], CUT) == {}
    assert not load_ledger(db_session, [order.id], CUT + 2 * DAY)[order.id].paid
    assert sync_outcomes(db_session, observed_at=CUT + DAY, order_pks=set()) == 0
    assert sync_outcomes(db_session, observed_at=CUT + DAY, order_pks={order.id}) == 1
    assert sync_outcomes(db_session, observed_at=CUT + 2 * DAY) == 0
    assert sync_outcomes(db_session, observed_at=CUT + 3 * DAY) == 1
    first, paid = _history(db_session, order)
    assert first.status == "provisional" and first.net_vnd == 160000
    assert first.evidence["source"] == "erp_statement_raw"
    assert "payment_processing" in first.evidence["reason_codes"]
    assert paid.status == "confirmed" and paid.outcome == "sale"
    assert paid.evidence["transaction_pks"] == [tx.id]
    assert paid.evidence["fx_version"] == "TEST_FX1"
    assert paid.evidence["signals"][0]["code"].endswith(".PAID")
    # One row linked by both order and line is one adjustment. Its refund is
    # already reflected in SETTLEMENT, never subtracted a second time.
    new, adjustment = _tx(
        db_session,
        order,
        CUT + 3 * DAY,
        -20000,
        refund=-20000,
        status="PROCESSING",
        line=line,
    )
    _status(db_session, new, CUT + 4 * DAY, "PAID")
    assert sync_outcomes(db_session, observed_at=CUT + 4 * DAY) == 1
    assert sync_outcomes(db_session, observed_at=CUT + 5 * DAY) == 1
    _, _, reopened, partial = _history(db_session, order)
    assert reopened.status == "provisional" and reopened.net_vnd == 140000
    assert partial.status == "confirmed" and partial.outcome == "partial"
    assert partial.net_vnd == 140000
    assert partial.evidence["transaction_pks"] == [tx.id, adjustment.id]
    assert sync_outcomes(db_session, observed_at=CUT + 5 * DAY) == 0


def test_revised_transaction_missing_net_cannot_reuse_component(db_session, archived):
    order, _, _ = archived
    statement, tx = _tx(db_session, order, CUT, 150000)
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    correction = _add(
        db_session,
        RawRecord(
            endpoint=f"{STATEMENTS}/{statement.external_statement_id}/statement_transactions",
            external_id=tx.external_transaction_id,
            captured_at=CUT + 2 * DAY,
            synced_at=CUT + 2 * DAY,
            payload={
                "order_id": order.order_id,
                "transaction_id": tx.external_transaction_id,
                "currency": "VND",
            },
        ),
    )
    tx.raw_record_id = correction.id
    db_session.flush()
    assert (
        load_ledger(db_session, [order.id], CUT + 2 * DAY)[order.id].net_vnd == 150000
    )
    assert sync_outcomes(db_session, observed_at=CUT + 3 * DAY) == 1
    initial, revised = _history(db_session, order)
    assert initial.status == "confirmed" and initial.net_vnd == 150000
    assert revised.status == "provisional" and revised.net_vnd is None
    assert "missing_settlement" in revised.evidence["reason_codes"]


def test_repaid_statement_keeps_each_transition_and_dedups_retries(
    db_session, archived
):
    order, _, _ = archived
    statement, _ = _tx(db_session, order, CUT, 150000, status=None)
    revisions = []
    for i, status in enumerate(("PAID", "PROCESSING", "PAID")):
        params = {
            "endpoint": STATEMENTS,
            "external_id": statement.external_statement_id,
            "payload": {"payment_status": status},
        }
        raw = _store_raw(db_session, **params)
        assert raw.id not in revisions
        revisions.append(raw.id)
        raw.captured_at = raw.synced_at = CUT + i * DAY
        statement.raw_record_id = raw.id
        db_session.flush()
        assert _store_raw(db_session, **params).id == raw.id

    for day in (1, 2, 3):
        assert sync_outcomes(db_session, observed_at=CUT + day * DAY) == 1
    initial, reopened, repaid = _history(db_session, order)
    assert [initial.status, reopened.status, repaid.status] == [
        "confirmed",
        "provisional",
        "confirmed",
    ]
    assert "payment_processing" in reopened.evidence["reason_codes"]
    assert repaid.net_vnd == initial.net_vnd == 150000
    assert sync_outcomes(db_session, observed_at=CUT + 4 * DAY) == 0


def test_legacy_reused_payment_pointer_is_not_backdated(db_session, archived):
    order, _, _ = archived
    now = db_session.scalar(select(func.now()))
    statement, _ = _tx(db_session, order, now - 3 * DAY, 150000)
    # Before consecutive dedup, a second PAID sync relinked the old raw
    # row instead of inserting one. Only the link update dates that return.
    _status(db_session, statement, now - DAY, "PROCESSING")
    db_session.refresh(statement)
    link_at = statement.updated_at
    assert now - DAY < link_at
    before = load_ledger(db_session, [order.id], link_at)[order.id]
    after = load_ledger(db_session, [order.id], link_at + DAY)[order.id]
    assert not before.paid and "payment_processing" in before.reason_codes
    assert after.paid and after.signals[0].first_seen_at == link_at


def test_pending_cost_correction_and_fx_lock(db_session, archived, monkeypatch):
    order, line, quotes = archived
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    assert _history(db_session, order)[0].status == "pending"
    _tx(db_session, order, CUT + DAY, 150000)
    quotes.clear()
    assert sync_outcomes(db_session, observed_at=CUT + 2 * DAY) == 1
    estimated = _history(db_session, order)[-1]
    assert estimated.status == "provisional"
    assert "estimated_cost" in estimated.evidence["reason_codes"]
    quotes[order.shop_pk, line.spu_pk] = (Decimal(11), "purchase", "purchase/1")
    assert sync_outcomes(db_session, observed_at=CUT + 3 * DAY) == 1
    v1 = _history(db_session, order)[-1]
    assert v1.cost_cny == 22 and v1.status == "confirmed"
    newer = Prices(
        Decimal(5000), "TEST_FX2", CUT + 3 * DAY, "TEST_CHANGED", {}, quotes, {}
    )
    monkeypatch.setattr(settlement, "load_prices", lambda *_: newer)
    assert sync_outcomes(db_session, observed_at=CUT + 4 * DAY) == 0
    quotes[order.shop_pk, line.spu_pk] = (Decimal(12), "manual", "manual/2")
    assert sync_outcomes(db_session, observed_at=CUT + 5 * DAY) == 1
    v2 = _history(db_session, order)[-1]
    assert v2.cost_cny == 24 and v2.fx_vnd_per_cny == 4000
    assert v2.evidence["cost_version"] != v1.evidence["cost_version"]
    assert v2.evidence["fx_version"] == v1.evidence["fx_version"]


@pytest.mark.parametrize(
    ("status", "amount", "currency", "reason"),
    [
        (None, 20000, "VND", "payment_unknown"),
        ("FAILED", 20000, "VND", "payment_failed"),
        ("PAID", None, "VND", "missing_settlement"),
        ("PAID", 20000, "USD", "non_vnd"),
        ("PAID", 0, "VND", "unresolved_outcome"),
    ],
)
def test_incomplete_transaction_blocks_confirmation(
    db_session, archived, status, amount, currency, reason
):
    order, _, _ = archived
    _tx(db_session, order, CUT, amount, status=status, currency=currency)
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    row = _history(db_session, order)[0]
    assert row.status == "provisional"
    assert reason in row.evidence["reason_codes"]
    if amount is None or currency != "VND":
        assert row.net_vnd is None


def test_completed_return_case_links_full_loss_without_double_count(
    db_session, archived
):
    order, _, _ = archived
    case = _add(
        db_session,
        Case(
            shop_pk=order.shop_pk,
            order_pk=order.id,
            external_case_id="TEST_REFUND",
            case_type="RETURN_AND_REFUND",
            status="RETURN_OR_REFUND_REQUEST_COMPLETE",
            updated_at_source=CUT - DAY,
            synced_at=CUT,
            refund_amount=200000,
            currency="VND",
        ),
    )
    _, tx = _tx(db_session, order, CUT, -2000, case=case)
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    row = _history(db_session, order)[0]
    assert (
        row.status == "confirmed"
        and row.outcome == "full_loss"
        and row.net_vnd == -2000
    )
    assert row.evidence["transaction_pks"] == [tx.id]
    assert row.evidence["signals"][0]["code"].startswith("case.")


def test_success_reopens_paid_sale_until_all_refunds_appear(db_session, archived):
    order, _, _ = archived
    _tx(db_session, order, CUT, 160000)
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    for index, amount in enumerate((160000, 40000)):
        _add(
            db_session,
            Case(
                shop_pk=order.shop_pk,
                order_pk=order.id,
                external_case_id=f"TEST_SUCCESS_{index}",
                case_type="REFUND_ONLY",
                status="RETURN_OR_REFUND_REQUEST_SUCCESS",
                updated_at_source=CUT + DAY,
                synced_at=CUT + DAY,
                refund_amount=amount,
                currency="VND",
            ),
        )
    seen = CUT + 2 * DAY
    facts = settlement._facts(db_session, [order.id], seen)[order.id]
    assert not facts.open_case and facts.refunded
    assert facts.success_refund == facts.refund == 200000
    assert sync_outcomes(db_session, observed_at=seen) == 1
    _tx(db_session, order, seen, -40000, refund=-40000)
    assert sync_outcomes(db_session, observed_at=seen + DAY) == 1
    _tx(db_session, order, seen + DAY, -122000, refund=-160000)
    assert sync_outcomes(db_session, observed_at=seen + 2 * DAY) == 1
    sale, reopened, incomplete, settled = _history(db_session, order)
    assert sale.status == "confirmed" and sale.net_vnd == 160000
    for row in (reopened, incomplete):
        assert row.status == "provisional" and row.outcome is None
        assert "refund_pending" in row.evidence["reason_codes"]
    assert settled.status == "confirmed" and settled.outcome == "full_loss"
    assert settled.net_vnd == -2000


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [(40000, "VND", "partial"), (None, "VND", None), (40000, "USD", None)],
)
def test_success_requires_verified_amount(
    db_session, archived, amount, currency, expected
):
    order, _, _ = archived
    _add(
        db_session,
        Case(
            shop_pk=order.shop_pk,
            order_pk=order.id,
            external_case_id="TEST_SUCCESS",
            case_type="REFUND_ONLY",
            status="RETURN_OR_REFUND_REQUEST_SUCCESS",
            synced_at=CUT,
            refund_amount=amount,
            currency=currency,
        ),
    )
    _tx(db_session, order, CUT, 120000, refund=-40000)
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    row = _history(db_session, order)[0]
    assert row.outcome == expected
    assert (row.status == "confirmed") == bool(expected)
    assert row.net_vnd == 120000
    if expected:
        # An additional unpriced case makes it impossible to attribute the
        # single receipt's refund to the SUCCESS case with certainty.
        _add(
            db_session,
            Case(
                shop_pk=order.shop_pk,
                order_pk=order.id,
                external_case_id="TEST_OTHER_REFUND",
                case_type="REFUND_ONLY",
                status="RETURN_OR_REFUND_REQUEST_COMPLETE",
                synced_at=CUT + DAY,
            ),
        )
        assert sync_outcomes(db_session, observed_at=CUT + 2 * DAY) == 1
        assert (
            "refund_pending" in _history(db_session, order)[-1].evidence["reason_codes"]
        )


@pytest.mark.parametrize(
    ("codes", "net", "expected"),
    [
        ([], None, "recovered"),
        ([110101], 0, "recovered"),
        ([38301, 80101], -10000, "full_loss"),
        ([38301, 100101], 0, "full_loss"),
        ([100101], -10000, "full_loss"),
        ([50101, 100101], 0, None),
        ([110101, 100101], 0, None),
        ([100101, 38301], 0, None),
        ([38301], 0, None),
    ],
)
def test_cancel_needs_positive_evidence(db_session, archived, codes, net, expected):
    order, _, _ = archived
    order.status = "CANCELLED"
    order.delivered_at = None
    order.cancelled_at = CUT
    if not codes:
        _add(
            db_session,
            Case(
                shop_pk=order.shop_pk,
                order_pk=order.id,
                external_case_id="TEST_CANCEL",
                case_type="CANCELLATION",
                status="CANCELLATION_REQUEST_COMPLETE",
                updated_at_source=CUT,
                synced_at=CUT,
            ),
        )
    else:
        order.shipped_at = CUT - DAY
        ship = _add(
            db_session, Shipment(order_pk=order.id, external_package_id="TEST_PACKAGE")
        )
        for code in codes:
            _add(
                db_session,
                TrackingEvent(
                    shipment_id=ship.id,
                    external_event_key=f"TEST_{code}",
                    action_code=code,
                    event_at=CUT - DAY,
                    synced_at=CUT,
                ),
            )
        _tx(db_session, order, CUT, net)
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    row = _history(db_session, order)[0]
    assert (row.status == "confirmed") == bool(expected)
    assert row.outcome == expected
    if expected == "recovered":
        assert row.net_vnd == 0


def test_pre_dispatch_cancellation_with_buyer_refund_clears_on_payment(
    db_session, archived
):
    order, _, _ = archived
    order.status = "CANCELLED"
    order.delivered_at = None
    order.cancelled_at = CUT
    _add(
        db_session,
        Case(
            shop_pk=order.shop_pk,
            order_pk=order.id,
            external_case_id="TEST_CANCEL_BEFORE_SHIPMENT",
            case_type="CANCELLATION",
            status="CANCELLATION_REQUEST_COMPLETE",
            synced_at=CUT,
        ),
    )
    statement, _ = _tx(db_session, order, CUT, 0, refund=-200000, status="PROCESSING")
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    statement.raw_record_id = _status(db_session, statement, CUT + DAY, "PAID").id
    db_session.flush()
    assert sync_outcomes(db_session, observed_at=CUT + 2 * DAY) == 1
    pending, settled = _history(db_session, order)
    assert pending.status == "provisional"
    assert settled.status == "confirmed" and settled.outcome == "recovered"
    assert settled.net_vnd == 0


@pytest.mark.parametrize(
    "payload",
    [
        None,  # Both shipment rows, but only the first tracking event is visible.
        {"packages": [{"id": "TEST_PACKAGE_0"}, {"id": "TEST_PACKAGE_1"}]},
        {
            "packages": [{"id": "TEST_PACKAGE_0"}],
            "line_items": [
                {"package_id": "TEST_PACKAGE_0"},
                {"package_id": "TEST_PACKAGE_1"},
            ],
        },
    ],
)
def test_all_packages_lost_then_compensated(db_session, archived, payload):
    order, _, _ = archived
    order.status = "CANCELLED"
    order.delivered_at = None
    order.cancelled_at = CUT
    if payload:
        order.raw_record_id = _add(
            db_session,
            RawRecord(
                endpoint="/order/202309/orders/search",
                external_id=order.order_id,
                payload={"id": order.order_id, **payload},
                synced_at=CUT,
                captured_at=CUT,
            ),
        ).id
    _tx(db_session, order, CUT, 0, refund=-200000)
    for i in range(2):
        shipment = _add(
            db_session,
            Shipment(
                order_pk=order.id,
                external_package_id=f"TEST_PACKAGE_{i}",
                # Search initially persists just the first stub.
                synced_at=CUT + i * DAY if payload else CUT,
            ),
        )
        _add(
            db_session,
            TrackingEvent(
                shipment_id=shipment.id,
                external_event_key=f"TEST_LOST_{i}",
                action_code=100101,
                event_at=CUT,
                synced_at=CUT + i * DAY,
            ),
        )
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    assert sync_outcomes(db_session, observed_at=CUT + 2 * DAY) == 1
    _tx(db_session, order, CUT + 2 * DAY, 60000)
    assert sync_outcomes(db_session, observed_at=CUT + 3 * DAY) == 1
    assert sync_outcomes(db_session, observed_at=CUT + 4 * DAY) == 0
    pending, loss, compensated = _history(db_session, order)
    assert pending.status == "provisional" and pending.outcome is None
    assert loss.status == "confirmed" and loss.outcome == "full_loss"
    assert loss.net_vnd == 0 and "package_lost" in loss.evidence["reason_codes"]
    assert compensated.status == "confirmed" and compensated.outcome == "partial"
    assert "loss_compensation" in compensated.evidence["reason_codes"]
    assert compensated.net_vnd / compensated.fx_vnd_per_cny - compensated.cost_cny == -5


def test_single_package_declarations_are_not_a_split():
    assert not settlement._missing_packages(
        {"TEST_PACKAGE"},
        [{"id": "TEST_PACKAGE"}],
        [{"package_id": "TEST_PACKAGE"}, {"package_id": "TEST_PACKAGE"}],
    )
    assert not settlement._missing_packages(
        {"TEST_ORDER_ID"}, [], [{"package_id": "TEST_PACKAGE"}]
    )
    assert settlement._missing_packages(
        {"TEST_PACKAGE"}, [{"id": "TEST_PACKAGE"}, {}], []
    )
    assert settlement._missing_packages({"TEST_PACKAGE"}, [{"id": "TEST_OTHER"}], [])


def test_return_pending_then_withdrawn_reopens_sale(db_session, archived):
    order, _, _ = archived
    _tx(db_session, order, CUT, 150000)
    case = _add(
        db_session,
        Case(
            shop_pk=order.shop_pk,
            order_pk=order.id,
            external_case_id="TEST_OPEN",
            case_type="REFUND_ONLY",
            status="RETURN_OR_REFUND_REQUEST_PENDING",
            synced_at=CUT,
        ),
    )
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    assert "open_case" in _history(db_session, order)[-1].evidence["reason_codes"]
    case.status = "RETURN_OR_REFUND_REQUEST_CANCEL"
    db_session.flush()
    assert sync_outcomes(db_session, observed_at=CUT + 2 * DAY) == 1
    row = _history(db_session, order)[-1]
    assert row.status == "confirmed" and row.outcome == "sale"


def test_missing_fx_and_manual_price_exchange_revaluation(
    db_session, archived, monkeypatch
):
    order, line, quotes = archived
    _tx(db_session, order, CUT, 150000)

    def unavailable(*args):
        raise LookupError("TEST_FX_UNAVAILABLE")

    monkeypatch.setattr(settlement, "load_prices", unavailable)
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    row = _history(db_session, order)[-1]
    assert row.status == "provisional" and "missing_fx" in row.evidence["reason_codes"]
    prices = Prices(Decimal(4000), "TEST_FX1", CUT, "TEST_MANUAL", {}, quotes, {})
    monkeypatch.setattr(settlement, "load_prices", lambda *_: prices)
    quotes[order.shop_pk, line.spu_pk] = (
        Decimal(10),
        "manual",
        "manual/1/VND/40000/fx/1",
    )
    assert sync_outcomes(db_session, observed_at=CUT + 2 * DAY) == 1
    quotes[order.shop_pk, line.spu_pk] = (
        Decimal(11),
        "manual",
        "manual/1/VND/40000/fx/2",
    )
    assert sync_outcomes(db_session, observed_at=CUT + 3 * DAY) == 0
    quotes[order.shop_pk, line.spu_pk] = (
        Decimal(12),
        "manual",
        "manual/1/VND/44000/fx/2",
    )
    assert sync_outcomes(db_session, observed_at=CUT + 4 * DAY) == 1
    row = _history(db_session, order)[-1]
    assert row.cost_cny == 24 and row.evidence["cost_version"].endswith("/fx/2")


def test_incomplete_adjustment_cannot_confirm_using_earlier_amount(
    db_session, archived
):
    order, _, _ = archived
    _, first = _tx(db_session, order, CUT, 150000)
    _, second = _tx(db_session, order, CUT + DAY, None)
    assert sync_outcomes(db_session, observed_at=CUT + DAY) == 1
    assert sync_outcomes(db_session, observed_at=CUT + 2 * DAY) == 1
    prior, row = _history(db_session, order)
    assert prior.status == "confirmed" and prior.net_vnd == 150000
    assert row.status == "provisional" and row.net_vnd is None
    assert row.evidence["transaction_pks"] == [first.id, second.id]


def test_identical_receipt_with_a_new_capture_id_is_not_a_revision(
    db_session, archived
):
    order, _, _ = archived
    st, _ = _tx(db_session, order, CUT + DAY, 160000)
    assert sync_outcomes(db_session, observed_at=CUT + 2 * DAY) == 1
    _status(db_session, st, CUT + 3 * DAY, "PAID")
    assert sync_outcomes(db_session, observed_at=CUT + 4 * DAY) == 0
    assert len(_history(db_session, order)) == 1
