"""Forecast clock, queue ownership and audit linkage on PostgreSQL."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.jobs import profit_forecast as job
from tts_erp_v2.sync_worker import queue, scheduler

pytestmark = [pytest.mark.domain_sync, pytest.mark.layer_integration]
MIDNIGHT = datetime(2099, 10, 9, 17, tzinfo=UTC)
NAME = job.JOB_NAME


class Clock(datetime):
    at = MIDNIGHT

    @classmethod
    def now(cls, tz):
        return cls.at.astimezone(tz)


@pytest.fixture
def worker(db_session, monkeypatch):
    from tts_erp_v2.jobs import runner

    baseline = db_session.scalar(
        text("select coalesce(max(id), 0) from integration.sync_runs")
    )
    factory = sessionmaker(
        bind=db_session.connection(),
        join_transaction_mode="create_savepoint",
        info={"baseline": baseline},
    )
    monkeypatch.setattr(Clock, "at", MIDNIGHT + timedelta(minutes=5))
    for mod in (scheduler, job, runner):
        monkeypatch.setattr(mod, "datetime", Clock)
    monkeypatch.delenv("TTS_ERP_FORECAST_MODEL_PATH", raising=False)
    monkeypatch.delenv("TTS_ERP_FORECAST_MODEL_SHA256", raising=False)
    monkeypatch.setenv("TTS_ERP_FORECAST_V16_ENABLED", "0")
    monkeypatch.setattr(job, "sync_outcomes", lambda *a, **kw: 0)
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda *a: True)
    monkeypatch.setattr(
        queue.subprocess,
        "run",
        lambda cmd, check: queue.execute(factory, int(cmd[-1]), cmd[-2]),
    )
    monkeypatch.setattr(
        scheduler, "_run_scheduled_job_child", lambda *a: pytest.fail("bypassed queue")
    )
    return factory


def tick(factory):
    # Rebuild the callback as after a scheduler restart.
    scheduler._make_executor(queue.JOBS[NAME], factory)()


def runs(factory):
    with factory() as s:
        return s.execute(
            text(
                "select id,queued_at,status,targets,successes,failures from integration.sync_runs where job_name=:name and id>:baseline order by id"
            ),
            {"name": NAME, "baseline": s.info["baseline"]},
        ).all()


def audit(factory, rid):
    with factory() as s:
        return s.scalars(
            select(SyncJob).where(
                SyncJob.job_name == NAME,
                SyncJob.extra["queue_run_id"].as_string() == str(rid),
            )
        ).one()


def test_midnight_restart_duplicate_and_no_model(worker, monkeypatch):
    calls = []
    monkeypatch.setattr(
        job,
        "sync_outcomes",
        lambda session, observed_at: calls.append(observed_at) or 0,
    )
    Clock.at = MIDNIGHT + timedelta(minutes=4)
    tick(worker)
    assert not runs(worker)
    Clock.at += timedelta(minutes=1)
    tick(worker)
    tick(worker)
    (row,) = runs(worker)
    assert row.queued_at == Clock.at and row.targets == ["system"]
    queue.dispatch(worker, NAME)
    tick(worker)
    (done,) = runs(worker)
    assert (done.status, done.successes, done.failures) == ("succeeded", 1, 0)
    record = audit(worker, done.id)
    assert record.extra["queue_attempt"] == 1 and record.extra["run_id"] is None
    assert record.extra["expected_slot"] == "2099-10-10T00:05:00+07:00"
    assert calls == [Clock.at]


@pytest.mark.parametrize("minute", [59, 23 * 60 + 59])
def test_delayed_claim_never_publishes_later_evidence(worker, monkeypatch, minute):
    Clock.at = MIDNIGHT + timedelta(minutes=minute)
    tick(worker)
    Clock.at += timedelta(minutes=6)
    monkeypatch.setattr(job, "sync_outcomes", lambda *a, **kw: pytest.fail("late work"))
    queue.dispatch(worker, NAME)
    (row,) = runs(worker)
    assert (row.status, row.successes, row.failures) == ("skipped", 0, 0)
    assert audit(worker, row.id).extra["skip_reason"] == "slot_expired"
    tick(worker)
    assert runs(worker)[-1].status == "queued"


def test_completed_after_submission(worker, monkeypatch):
    tick(worker)
    with worker.begin() as s:
        s.add(
            SyncJob(
                job_name=NAME,
                started_at=Clock.at,
                status="succeeded",
                extra={"forecast_enabled": False},
            )
        )
    monkeypatch.setattr(job, "sync_outcomes", lambda *a, **kw: pytest.fail("duplicate"))
    queue.dispatch(worker, NAME)
    (row,) = runs(worker)
    assert (
        row.status == "skipped"
        and audit(worker, row.id).extra["skip_reason"] == "already_complete"
    )


def test_daily_only_and_stage_failure_releases_next_tick(worker, monkeypatch):
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_PATH", "TEST_model")
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_SHA256", "a" * 64)
    monkeypatch.setenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "0")
    calls = []

    def daily(session, now, path, digest, *, intraday=False):
        assert not intraday
        calls.append(now)
        return {
            "run_id": str(UUID(int=42)),
            "as_of_date": "2099-10-09",
            "inserted": True,
            "order_count": 2,
        }

    def fail(*args, **kwargs):
        raise RuntimeError("TEST_private")

    monkeypatch.setattr(job, "_forecast", daily)
    monkeypatch.setattr(job, "sync_outcomes", fail)
    tick(worker)
    queue.dispatch(worker, NAME)
    (row,) = runs(worker)
    assert row.status == "failed"
    record = audit(worker, row.id)
    assert (
        record.extra["run_id"] == str(UUID(int=42))
        and record.extra["queue_run_id"] == row.id
    )
    assert record.extra["failed_stages"] == ["settlement"]
    assert len(calls) == 1 and "TEST_private" not in record.error_message
    tick(worker)
    assert runs(worker)[-1].status == "queued"


@pytest.mark.parametrize(
    "result",
    [
        {},
        {"forecast_enabled": True},
        {
            "forecast_enabled": True,
            "inserted": True,
            "order_count": 2,
            "outcomes_inserted": 0,
            "as_of_date": "2099-10-10",
            "run_id": str(UUID(int=10)),
            "expected_slot": "2099-10-10T00:05:00+07:00",
        },
        {
            "forecast_enabled": False,
            "inserted": False,
            "order_count": False,
            "outcomes_inserted": 0,
            "as_of_date": None,
            "run_id": None,
        },
        {"status": "skipped"},
        {"forecast_enabled": False, "outcomes_inserted": True},
    ],
)
def test_unknown_forecast_result(result):
    assert queue._system_status(NAME, result) == "needs_review"


def test_rollover_during_settlement_cannot_backdate_intraday(worker, monkeypatch):
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_PATH", "TEST_model")
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_SHA256", "a" * 64)
    monkeypatch.setenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "1")

    def settle(*args, **kwargs):
        Clock.at += timedelta(hours=1)
        return 0

    def publish(*args, intraday=False):
        if intraday:
            pytest.fail("backdated snapshot")
        return {
            "run_id": str(UUID(int=1)),
            "as_of_date": "2099-10-09",
            "inserted": True,
            "order_count": 1,
        }

    monkeypatch.setattr(job, "sync_outcomes", settle)
    monkeypatch.setattr(job, "_forecast", publish)
    tick(worker)
    queue.dispatch(worker, NAME)
    (row,) = runs(worker)
    assert row.status == "failed"
    assert audit(worker, row.id).extra["failed_stages"] == ["intraday"]
    tick(worker)
    assert runs(worker)[-1].status == "queued"


@pytest.mark.parametrize("source", ["manual", "cli"])
def test_early_request_cannot_turn_into_midnight_snapshot(worker, source):
    rid = queue.submit(worker, NAME, source)
    with worker.begin() as s:
        s.execute(
            text("UPDATE integration.sync_runs SET queued_at=:early WHERE id=:rid"),
            {"early": MIDNIGHT + timedelta(minutes=4), "rid": rid},
        )
    queue.dispatch(worker, NAME)
    assert audit(worker, rid).extra["skip_reason"] == "before_slot"
    assert runs(worker)[0].status == "skipped"


def test_replay_preserves_old_slot(worker):
    with worker.begin() as s:
        rid = s.scalar(
            text("""INSERT INTO integration.sync_runs(job_name,source,targets,queued_at,status,failures)
              VALUES (:name,'scheduled',ARRAY['system'],:old,'failed',1) RETURNING id"""),
            {"name": NAME, "old": MIDNIGHT - timedelta(minutes=1)},
        )
        replay = s.scalar(
            text("""INSERT INTO integration.sync_runs(job_name,source,targets,queued_at,replay_of)
              VALUES (:name,'replay',ARRAY['system'],:now,:rid) RETURNING id"""),
            {"name": NAME, "now": Clock.at, "rid": rid},
        )
    queue.dispatch(worker, NAME)
    assert audit(worker, replay).extra["skip_reason"] == "slot_expired"
    assert runs(worker)[-1].status == "skipped"


def test_pending_first_close_and_disabled_intraday_do_not_spin(worker, monkeypatch):
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_PATH", "TEST_model")
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_SHA256", "a" * 64)
    monkeypatch.setenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "0")

    def pending(*args, intraday=False):
        if intraday:
            pytest.fail("intraday disabled")
        return {
            "run_id": None,
            "inserted": False,
            "as_of_date": "2099-10-09",
            "order_count": 0,
            "pending_first_close": True,
        }

    monkeypatch.setattr(job, "_forecast", pending)
    tick(worker)
    queue.dispatch(worker, NAME)
    Clock.at += timedelta(minutes=5)
    tick(worker)
    (row,) = runs(worker)
    assert (
        row.status == "succeeded" and audit(worker, row.id).extra["pending_first_close"]
    )
    monkeypatch.setenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "1")
    tick(worker)
    assert runs(worker)[-1].status == "queued"


def test_failed_close_retry_counts_only_missing_product(worker, monkeypatch):
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_PATH", "TEST_model")
    monkeypatch.setenv("TTS_ERP_FORECAST_MODEL_SHA256", "a" * 64)
    monkeypatch.setenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "1")
    calls = []

    def publish(*args, intraday=False):
        calls.append(intraday)
        if not intraday and len(calls) == 1:
            raise RuntimeError("TEST_missing_close")
        return {
            "run_id": str(UUID(int=2 if intraday else 1)),
            "inserted": len(calls) != 4,
            "order_count": 1,
            "as_of_date": "2099-10-10" if intraday else "2099-10-09",
        }

    monkeypatch.setattr(job, "_forecast", publish)
    for _ in range(2):
        tick(worker)
        queue.dispatch(worker, NAME)
        Clock.at += timedelta(minutes=5)
    first, second = runs(worker)
    assert (first.status, second.status) == ("failed", "succeeded")
    assert (
        audit(worker, first.id).extra["intraday"]["run_id"]
        == audit(worker, second.id).extra["intraday"]["run_id"]
    )
    assert audit(worker, second.id).rows_inserted == 1
