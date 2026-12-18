"""System tick, isolated business writes and sanitization of scheduler output."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from scripts import watchdog_sync
from tts_erp_v2.db.models import SyncJob
from tts_erp_v2.jobs import profit_forecast as job
from tts_erp_v2.sync_worker.registry import JOBS

pytestmark = [pytest.mark.domain_sync, pytest.mark.layer_integration]

MODEL = "TTS_ERP_FORECAST_MODEL_PATH"
SHA = "TTS_ERP_FORECAST_MODEL_SHA256"
PATH = "TEST_PRIVATE_MODEL"
PRIVATE = "TEST_PRIVATE_ORDER_AND_SQL"
DIGEST = "a" * 64
SPEC = JOBS["analytics.profit_forecast"]


@pytest.fixture(autouse=True)
def isolated_job(monkeypatch):
    monkeypatch.setattr(job, "JOB_NAME", "TEST_" + SPEC.job_name)
    monkeypatch.setenv(MODEL, PATH)
    monkeypatch.setenv(SHA, DIGEST.upper())
    monkeypatch.setenv("TTS_ERP_FORECAST_V16_ENABLED", "0")


def _audit(session):
    return session.scalars(
        select(SyncJob).where(SyncJob.job_name == job.JOB_NAME)
    ).one()


def test_registry_and_unconfigured_heartbeat(db_session, monkeypatch):
    assert SPEC.module_path == job.__name__
    assert SPEC.entrypoint == "run_scheduled"
    assert not SPEC.is_tiktok and not SPEC.needs_token_registry
    assert SPEC.interval_seconds == 3600
    monkeypatch.delenv(MODEL)
    monkeypatch.delenv(SHA)
    result = job.run_scheduled(db_session)
    assert result["forecast_enabled"] is False
    assert result["outcomes_inserted"] == 0
    assert not db_session.in_transaction()
    row = _audit(db_session)
    assert row.status == "succeeded" and row.extra == result
    # Borrow the fixture connection: this watchdog run sees only our TEST_ job.
    factory = sessionmaker(
        bind=db_session.get_bind(), join_transaction_mode="create_savepoint"
    )
    jobs = {job.JOB_NAME: SPEC}
    assert (
        watchdog_sync.evaluate(
            factory, now=row.started_at + timedelta(hours=2), jobs=jobs
        )
        == []
    )
    (finding,) = watchdog_sync.evaluate(
        factory, now=row.started_at + timedelta(hours=4), jobs=jobs
    )
    assert finding.rule == "stale_success"
    assert finding.details["threshold_seconds"] == 10800


@pytest.mark.parametrize("missing", [MODEL, SHA])
def test_incomplete_configuration_still_reconciles(db_session, monkeypatch, missing):
    monkeypatch.delenv(missing)
    monkeypatch.setattr(
        job, "_forecast", lambda *a: pytest.fail("prediction must stay off")
    )
    monkeypatch.setattr(job, "sync_outcomes", lambda *a, **kw: 4)
    result = job.run_scheduled(db_session)
    assert result["forecast_enabled"] is False
    row = _audit(db_session)
    assert row.rows_inserted == row.rows_total == 4


def test_hourly_is_separate_and_counted(db_session, monkeypatch):
    stages = []

    def publish(session, now, path, digest, *, intraday=False):
        stages.append((intraday, session.get_transaction()))
        return {
            "run_id": str(uuid4()),
            "inserted": True,
            "order_count": 3 if intraday else 1,
        }

    monkeypatch.setattr(job, "_forecast", publish)
    monkeypatch.setattr(job, "sync_outcomes", lambda *a, **kw: 2)
    result = job.run_scheduled(db_session)
    assert result["intraday"]["order_count"] == 3
    assert _audit(db_session).rows_inserted == 6
    assert [entry[0] for entry in stages] == [False, True]
    assert stages[0][1] is not stages[1][1]


@pytest.mark.parametrize("inserted", [True, False])
def test_daily_once_and_outcome_counts(db_session, monkeypatch, inserted):
    run_id = str(uuid4())
    intraday_id = str(uuid4())
    seen = []

    def daily(session, *, now, model_path, expected_sha256, intraday):
        assert now.tzinfo is UTC and model_path == Path(PATH)
        assert expected_sha256 == DIGEST
        seen.append((now, session.get_transaction()))
        return {
            "as_of_date": "2026-12-11",
            "order_count": 3 if intraday else 7,
            "run_id": intraday_id if intraday else run_id,
            "inserted": inserted,
            "debug": PRIVATE,
        }

    def reconcile(session, *, observed_at):
        seen.append((observed_at, session.get_transaction()))
        return 3

    monkeypatch.setitem(
        sys.modules,
        "tts_erp_v2.analytics.forecast_audit.daily",
        SimpleNamespace(run_daily=daily),
    )
    monkeypatch.setattr(job, "sync_outcomes", reconcile)
    result = job.run_scheduled(db_session)
    assert len(seen) == 3 and seen[0][0] == seen[1][0] == seen[2][0]
    assert len({tx for _, tx in seen}) == 3
    assert all(tx is not None for _, tx in seen)
    row = _audit(db_session)
    assert row.status == "succeeded" and row.rows_total == 13
    assert row.rows_inserted == (13 if inserted else 3)
    assert (
        row.extra
        == result
        == {
            "forecast_enabled": True,
            "order_count": 7,
            "as_of_date": "2026-12-11",
            "inserted": inserted,
            "outcomes_inserted": 3,
            "run_id": run_id,
            "intraday": {
                "as_of_date": "2026-12-11",
                "order_count": 3,
                "run_id": intraday_id,
                "inserted": inserted,
            },
        }
    )


@pytest.mark.parametrize("failed", ["forecast", "settlement", "both"])
def test_stage_rollbacks_and_redacted_failure(db_session, monkeypatch, caplog, failed):
    stages = ["forecast", "settlement", "intraday"]

    def write(session, stage, *, should_fail=False):
        # A synthetic write proves that an independent stage survives rollback.
        session.add(
            SyncJob(
                job_name="TEST_SAVED_" + stage,
                started_at=datetime.now(UTC),
                status="succeeded",
            )
        )
        session.flush()
        if should_fail:
            raise ValueError(f"{PRIVATE} {PATH} {DIGEST}")

    def daily(session, *, intraday=False, **kwargs):
        write(
            session,
            "intraday" if intraday else "forecast",
            should_fail=not intraday and failed in ("forecast", "both"),
        )
        return {
            "as_of_date": "2026-12-11",
            "order_count": 1,
            "run_id": str(uuid4()),
            "inserted": True,
        }

    def reconcile(session, **kwargs):
        write(session, "settlement", should_fail=failed in ("settlement", "both"))
        return 2

    monkeypatch.setitem(
        sys.modules,
        "tts_erp_v2.analytics.forecast_audit.daily",
        SimpleNamespace(run_daily=daily),
    )
    monkeypatch.setattr(job, "sync_outcomes", reconcile)
    with pytest.raises(RuntimeError, match="stage failed") as error:
        job.run_scheduled(db_session)
    assert not db_session.in_transaction()
    row = _audit(db_session)
    assert row.status == "failed"
    assert row.extra["failed_stages"] == (
        ["forecast", "settlement"] if failed == "both" else [failed]
    )
    assert row.rows_inserted == {"forecast": 3, "settlement": 2, "both": 1}[failed]
    saved = db_session.scalars(
        select(SyncJob.job_name).where(
            SyncJob.job_name.in_(["TEST_SAVED_" + stage for stage in stages])
        )
    ).all()
    assert saved == [
        "TEST_SAVED_" + stage
        for stage in stages
        if stage not in row.extra["failed_stages"]
    ]
    output = f"{error.value} {row.error_message} {row.extra} {caplog.text}"
    assert not any(s in output for s in (PRIVATE, PATH, DIGEST))
    assert error.value.__context__ is None


@pytest.mark.parametrize("failed", [None, "shadow", "settlement"])
def test_shadow_runs_after_official_commit_even_on_retry(
    db_session, monkeypatch, failed
):
    from tts_erp_v2.analytics.forecast_audit import shadow

    monkeypatch.delenv("TTS_ERP_FORECAST_V16_ENABLED")
    official, other = uuid4(), uuid4()
    seen = []

    def record(session, name):
        seen.append((name, session.get_transaction()))
        session.add(
            SyncJob(
                job_name="TEST_WRITTEN_" + name,
                started_at=datetime.now(UTC),
                status="succeeded",
            )
        )
        session.flush()
        if name == failed:
            raise ValueError(PRIVATE)

    def daily(session, *args, **kwargs):
        intraday = bool(kwargs.get("intraday"))
        record(session, "intraday" if intraday else "forecast")
        return {
            "run_id": str(uuid4() if intraday else official),
            "order_count": 3,
            "inserted": False,
        }

    def settle(session, **kwargs):
        record(session, "settlement")
        return 1

    def publish(session, baseline_id, *, backfill):
        assert baseline_id == official
        assert backfill
        record(session, "shadow")
        return shadow.ShadowResult(other, 3, True)

    monkeypatch.setattr(job, "_forecast", daily)
    monkeypatch.setattr(job, "sync_outcomes", settle)
    monkeypatch.setattr(shadow, "run_shadow", publish)
    if failed:
        with pytest.raises(RuntimeError, match="stage failed: " + failed):
            job.run_scheduled(db_session)
    else:
        job.run_scheduled(db_session)
    row = _audit(db_session)
    assert [n for n, _ in seen] == ["forecast", "settlement", "shadow", "intraday"]
    assert len({tx for _, tx in seen}) == 4
    assert row.extra["run_id"] == str(official)
    assert row.extra.get("shadow_run_id") == (
        None if failed == "shadow" else str(other)
    )
    assert row.rows_inserted == {None: 4, "shadow": 1, "settlement": 3}[failed]
    assert PRIVATE not in str(row.extra) + str(row.error_message)
    saved = set(
        db_session.scalars(
            select(SyncJob.job_name).where(SyncJob.job_name.like("TEST_WRITTEN_%"))
        )
    )
    assert saved == {"TEST_WRITTEN_" + name for name, _ in seen if name != failed}
