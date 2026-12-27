"""scheduler JOBS 注册表、build_scheduler 接线、补跑调度与执行器分发（由 test_scheduler_jobs_coverage.py 无损拆分而来）。"""


from __future__ import annotations

import subprocess
from unittest.mock import MagicMock

import pytest

from tts_erp_v2.sync_worker import child_process, scheduler
from tts_erp_v2.sync_worker.registry import JOBS, JobSpec
from tts_erp_v2.sync_worker.scheduler import (
    _make_executor,
    _overdue_first_runs,
    build_scheduler,
)

# ─── JOBS registry ────────────────────────────────────────────────


EXPECTED_JOB_INTERVALS = {
    "tiktok.orders": 600,
    "tiktok.order_detail": 1800,
    "tiktok.products": 600,
    "tiktok.logistics": 600,
    "tiktok.after_sales": 900,
    "tiktok.finance": 3600,
    "token.refresh": 21600,
    "miaoshou.collect_box": 1800,
    "miaoshou.move_collect": 1800,
    "miaoshou.packages": 1800,
    "miaoshou.purchase_order_links": 3600,
    "spu.image_mirror": 1800,
    "fx.sync": 3600,
    "analytics.shop_fee_rate": 86400,
    "analytics.profit_forecast": 3600,
    "analytics.profit_parallel": 86400,
    "raw.cold_archive": 1800,
    "buy_assistant.supplier_retention": 3600,
    "after_sales.reason_alert": 900,
}


def test_jobs_registry_has_expected_count() -> None:
    """The registry contains 6 TikTok jobs and 13 system jobs."""
    assert len(JOBS) == 19


def test_legacy_threshold_alert_job_stays_unregistered() -> None:
    """The old severity/sample_status evaluator was stopped on 2026-11-09.

    PRD v3 reads profitability directly and nothing consumes the
    ``analytics.spu_deterioration_alerts`` snapshot any more, so
    re-registering the job would only recreate daily writes nobody reads.
    Re-enabling it is a product decision, not a silent registry edit.
    """
    assert "analytics.spu_profit_deterioration_alert" not in JOBS


@pytest.mark.parametrize(
    ("job_name", "expected_interval"),
    sorted(EXPECTED_JOB_INTERVALS.items()),
)
def test_jobs_registry_intervals(job_name: str, expected_interval: int) -> None:
    """Interval seconds match the legacy cron cadence."""
    spec = JOBS[job_name]
    assert spec.interval_seconds == expected_interval
    assert spec.job_name == job_name


def test_jobs_registry_tiktok_jobs_default_to_is_tiktok_true() -> None:
    """All tiktok.* jobs use the per-shop fan-out path by default."""
    for name in EXPECTED_JOB_INTERVALS:
        if not name.startswith("tiktok."):
            continue
        assert JOBS[name].is_tiktok is True
        assert JOBS[name].entrypoint == "run"  # default
        assert JOBS[name].needs_token_registry is False


def test_jobs_registry_excludes_retired_purchase_price_clean() -> None:
    """妙手采购价任务已退役：采购价只来自人工维护成本。"""
    assert "miaoshou.purchase_price_clean" not in JOBS


def test_jobs_registry_includes_miaoshou_packages() -> None:
    spec = JOBS["miaoshou.packages"]
    assert spec.module_path == "tts_erp_v2.jobs.miaoshou.packages"
    assert spec.entrypoint == "sync_packages"
    assert spec.interval_seconds == 1800
    assert spec.is_tiktok is False

    links_spec = JOBS["miaoshou.purchase_order_links"]
    assert links_spec.module_path == "tts_erp_v2.jobs.miaoshou.purchase_order_links"
    assert links_spec.entrypoint == "sync_purchase_order_links"
    assert links_spec.interval_seconds == 3600
    assert links_spec.is_tiktok is False


# ─── build_scheduler wiring ───────────────────────────────────────


def test_build_scheduler_registers_every_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every entry in JOBS becomes an APScheduler Job with id matching
    its registry key."""
    fake_factory = MagicMock(name="session_factory")
    sched = build_scheduler(session_factory=fake_factory, jitter_seconds=10)

    job_ids = {job.id for job in sched.get_jobs()}
    assert job_ids == set(JOBS.keys())


def test_build_scheduler_uses_utc_timezone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheduler MUST be UTC — intervals + cron are UTC-anchored."""
    fake_factory = MagicMock(name="session_factory")
    sched = build_scheduler(session_factory=fake_factory)
    assert str(sched.timezone) == "UTC"


