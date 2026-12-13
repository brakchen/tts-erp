"""Exercise the reporting views through the append-only forecast API."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.analytics.test_forecast_audit import CUT, DAY, _payload, _seen, _sold
from tts_erp_v2.analytics.forecast_audit.records import Forecast
from tts_erp_v2.analytics.forecast_audit.repository import save_forecast, save_outcomes
from tts_erp_v2.analytics.forecast_audit.review import review_run
from tts_erp_v2.db.models import ChannelAccount, SalesOrder

_CLOSE = datetime(2022, 10, 9, 17, tzinfo=UTC)
_DAY = (_CLOSE - CUT).days  # Relative to the audit test's settlement helpers.
_DAILY = text("SELECT * FROM reporting.profit_forecast_comparison_daily")
_SUMMARY = text("SELECT * FROM reporting.profit_forecast_comparison_summary")


def _forecasts(
    db_session: Session, key: str, *, backfill: bool = False
) -> tuple[Forecast, Forecast]:
    shop = ChannelAccount(
        platform="tiktok",
        shop_id=f"TEST_PF_COMPARE_{key}",
        account_name=f"TEST_PF_COMPARE_{key}",
        region="VN",
        status="active",
    )
    db_session.add(shop)
    db_session.flush()
    orders = [
        SalesOrder(
            shop_pk=shop.id,
            order_id=f"TEST_PF_COMPARE_{key}_{i}",
            currency="VND",
            status="DELIVERED",
            order_time=_CLOSE - 21 * DAY,
        )
        for i in range(4)
    ]
    db_session.add_all(orders)
    db_session.flush()
    data = _payload(shop.id, orders[0].id, orders[2].id)
    data.update(
        model_version="stage-eb-v15",
        cutoff_at=_CLOSE,
        cost_as_of=_CLOSE,
        as_of_date=_CLOSE.date(),
    )
    data["manifest"].update(
        fit_cutoff_at=_CLOSE - DAY,
        source_watermarks={"orders": _CLOSE},
        data_flags=["production_daily"],
        shop_pks=[shop.id],
    )
    signed, processing = data["orders"]
    for order in data["orders"]:
        order["features"].update(day_age=20, event_times={})
        order["signed_age"] = 14
    data["orders"] = [
        signed,
        dict(signed, order_pk=orders[1].id, stage="REFUND", signed_age=0),
        processing,
        dict(processing, order_pk=orders[3].id, signed_age=-1),
    ]
    baseline = Forecast.model_validate(data)
    data.update(run_id=uuid4(), model_version="stage-eb-v16", strategy="fresh_guard")
    data["manifest"]["data_flags"] = ["shadow_v16", f"baseline:{baseline.run_id}"]
    if backfill:
        data["manifest"]["data_flags"].append("shadow_backfill")
    signed["selected_model"] = "fresh_guard"
    signed["candidates"]["fresh_guard"] = {
        "expected_cny": 40,
        "loss_probability": "0.2",
    }
    return baseline, Forecast.model_validate(data)


def _pair(db_session: Session, *, key: str = "A") -> tuple[Forecast, Forecast]:
    baseline, shadow = _forecasts(db_session, key)
    assert save_forecast(db_session, baseline)
    assert save_forecast(db_session, shadow)
    return baseline, shadow


def test_frozen_scopes_partial_confirmation_reopening_and_revision(db_session: Session):
    baseline, shadow = _pair(db_session)
    first, refund, processing, unsigned = baseline.orders

    def daily():
        rows = db_session.execute(_DAILY).mappings().all()
        assert len(rows) == 4
        for row in rows:
            assert row["as_of_date"] == baseline.as_of_date
            assert row["baseline_run_id"] == baseline.run_id
            assert row["shadow_run_id"] == shadow.run_id
            assert row["shop_pk"] == first.shop_pk
            assert "order_pk" not in row
        return {row["scope"]: row for row in rows}

    save_outcomes(
        db_session,
        [
            _sold(first, _DAY - 1),
            _seen(refund, _DAY + 1, status="provisional", net_vnd=1000),
            _sold(unsigned, 36500),  # A future observation is not yet available.
        ],
    )
    rows = daily()
    assert {key: row["order_count"] for key, row in rows.items()} == {
        "whole": 4,
        "signed_all": 3,
        "signed_unbilled": 2,
        "signed_d14": 1,
    }
    for row in rows.values():
        assert not row["complete"] and row["confirmed_count"] == 0
        assert row["matched_actual_cny"] is row["actual_cny"] is None
        assert row["matched_v15_expected_cny"] is row["matched_v16_bias_cny"] is None

    save_outcomes(db_session, [_sold(first, _DAY)])
    rows = daily()
    assert rows["signed_d14"]["complete"]
    partial = rows["signed_all"]
    assert not partial["complete"] and partial["confirmed_count"] == 1
    assert (
        partial["actual_cny"]
        is partial["v15_bias_cny"]
        is partial["v16_abs_error_cny"]
        is None
    )
    assert partial["matched_actual_cny"] == 45
    assert partial["matched_v15_bias_cny"] == 25
    assert partial["matched_v16_bias_cny"] == -5
    assert partial["matched_v16_abs_error_cny"] == 5
    assert partial["matched_v16_stress_bias_cny"] == Decimal("-12.5")

    save_outcomes(
        db_session,
        [
            _seen(
                refund,
                _DAY + 2,
                status="confirmed",
                outcome="full_loss",
                net_vnd=-4000,
                cost_cny=30,
                fx_vnd_per_cny=4000,
            ),
            _seen(
                processing,
                _DAY + 2,
                status="confirmed",
                outcome="recovered",
                net_vnd=0,
                cost_cny=15,
                fx_vnd_per_cny=4000,
            ),
        ],
    )
    rows = daily()
    assert not rows["whole"]["complete"]
    complete = rows["signed_all"]
    assert complete["complete"] and complete["actual_cny"] == 14
    for model, run in (("v15", baseline), ("v16", shadow)):
        audit = review_run(db_session, run.run_id, known_at=_CLOSE + 2 * DAY)
        signed = audit["totals"]["signed"]
        for metric in ("expected_cny", "stress_cny"):
            assert complete[f"{model}_{metric}"] == signed[metric]
        assert complete[f"{model}_bias_cny"] == signed["expected_minus_actual_cny"]
        assert complete[f"{model}_stress_bias_cny"] == signed["stress_minus_actual_cny"]

    save_outcomes(db_session, [_seen(first, _DAY + 3, status="pending")])
    reopened = daily()
    assert reopened["signed_d14"]["actual_cny"] is None
    assert reopened["signed_all"]["matched_actual_cny"] == -31
    assert all(row.complete_shop_days == 0 for row in db_session.execute(_SUMMARY))
    save_outcomes(db_session, [_sold(first, _DAY + 4, net=450000)])
    assert daily()["signed_all"]["actual_cny"] == 34


def test_summary_scores_only_complete_nonempty_shop_days(db_session: Session):
    # D14 actuals +45, -25, +75, +55. Compare shop-day totals before pooling.
    for key, net in (("A", 360000), ("B", None), ("C", 495000), ("D", 405000)):
        baseline, _ = _pair(db_session, key=key)
        first = baseline.orders[0]
        observation = (
            _sold(first, _DAY + 1, net)
            if net is not None
            else _seen(
                first,
                _DAY + 1,
                status="confirmed",
                outcome="full_loss",
                net_vnd=0,
                cost_cny=25,
                fx_vnd_per_cny=4000,
            )
        )
        save_outcomes(db_session, [observation])
    pending, _ = _pair(db_session, key="E")
    empty, empty_shadow = _forecasts(db_session, "F")
    for run in (empty, empty_shadow):
        save_forecast(db_session, run.model_copy(update={"orders": ()}))

    d14 = {
        row.shop_pk: row
        for row in db_session.execute(_SUMMARY)
        if row.scope == "signed_d14"
    }
    assert len(d14) == 7
    assert d14[empty.orders[0].shop_pk].empty_shop_days == 1
    assert d14[pending.orders[0].shop_pk].v15_wape_pct is None
    total = d14[None]
    assert total.complete_shop_days == 4 and total.incomplete_shop_days == 1
    assert total.empty_shop_days == 1
    assert (total.v15_wape_pct, total.v16_wape_pct) == (70, 60)
    assert (total.v15_mae_cny, total.v16_mae_cny) == (35, 30)
    assert (total.v15_bias_cny, total.v16_bias_cny) == (Decimal("32.5"), Decimal("2.5"))
    assert (total.v15_win_shop_days, total.v16_win_shop_days, total.tie_shop_days) == (
        1,
        2,
        1,
    )
    assert (total.v15_stress_coverage_pct, total.v16_stress_coverage_pct) == (25, 75)

    save_outcomes(
        db_session,
        [
            _seen(
                pending.orders[0],
                _DAY + 1,
                status="confirmed",
                outcome="recovered",
                net_vnd=0,
                cost_cny=15,
                fx_vnd_per_cny=4000,
            )
        ],
    )
    zero = next(
        row
        for row in db_session.execute(_SUMMARY)
        if row.scope == "signed_d14" and row.shop_pk == pending.orders[0].shop_pk
    )
    assert zero.complete_shop_days == 1 and zero.v16_mae_cny == 40
    assert zero.v15_wape_pct is zero.v16_wape_pct is None


def test_reject_unlinked_restated_or_misaligned_shadow(db_session: Session):
    baseline, shadow = _forecasts(db_session, "A")
    save_forecast(db_session, baseline)
    wrong_link = shadow.manifest.model_copy(
        update={"data_flags": ("shadow_v16", f"baseline:{uuid4()}")}
    )
    first, *rest = shadow.orders
    for patch in (
        {"manifest": wrong_link},
        {"strategy": "TEST_OFFLINE"},
        {"model_version": "TEST_V16"},
        {"valuation_basis": "restated"},
        {"orders": tuple(rest)},
        {"orders": (first.model_copy(update={"signed_age": 13}), *rest)},
    ):
        save_forecast(
            db_session, shadow.model_copy(update={"run_id": uuid4(), **patch})
        )
    assert not db_session.execute(_DAILY).all()
    assert not db_session.execute(_SUMMARY).all()
    save_forecast(db_session, shadow)
    assert len(db_session.execute(_DAILY).all()) == 4


def test_same_order_compares_only_with_outcomes_since_each_close(db_session: Session):
    baseline, shadow = _pair(db_session)
    tomorrow = {
        "as_of_date": baseline.as_of_date + DAY,
        "cutoff_at": _CLOSE + DAY,
        "cost_as_of": _CLOSE + DAY,
    }
    next_id = uuid4()
    linked = shadow.manifest.model_copy(
        update={"data_flags": ("shadow_v16", f"baseline:{next_id}")}
    )
    save_forecast(
        db_session, baseline.model_copy(update={**tomorrow, "run_id": next_id})
    )
    save_forecast(
        db_session,
        shadow.model_copy(update={**tomorrow, "run_id": uuid4(), "manifest": linked}),
    )
    first = baseline.orders[0]
    save_outcomes(db_session, [_sold(first, _DAY)])

    def actuals():
        return {
            row.baseline_run_id: row.actual_cny
            for row in db_session.execute(_DAILY)
            if row.scope == "signed_d14"
        }

    assert actuals() == {baseline.run_id: 45, next_id: None}
    save_outcomes(db_session, [_sold(first, _DAY + 2, net=450000)])
    assert actuals() == {baseline.run_id: 65, next_id: 65}


def test_backfill_reconciles_daily_but_never_scores_prospectively(db_session: Session):
    replay, shadow = _forecasts(db_session, "REPLAY", backfill=True)
    save_forecast(db_session, replay)
    save_forecast(db_session, shadow)
    for run in _forecasts(db_session, "EMPTY", backfill=True):
        save_forecast(db_session, run.model_copy(update={"orders": ()}))
    save_outcomes(db_session, [_sold(replay.orders[0], _DAY + 1, net=450000)])
    day = next(
        row
        for row in db_session.execute(_DAILY)
        if row.scope == "signed_d14" and row.baseline_run_id == replay.run_id
    )
    assert day.is_backfill and day.complete and day.actual_cny == 65
    assert day.order_count == day.confirmed_count == 1
    assert (day.v15_bias_cny, day.v16_bias_cny) == (5, -25)

    # This includes a fully confirmed D14, partial signed orders and empty scopes.
    for row in db_session.execute(_SUMMARY):
        assert row.backfill_shop_days == (2 if row.shop_pk is None else 1)
        assert (
            row.complete_shop_days
            == row.incomplete_shop_days
            == row.empty_shop_days
            == 0
        )
        assert row.v15_win_shop_days == row.v16_win_shop_days == row.tie_shop_days == 0
        assert row.v15_mae_cny is row.v16_mae_cny is row.v15_stress_coverage_pct is None

    live, _ = _pair(db_session, key="LIVE")
    save_outcomes(db_session, [_sold(live.orders[0], _DAY + 1, net=337500)])
    total = next(
        row
        for row in db_session.execute(_SUMMARY)
        if row.scope == "signed_d14" and row.shop_pk is None
    )
    assert total.complete_shop_days == 1 and total.backfill_shop_days == 2
    assert total.v15_win_shop_days == 0 and total.v16_win_shop_days == 1
    assert (total.v15_wape_pct, total.v16_wape_pct) == (75, 0)
    assert (total.v15_mae_cny, total.v16_mae_cny) == (30, 0)
    assert (total.v15_bias_cny, total.v16_bias_cny) == (30, 0)
    assert (total.v15_stress_coverage_pct, total.v16_stress_coverage_pct) == (0, 100)
