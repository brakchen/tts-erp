"""V16 影子口径、越南日界与排队预测用例。"""


from __future__ import annotations


import json
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

import pytest
from sqlalchemy import select

from tests.analytics.test_forecast_settlement import _tx
from tts_erp_v2.analytics.forecast_audit.review import review_run
from tts_erp_v2.analytics.forecast_audit.settlement import sync_outcomes
from tts_erp_v2.db.models.commerce import (
    SalesOrderLine,
)
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun


from tests.analytics._forecast_daily_support import CUT, HOUR, _add, _model


def test_delivery_day_fifteen_uses_live_risk_and_recent_receipts(db_session, setup):
    from tts_erp_v2.analytics.outstanding_profit import read_snapshot
    from tts_erp_v2.db.models.fulfillment import Shipment, TrackingEvent

    shop, publish, order = setup
    o = order("D15", order_time=CUT - 23 * 24 * HOUR)
    shipment = _add(
        db_session,
        Shipment(
            order_pk=o.id,
            external_package_id="TEST_PF_PACKAGE",
            synced_at=CUT - 20 * 24 * HOUR,
        ),
    )
    for action, seen in ((50101, CUT - 16 * 24 * HOUR), (80101, CUT)):
        _add(
            db_session,
            TrackingEvent(
                shipment_id=shipment.id,
                external_event_key=f"TEST_EVT_{action}",
                action_code=action,
                event_at=seen - HOUR,
                synced_at=seen,
            ),
        )
    result = publish()
    row = review_run(db_session, UUID(result["run_id"]), known_at=CUT)["orders"][0]
    assert row["signed_age"] == 15 and row["stage"] == "SIGNED"
    assert row["features"]["action_codes"] == [50101]
    assert row["loss_probability"] == Decimal("0.05")
    assert row["expected_cny"] == Decimal("45.75")
    response = read_snapshot(
        db_session,
        [{"shop_pk": shop.id, "shop_alias": "TEST_STORE", "account_name": None}],
        as_of_date=None,
        run_id=None,
        known_at=CUT + HOUR,
    )
    assert response["run"]["runId"] == result["run_id"]
    assert response["totals"]["expectedContributionCny"] == "45.75"
    assert response["totals"]["v14ContributionCny"] == "32.50"
    assert response["totals"]["stressContributionCny"] == "40.75"
    assert response["totals"]["actualContributionCny"] is None


def test_v16_keeps_the_official_population_and_uses_only_normal_receipt_delta(
    db_session, setup, monkeypatch
):
    from tts_erp_v2.analytics.forecast_audit import shadow
    from tts_erp_v2.analytics.forecast_audit.receipt import Receipt, Receipts
    from tts_erp_v2.analytics.outstanding_profit import read_snapshot

    shop, publish, order = setup
    before = order("shadow_early")
    signed = order(
        "shadow_signed", delivered_at=CUT - HOUR, order_time=CUT - 20 * 24 * HOUR
    )
    delayed = order(
        "shadow_old", delivered_at=CUT - 16 * 24 * HOUR, order_time=CUT - 21 * 24 * HOUR
    )
    pending = order("shadow_processing", delivered_at=CUT - HOUR)
    _tx(db_session, pending, CUT - HOUR, 180000, status="PROCESSING")
    official = UUID(publish()["run_id"])
    initial = review_run(db_session, official, known_at=CUT)
    product = db_session.scalar(
        select(SalesOrderLine.spu_pk).where(SalesOrderLine.order_pk == signed.id)
    )
    # A new order and a payment after the close must not change the frozen population.
    order("shadow_new", order_time=CUT + HOUR)
    _tx(db_session, signed, CUT + HOUR, 320000)
    calls = []

    def fit(session, shops, cutoff, ids):
        calls.append((shops, cutoff, ids))
        return Receipts(
            "1" * 64,
            {
                (shop.id, signed.id): Receipt(
                    fresh=True,
                    fee_rate=Decimal("0.30"),
                    merchant_vnd=Decimal(420000),
                    sale_vnd=Decimal(400000),
                    rate=Decimal("0.68"),
                    shop_n=45,
                    spu_n=12,
                    spu_pk=product,
                    last_paid_at=CUT - HOUR,
                    fee_on=CUT.date(),
                    fee_available_at=CUT - HOUR,
                )
            },
        )

    monkeypatch.setattr(shadow, "fit_receipts", fit)
    other = shadow.run_shadow(db_session, official, backfill=False)
    assert other.inserted and other.order_count == 4
    assert not shadow.run_shadow(db_session, official).inserted
    assert calls == [([shop.id], CUT, [signed.id])]
    assert review_run(db_session, official, known_at=CUT) == initial
    run = db_session.get(ProfitForecastRun, other.run_id)
    assert (
        set(run.manifest["data_flags"]) & {"production_daily", "shadow_backfill"}
        == set()
    )
    assert f"baseline:{official}" in run.manifest["data_flags"]
    baseline = {r["order_pk"]: r for r in initial["orders"]}
    result = {
        r["order_pk"]: r
        for r in review_run(db_session, other.run_id, known_at=CUT)["orders"]
    }
    assert baseline.keys() == result.keys()
    for pk in result:
        for key in (
            "gmv_cny",
            "cost_cny",
            "fx_vnd_per_cny",
            "loss_probability",
            "bucket",
            "signed_age",
            "stage",
        ):
            assert result[pk][key] == baseline[pk][key]
    for item in (before, delayed, pending):
        for key in ("expected_cny", "stress_cny"):
            assert result[item.id][key] == baseline[item.id][key]
    assert result[delayed.id]["signed_age"] == 15
    assert result[delayed.id]["features"]["routing_reason"] == "v15_signed_tail"
    r = result[signed.id]
    # V15 normal 75, fee 70, product 71.4, residual loss probability 5%.
    assert r["expected_cny"] == Decimal("36.915")
    assert r["stress_cny"] == Decimal("31.915")
    assert r["features"]["routing_reason"] == "v16_both"
    assert Decimal(r["features"]["parameters"]["v16_spu_n"]) == 12
    response = read_snapshot(
        db_session,
        [{"shop_pk": shop.id, "shop_alias": "TEST_SHADOW", "account_name": None}],
        as_of_date=None,
        run_id=None,
        known_at=CUT + 2 * HOUR,
    )
    assert [item["runId"] for item in response["runs"]] == [str(official)]
    assert sync_outcomes(db_session, observed_at=CUT + 2 * HOUR) == 4
    for key in (official, other.run_id):
        assert (
            review_run(db_session, key, known_at=CUT + 3 * HOUR)["totals"][
                "matched_actual_cny"
            ]
            == 45
        )