def test_build_scheduler_limits_child_concurrency_by_category() -> None:
    sched = build_scheduler(session_factory=MagicMock(name="session_factory"))
    assert set(sched._executors) == {"tiktok", "default", "miaoshou"}
    assert sched._executors["tiktok"]._pool._max_workers == 3
    assert sched._executors["default"]._pool._max_workers == 2
    assert sched._executors["miaoshou"]._pool._max_workers == 2


def test_build_scheduler_interval_trigger_uses_spec_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """For each job, the IntervalTrigger's ``interval`` is exactly the
    JobSpec's interval_seconds; jitter is the configured value."""
    from datetime import UTC, datetime, timedelta

    fake_factory = MagicMock(name="session_factory")
    sched = build_scheduler(session_factory=fake_factory, jitter_seconds=42)

    by_id = {job.id: job for job in sched.get_jobs()}
    for name, spec in JOBS.items():
        trigger = by_id[name].trigger
        if name == "analytics.profit_forecast":
            assert str(trigger.timezone) == "Asia/Ho_Chi_Minh"
            assert trigger.jitter is None
            start = datetime(2026, 12, 14, 17, 4, 55, tzinfo=UTC)
            assert trigger.get_next_fire_time(None, start) == start + timedelta(seconds=5)
            assert trigger.get_next_fire_time(None, start + timedelta(minutes=55)) == start + timedelta(minutes=55, seconds=5)
            continue
        if name == "analytics.profit_parallel":
            assert str(trigger.timezone) == "Asia/Shanghai"
            assert trigger.jitter is None
            start = datetime(2026, 12, 28, 1, 14, 55, tzinfo=UTC)
            first = trigger.get_next_fire_time(None, start)
            assert first == start + timedelta(seconds=5)
            assert trigger.get_next_fire_time(first, first) == first + timedelta(minutes=15)
            continue
        assert trigger.interval.total_seconds() == spec.interval_seconds
        assert trigger.jitter == 42


# ─── catch-up scheduling (_overdue_first_runs) ───────────────────


def _make_history_factory(rows):
    """sessionmaker stand-in returning canned (job_name, finished_at) rows."""
    session = MagicMock(name="session")
    session.__enter__.return_value = session
    session.execute.return_value.all.return_value = rows
    factory = MagicMock(name="session_factory", return_value=session)
    return factory


def test_overdue_first_runs_fires_soon_after_long_outage() -> None:
    """A 24h job whose last success is days old must fire within the
    catch-up spread of startup — this is the analytics.shop_fee_rate
    starvation fix (restarts kept re-arming the 24h trigger)."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    stale = now - timedelta(days=4)  # last success long past due
    factory = _make_history_factory([("analytics.shop_fee_rate", stale)])

    overdue = _overdue_first_runs(factory, now=now, jitter_seconds=30)

    assert "analytics.shop_fee_rate" in overdue
    first_fire = overdue["analytics.shop_fee_rate"]
    assert now <= first_fire <= now + timedelta(seconds=300)


def test_overdue_first_runs_skips_jobs_still_within_cadence() -> None:
    """A job that succeeded recently keeps the plain start+interval
    schedule — no next_run_time override."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    fresh = now - timedelta(seconds=30)  # interval 600s → due in 5.5min
    factory = _make_history_factory([("tiktok.orders", fresh)])

    overdue = _overdue_first_runs(factory, now=now, jitter_seconds=30)

    assert "tiktok.orders" not in overdue


def test_overdue_first_runs_fires_job_that_never_succeeded() -> None:
    """A registered job with NO success history is overdue by definition.

    Catch-up only sees jobs that already have a ``succeeded`` row, so a
    newly registered 24 h job got no ``next_run_time`` override and its
    first fire was ``worker start + 24 h``. Observed 2026-10-06:
    ``analytics.spu_profit_deterioration_alert`` was registered and
    deployed, the worker started 21:17, and the job did not fire until
    2026-10-07 21:17 — so ``analytics.spu_deterioration_alerts`` stayed
    empty and the read API 503'd with
    "materialized alert snapshot is unavailable". That job was unregistered
    on 2026-11-09, so the exemplar here is the remaining 24 h job.
    """
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    factory = _make_history_factory([])  # no succeeded rows at all

    overdue = _overdue_first_runs(factory, now=now, jitter_seconds=30)

    assert "analytics.shop_fee_rate" in overdue
    first_fire = overdue["analytics.shop_fee_rate"]
    assert now <= first_fire <= now + timedelta(seconds=300)


