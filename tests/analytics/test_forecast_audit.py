"""Use only synthetic commerce entities inside the isolated transaction."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError

from tts_erp_v2.analytics.forecast_audit.__main__ import main
from tts_erp_v2.analytics.forecast_audit.records import Forecast, Observation
from tts_erp_v2.analytics.forecast_audit.repository import save_forecast, save_outcomes
from tts_erp_v2.analytics.forecast_audit.review import (
    list_runs,
    order_history,
    review_run,
)
from tts_erp_v2.db.models import ChannelAccount, SalesOrder, SalesOrderLine
from tts_erp_v2.db.models.finance import (
    SettlementComponent,
    SettlementStatement,
    SettlementTransaction,
)
from tts_erp_v2.db.models.profit_forecast import (
    ProfitForecastOrder,
    ProfitForecastOutcome,
    ProfitForecastRun,
)

CUT = datetime(2026, 10, 9, 17, tzinfo=UTC)
DAY = timedelta(days=1)


def _payload(shop=1, first=2, second=3):
    features = {
        "day_age": 8,
        "review": False,
        "connected": True,
        "claim_live": False,
        "cost_source": "manual",
        "mature_orders": 62,
        "routing_reason": "signed_early",
        "event_times": {"delivered": CUT - DAY},
        "parameters": {"keep": "0.85"},
    }
    return {
        "run_id": uuid4(),
        "as_of_date": "2026-10-09",
        "cutoff_at": CUT,
        "model_version": "V15",
        "strategy": "age_half",
        "valuation_basis": "as_of",
        "cost_as_of": CUT,
        "manifest": {
            "source_sha256": "a" * 64,
            "model_sha256": "b" * 64,
            "code_version": "abcdef0",
            "cost_version": "p1",
            "fx_version": "fx1",
            "fit_cutoff_at": CUT - DAY,
            "source_watermarks": {"orders": CUT},
            "stress_rate": "0.05",
        },
        "orders": [
            {
                "order_pk": first,
                "shop_pk": shop,
                "stage": "SIGNED",
                "bucket": "unbilled",
                "signed_age": 1,
                "gmv_cny": 150,
                "cost_cny": 30,
                "fx_vnd_per_cny": 4000,
                "selected_model": "age_half",
                "candidates": {
                    "age_half": {"expected_cny": 70, "loss_probability": "0.2"},
                    "v14": {"expected_cny": 60, "loss_probability": "0.1"},
                },
                "features": features,
            },
            {
                "order_pk": second,
                "shop_pk": shop,
                "stage": "RETURN",
                "bucket": "processing",
                "signed_age": -1,
                "gmv_cny": 50,
                "cost_cny": 10,
                "fx_vnd_per_cny": 4000,
                "selected_model": "processing",
                "candidates": {
                    "processing": {"expected_cny": -10},
                    "v14": {"expected_cny": -10},
                },
                "features": {**features, "routing_reason": "booked", "event_times": {}},
            },
        ],
    }


@pytest.fixture
def batch(db_session):
    shop = ChannelAccount(
        platform="tiktok",
        shop_id="TEST_PF_SHOP",
        account_name="TEST_PF",
        region="VN",
        status="active",
    )
    db_session.add(shop)
    db_session.flush()
    orders = [
        SalesOrder(
            shop_pk=shop.id,
            order_id=f"TEST_PF_ORDER_{k}",
            currency="VND",
            status="DELIVERED",
            order_time=CUT - 9 * DAY,
        )
        for k in (1, 2)
    ]
    db_session.add_all(orders)
    db_session.flush()
    return Forecast.model_validate(_payload(shop.id, orders[0].id, orders[1].id))


def _seen(o, days, **values):
    return Observation.model_validate(
        dict(
            order_pk=o.order_pk,
            shop_pk=o.shop_pk,
            observed_at=CUT + days * DAY,
            evidence={
                "source": "test_snapshot",
                "source_sha256": "c" * 64,
                "available_at": CUT + days * DAY,
                "reason_codes": ["test_payment"],
            },
            **values,
        )
    )


def _sold(o, day=2, net=360000):
    return _seen(
        o,
        day,
        status="confirmed",
        outcome="sale",
        net_vnd=net,
        cost_cny=35,
        fx_vnd_per_cny=4500,
    )


def test_atomic_rerun_and_reprice(db_session, batch):
    first, second = batch.orders
    wrong = first.model_copy(update={"shop_pk": first.shop_pk + 1})
    with pytest.raises(ValueError, match="wrong shop"):
        save_forecast(db_session, batch.model_copy(update={"orders": (wrong, second)}))
    assert not list_runs(db_session)
    assert save_forecast(db_session, batch)
    assert not save_forecast(
        db_session, batch.model_copy(update={"orders": (second, first)})
    )
    with pytest.raises(ValueError, match="different data"):
        save_forecast(db_session, batch.model_copy(update={"cost_as_of": CUT - DAY}))
    new = batch.model_copy(
        update={
            "run_id": uuid4(),
            "cost_as_of": CUT + DAY,
            "valuation_basis": "restated",
        }
    )
    assert save_forecast(db_session, new)
    with pytest.raises(ValueError, match="valuation"):
        review_run(db_session, new.run_id, known_at=CUT)
    assert (
        len(order_history(db_session, first.order_pk, known_at=CUT)["forecasts"]) == 1
    )
    assert (
        len(
            list_runs(
                db_session,
                as_of_date=batch.as_of_date,
                shop_pk=first.shop_pk,
                order_pk=first.order_pk,
            )
        )
        == 2
    )
    assert not list_runs(db_session, shop_pk=first.shop_pk + 1)
    assert save_outcomes(db_session, [_sold(first)]) == 1
    for run in (batch, new):
        report = review_run(
            db_session, run.run_id, known_at=CUT + 2 * DAY, order_pk=first.order_pk
        )
        assert report["run"]["valuation_basis"] == run.valuation_basis
        assert report["totals"]["actual_cny"] == 45


def test_reconcile_partial_and_late_revisions(db_session, batch):
    save_forecast(db_session, batch)
    first, second = batch.orders
    events = [
        _seen(first, 1, status="provisional", net_vnd=10),
        _sold(first),
        _seen(
            second,
            3,
            status="confirmed",
            outcome="recovered",
            net_vnd=0,
            cost_cny=15,
            fx_vnd_per_cny=4000,
        ),
        _seen(first, 4, status="pending"),
        _sold(first, 5, 450000),
    ]
    assert save_outcomes(db_session, events) == 5
    assert save_outcomes(db_session, events) == 0

    def report(day):
        return review_run(
            db_session, batch.run_id, known_at=CUT + day * DAY, shop_pk=first.shop_pk
        )

    early = report(1)["totals"]
    assert early["status_counts"] == {"missing": 1, "provisional": 1}
    assert early["matched_actual_cny"] is early["expected_minus_actual_cny"] is None
    partial = report(2)
    t = partial["totals"]
    assert (t["expected_cny"], t["stress_cny"]) == (60, Decimal("52.5"))
    assert t["actual_cny"] is t["expected_minus_actual_cny"] is None
    assert t["confirmed_count"] == 1 and t["matched_actual_cny"] == 45
    assert (
        t["matched_expected_cny"] == 70 and t["matched_expected_minus_actual_cny"] == 25
    )
    assert t["matched_stress_minus_actual_cny"] == Decimal("17.5")
    assert t["matched_error_components_cny"] == {
        "original_basis": 10,
        "fx": 10,
        "cost": 5,
    }
    assert t["matched_candidate_gaps_cny"] == {"age_half": 25, "v14": 15}
    assert partial["orders"][0]["features"]["routing_reason"] == "signed_early"
    assert partial["orders"][0]["settlement"]["evidence"]["reason_codes"] == [
        "test_payment"
    ]
    full = report(3)
    assert (
        full["totals"]["actual_cny"] == 45
        and full["totals"]["expected_minus_actual_cny"] == 15
    )
    assert full["shops"][0]["stress_minus_actual_cny"] == Decimal("7.5")
    assert (
        full["orders"][1]["actual_cny"] == 0 and full["orders"][1]["stress_cny"] == -10
    )
    assert full["totals"]["risk_sample_count"] == 1 and full["totals"][
        "brier"
    ] == Decimal("0.04")
    assert full["totals"]["matched_candidate_gaps_cny"] == {"v14": 5}
    assert len(full["stages"]) == 2
    assert report(4)["totals"]["actual_cny"] is None
    assert report(5)["totals"]["expected_minus_actual_cny"] == -5
    assert report(3) == full
    history = order_history(db_session, first.order_pk, known_at=CUT + 4 * DAY)
    assert [s["status"] for s in history["observations"]] == [
        "provisional",
        "confirmed",
        "pending",
    ]
    assert history["forecasts"][0]["actual_cny"] is None
    with pytest.raises(LookupError):
        review_run(db_session, batch.run_id, known_at=CUT, shop_pk=first.shop_pk + 1)
    with pytest.raises(ValueError):
        review_run(db_session, batch.run_id, known_at=CUT - DAY)


def test_observation_conflict_rolls_back_whole_insert(db_session, batch):
    first, second = batch.orders
    save_forecast(db_session, batch)
    save_outcomes(db_session, [_sold(first)])
    with pytest.raises(ValueError, match="observation changed"):
        save_outcomes(db_session, [_sold(first, net=1), _sold(second)])
    loss = _seen(
        first,
        3,
        status="confirmed",
        outcome="full_loss",
        net_vnd=-4000,
        cost_cny=30,
        fx_vnd_per_cny=4000,
    )
    assert save_outcomes(db_session, [loss]) == 1
    t = review_run(db_session, batch.run_id, known_at=CUT + 3 * DAY)["totals"]
    assert t["confirmed_count"] == 1 and t["matched_actual_cny"] == -31
    assert t["brier"] == Decimal("0.64") and t["matched_loss_rate"] == 1


def test_database_prevents_historical_changes(db_session, batch):
    save_forecast(db_session, batch)
    first = batch.orders[0]
    save_outcomes(db_session, [_sold(first)])
    for stmt in (
        update(ProfitForecastRun)
        .where(ProfitForecastRun.run_id == batch.run_id)
        .values(strategy="v99"),
        delete(ProfitForecastOrder).where(ProfitForecastOrder.run_id == batch.run_id),
        update(ProfitForecastOutcome)
        .where(ProfitForecastOutcome.order_pk == first.order_pk)
        .values(cost_cny=7),
    ):
        with (
            pytest.raises(IntegrityError, match="append-only"),
            db_session.begin_nested(),
        ):
            db_session.execute(stmt)


def test_reject_future_leaks_and_unstructured_payloads():
    for patch in (
        {"cutoff_at": CUT + DAY},
        {"cost_as_of": CUT + DAY},
        {"raw_payload": {}},
    ):
        with pytest.raises(ValidationError):
            Forecast.model_validate({**_payload(), **patch})
    for patch in (
        {"event_times": {"refund": CUT}},
        {"claim_seen_at": CUT},
        {"address": "TEST"},
        {"lines": [{"line_pk": 1, "qty": 1, "unit_cost_cny": 99, "source": "test"}]},
    ):
        data = _payload()
        data["orders"][0]["features"].update(patch)
        with pytest.raises(ValidationError):
            Forecast.model_validate(data)
    data = _payload()
    data["orders"][1]["candidates"]["processing"]["loss_probability"] = 0
    with pytest.raises(ValidationError):
        Forecast.model_validate(data)
    first = Forecast.model_validate(_payload()).orders[0]
    with pytest.raises(ValidationError):
        _seen(first, 2, status="confirmed", net_vnd=0)
    with pytest.raises(ValidationError):
        _seen(
            first,
            2,
            status="confirmed",
            outcome="sale",
            net_vnd=-1,
            cost_cny=2,
            fx_vnd_per_cny=4000,
        )


def test_validate_cli_without_db(tmp_path, capsys):
    path = tmp_path / "batch.json"
    path.write_text(
        Forecast.model_validate(_payload()).model_dump_json(), encoding="utf8"
    )
    main(["validate", str(path)])
    result = json.loads(capsys.readouterr().out)
    assert result["order_count"] == 2
    assert Decimal(result["stress_cny"]) == Decimal("52.50")
    path.write_text('{"phone":"TEST_PRIVATE_VALUE"}', encoding="utf8")
    with pytest.raises(SystemExit):
        main(["validate", str(path)])
    assert "TEST_PRIVATE_VALUE" not in capsys.readouterr().err


def test_delivery_includes_later_refund(db_session, batch):
    first, second = batch.orders
    amended = second.model_copy(update={"signed_age": 2, "stage": "REFUND"})
    save_forecast(db_session, batch.model_copy(update={"orders": (first, amended)}))
    save_outcomes(db_session, [_sold(first)])
    result = review_run(db_session, batch.run_id, known_at=CUT + 2 * DAY)
    for t in (result["totals"], result["shops"][0]):
        assert t["signed"]["order_count"] == 2 and t["signed"]["actual_cny"] is None
        assert (
            t["signed_unbilled"]["order_count"] == 1
            and t["signed_unbilled"]["actual_cny"] == 45
        )
        assert t["signed"]["unbilled_full_loss_rate"] == Decimal("0.2")


def test_line_and_transaction_evidence(db_session, batch):
    first, second = batch.orders
    line = SalesOrderLine(
        order_pk=first.order_pk, external_line_id="TEST_PF_LINE", quantity=1
    )
    statement = SettlementStatement(
        external_statement_id="TEST_PF_STATEMENT", currency="VND"
    )
    db_session.add_all([line, statement])
    db_session.flush()
    data = batch.model_dump()
    data["orders"][1]["features"]["lines"] = [
        {"line_pk": line.id, "qty": 1, "unit_cost_cny": 10, "source": "manual"}
    ]
    with pytest.raises(ValueError, match="cost line"):
        save_forecast(db_session, Forecast.model_validate(data))
    data["orders"][1]["features"]["lines"] = []
    data["orders"][0]["features"]["lines"] = [
        {"line_pk": line.id, "qty": 1, "unit_cost_cny": 30, "source": "manual"}
    ]
    assert save_forecast(db_session, Forecast.model_validate(data))
    tx = SettlementTransaction(
        settlement_statement_id=statement.id,
        external_transaction_id="TEST_PF_TX",
        sales_order_line_id=line.id,
    )
    db_session.add(tx)
    db_session.flush()
    for code, value in (("SETTLEMENT", 360000), ("REFUND", -1000)):
        db_session.add(
            SettlementComponent(
                transaction_id=tx.id, component_code=code, amount=value, currency="VND"
            )
        )
    db_session.flush()

    def settled(o, net=360000):
        kwargs = _sold(o, net=net).model_dump()
        kwargs["evidence"].update(source="erp_settlement", transaction_pks=[tx.id])
        return Observation.model_validate(kwargs)

    with pytest.raises(ValueError, match="wrong order"):
        save_outcomes(db_session, [settled(second)])
    with pytest.raises(ValueError, match="does not reconcile"):
        save_outcomes(db_session, [settled(first, 359000)])
    assert save_outcomes(db_session, [settled(first)]) == 1
    assert save_outcomes(db_session, [settled(first)]) == 0
    assert (
        review_run(db_session, batch.run_id, known_at=CUT + 2 * DAY)["totals"][
            "matched_actual_cny"
        ]
        == 45
    )


def test_late_signal_distinct_from_future_event(db_session, batch):
    first = batch.orders[0]
    signal = {"code": "claim", "happened_at": CUT - DAY, "first_seen_at": CUT}
    payload = batch.model_dump()
    payload["orders"][0]["features"]["signals"] = [signal]
    with pytest.raises(ValidationError):
        Forecast.model_validate(payload)
    data = _sold(first).model_dump()
    data["evidence"]["signals"] = [
        signal,
        {**signal, "code": "refund", "happened_at": CUT},
    ]
    save_forecast(db_session, batch)
    save_outcomes(db_session, [Observation.model_validate(data)])
    report = review_run(db_session, batch.run_id, known_at=CUT + 2 * DAY)
    assert [s["code"] for s in report["orders"][0]["late_signals"]] == ["claim"]
    group = report["signed_unbilled_groups"][0]
    assert (
        group["matched_late_signal_orders"] == 1
        and group["matched_order_mae_cny"] == 25
    )
    assert group["signed_age"] == 1 and group["connected"] and not group["claim_live"]
    data["evidence"]["signals"] = [{**signal, "first_seen_at": CUT + 3 * DAY}]
    with pytest.raises(ValidationError):
        Observation.model_validate(data)