def test_shadow_missing_or_stale_receipt_and_single_leg_fallback(db_session, setup):
    from tts_erp_v2.analytics.forecast_audit.receipt import Receipt
    from tts_erp_v2.analytics.forecast_audit.shadow import _frozen, predict, run_shadow
    from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Order

    _, publish, order = setup
    signed = order("fallback", delivered_at=CUT - HOUR)
    key = UUID(publish()["run_id"])
    base = _frozen(db_session.get(Order, (key, signed.id)))
    for receipt in [
        Receipt(fresh=True),
        Receipt(fresh=False, fee_rate=Decimal("0.30")),
    ]:
        result = predict(base, receipt)
        assert result.candidates["fresh_guard"] == base.candidates[base.selected_model]
    half = predict(base, Receipt(fresh=True, fee_rate=Decimal("0.30")))
    assert half.candidates["fresh_guard"].expected_cny == Decimal("38.625")
    assert half.features.routing_reason == "v16_fee_half"
    # With no raw history the shadow still archives every order and the cause.
    other = run_shadow(db_session, key)
    assert (
        "shadow_backfill"
        in db_session.get(ProfitForecastRun, other.run_id).manifest["data_flags"]
    )
    assert db_session.get(Order, (other.run_id, signed.id)).expected_cny == 41
    with pytest.raises(ValueError, match="official V15"):
        run_shadow(db_session, other.run_id)


def test_shadow_archives_empty_shop(db_session, setup):
    from tts_erp_v2.analytics.forecast_audit.shadow import run_shadow

    shop, publish, _ = setup
    official = UUID(publish()["run_id"])
    result = run_shadow(db_session, official)
    assert result.order_count == 0 and result.inserted
    assert db_session.get(ProfitForecastRun, result.run_id).manifest["shop_pks"] == [
        shop.id
    ]