def test_overdue_first_runs_never_run_job_respects_short_interval_spread() -> None:
    """The stagger spread is ``min(interval, _MAX_CATCHUP_SPREAD)`` — a
    never-run 30 min job must not be scheduled further out than its own
    interval."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    factory = _make_history_factory([])

    overdue = _overdue_first_runs(factory, now=now, jitter_seconds=30)

    for name, spec in JOBS.items():
        if name not in overdue:
            continue
        spread = min(spec.interval_seconds, 300)
        assert now <= overdue[name] <= now + timedelta(seconds=spread), name


def test_overdue_first_runs_tolerates_unavailable_history() -> None:
    """History unavailable (list-mode raising factory, DB errors) →
    empty mapping → build_scheduler falls back to plain scheduling."""
    from datetime import UTC, datetime

    def _raise():
        raise RuntimeError("list mode does not open DB sessions")

    assert (
        _overdue_first_runs(  # type: ignore[arg-type]
            _raise,  # type: ignore[arg-type]
            now=datetime.now(UTC),
            jitter_seconds=30,
        )
        == {}
    )


def test_build_scheduler_passes_catchup_next_run_time(monkeypatch) -> None:
    """Overdue jobs get an explicit next_run_time on the APScheduler job."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    stale = now - timedelta(days=4)
    fresh = now - timedelta(seconds=30)  # tiktok.orders interval 600s
    factory = _make_history_factory(
        [("analytics.shop_fee_rate", stale), ("tiktok.orders", fresh)]
    )
    sched = build_scheduler(session_factory=factory, jitter_seconds=30)

    by_id = {job.id: job for job in sched.get_jobs()}
    fee_rate = by_id["analytics.shop_fee_rate"]
    nft = getattr(fee_rate, "next_run_time", None)
    assert nft is not None
    assert now <= nft <= now + timedelta(seconds=300)
    # Jobs still within cadence keep the default (no explicit next_run_time).
    orders = by_id["tiktok.orders"]
    assert getattr(orders, "next_run_time", None) is None


def test_build_scheduler_marks_jobs_singleton_and_coalesce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """max_instances=1, coalesce=True — both are operational guarantees
    (no overlapping runs of the same job; missed fires run once on resume)."""
    fake_factory = MagicMock(name="session_factory")
    sched = build_scheduler(session_factory=fake_factory)
    for job in sched.get_jobs():
        assert job.max_instances == 1
        assert job.coalesce is True


def test_build_scheduler_uses_default_session_factory_when_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``session_factory=None`` → get_session_factory() (lazy import).
    Patched to a sentinel to prove the fallback path runs."""
    sentinel = MagicMock(name="session_factory")
    monkeypatch.setattr(
        "tts_erp_v2.db.base.get_session_factory", lambda *a, **k: sentinel
    )
    sched = build_scheduler()  # session_factory=None → fallback
    assert sched is not None


# ─── _make_executor dispatch ───────────────────────────────────────


def test_make_executor_for_tiktok_starts_one_shot_child(monkeypatch) -> None:
    """A scheduled TikTok tick is a child process, not an in-process call."""
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda _sf, _j: True)
    seen: list[list[str]] = []

    def _fake_run(command, check):
        seen.append(command)
        assert check is False
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(child_process.subprocess, "run", _fake_run)
    spec = JobSpec(
        job_name="tiktok.orders",
        module_path="tts_erp_v2.jobs.tiktok.orders",
        interval_seconds=600,
        is_tiktok=True,
    )
    _make_executor(spec, MagicMock())()
    assert seen == [child_process._scheduled_child_command("tiktok.orders")]


def test_make_executor_for_system_starts_one_shot_child(monkeypatch) -> None:
    """A scheduled system tick is the same short-lived child."""
    monkeypatch.setattr(scheduler, "_is_job_enabled_in_factory", lambda _sf, _j: True)
    seen: list[list[str]] = []

    def _fake_run(command, check):
        seen.append(command)
        assert check is False
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(child_process.subprocess, "run", _fake_run)
    spec = JobSpec(
        job_name="token.refresh",
        module_path="tts_erp_v2.jobs.token_refresh",
        interval_seconds=21600,
        is_tiktok=False,
        entrypoint="sync_token_refresh",
        needs_token_registry=True,
    )
    _make_executor(spec, MagicMock())()
    assert seen == [child_process._scheduled_child_command("token.refresh")]