def test_vietnam_rollover_retry_and_batch_precedence(
    db_session, setup, monkeypatch, caplog
):
    from tts_erp_v2.analytics.forecast_audit.freshness import source_status
    from tts_erp_v2.analytics.forecast_audit.operating import latest_batch
    from tts_erp_v2.sync_worker.forecast_schedule import JOB, due

    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_PATH", "TEST_model")
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_SHA256", "1" * 64)
    monkeypatch.setenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "1")
    shop, publish, order = setup
    order("before", order_time=CUT - HOUR)
    prior = publish(intraday=True, now=CUT - HOUR / 4)
    order("after", order_time=CUT + timedelta(minutes=1))
    assert not due(db_session, CUT + timedelta(minutes=4))
    assert str(db_session.scalar(latest_batch(CUT))) == prior["run_id"]
    assert (
        source_status(db_session, shop.id, CUT, None, None)["basis"]
        == "previous_intraday"
    )
    assert db_session.scalar(latest_batch(CUT + 24 * HOUR)) is None
    # A previous tick finishing after midnight cannot suppress the new slot.
    _add(
        db_session,
        SyncJob(
            job_name=JOB,
            started_at=CUT - HOUR / 4,
            finished_at=CUT + timedelta(minutes=6),
            status="succeeded",
            extra={"forecast_enabled": True},
        ),
    )
    start = CUT + timedelta(minutes=5)
    assert due(db_session, start)
    assert "missing completed hours" not in caplog.text
    close = publish(now=start)
    assert str(db_session.scalar(latest_batch(start))) == close["run_id"]
    assert source_status(db_session, shop.id, start, None, None)["basis"] == "daily"
    _add(
        db_session,
        SyncJob(
            job_name=JOB,
            started_at=start,
            finished_at=start + timedelta(minutes=1),
            status="succeeded",
            extra={"forecast_enabled": True},
        ),
    )
    retry = start + timedelta(minutes=5)
    assert due(db_session, retry)
    new = publish(intraday=True, now=retry)
    assert new["order_count"] == 2
    assert not due(db_session, retry + timedelta(minutes=5))
    assert str(db_session.scalar(latest_batch(retry))) == new["run_id"]
    assert due(db_session, CUT + HOUR)
    assert due(db_session, CUT + 2 * HOUR)
    assert "missing completed hours" in caplog.text
    assert "2099-10-10T01+07:00" in caplog.text
    assert not publish(intraday=True, now=retry + timedelta(minutes=20))["inserted"]


def test_queued_forecast_actual_vietnam_dates_and_cutoffs(
    db_session, setup, monkeypatch, tmp_path
):
    from sqlalchemy.orm import sessionmaker

    from tts_erp_v2.jobs import profit_forecast, runner
    from tts_erp_v2.sync_worker import forecast_schedule, queue, scheduler

    class Clock(datetime):
        at = CUT + timedelta(minutes=5)

        @classmethod
        def now(cls, tz):
            return cls.at.astimezone(tz)

    shop, _, order = setup
    order("before", order_time=CUT - HOUR)
    order("after", order_time=CUT + timedelta(minutes=1))
    path = tmp_path / "queued.json"
    path.write_text(json.dumps(_model(shop.id)), encoding="utf8")
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_PATH", str(path))
    monkeypatch.setenv(
        "TTS_ERP_FORECAST_MODEL_SHA256", sha256(path.read_bytes()).hexdigest()
    )
    monkeypatch.setenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "1")
    monkeypatch.setenv("TTS_ERP_FORECAST_V16_ENABLED", "0")
    for mod in (scheduler, profit_forecast, runner):
        monkeypatch.setattr(mod, "datetime", Clock)
    db_session.commit()
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    monkeypatch.setattr(
        queue.subprocess,
        "run",
        lambda cmd, check: queue.execute(factory, int(cmd[-1]), cmd[-2]),
    )
    monkeypatch.setattr(
        scheduler, "_run_scheduled_job_child", lambda *a: pytest.fail("queue bypassed")
    )
    name = forecast_schedule.JOB

    def fire():
        scheduler._make_executor(queue.JOBS[name], factory)()
        queue.dispatch(factory, name)

    fire()
    Clock.at += timedelta(minutes=5)
    fire()
    Clock.at = CUT + HOUR + timedelta(minutes=2)
    fire()
    with factory() as s:
        audits = s.scalars(
            select(SyncJob).where(SyncJob.job_name == name).order_by(SyncJob.id)
        ).all()
        assert len(audits) == 2
        assert len({a.extra["queue_run_id"] for a in audits}) == 2
        assert audits[0].extra["run_id"] == audits[1].extra["run_id"]
        ids = [
            audits[0].extra["run_id"],
            *(a.extra["intraday"]["run_id"] for a in audits),
        ]
        assert len(set(ids)) == 3
        for index, key in enumerate(ids):
            run = s.get(ProfitForecastRun, UUID(key))
            assert run.model_version == "stage-eb-v15" and run.strategy == "age_half"
            assert run.valuation_basis == "as_of"
            assert run.as_of_date.isoformat() == (
                "2099-10-09" if index == 0 else "2099-10-10"
            )
            assert run.cutoff_at == [CUT, CUT + timedelta(minutes=5), Clock.at][index]
            assert (
                "production_daily" if index == 0 else "production_intraday"
            ) in run.manifest["data_flags"]
