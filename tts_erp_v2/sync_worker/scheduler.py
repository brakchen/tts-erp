"""APScheduler wiring and catch-up policy for the sync-worker daemon.

Job definitions live in registry; operator switches in controls; one-shot
business execution in execution; scheduled child lifetime in child_process.
Original public imports are explicitly re-exported for compatibility, not
wrapped. Internal consumers should import each responsibility's actual owner.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.sync_worker import forecast_schedule
from tts_erp_v2.sync_worker.child_process import _run_scheduled_job_child
from tts_erp_v2.sync_worker.controls import (
    CONTROL_DISABLED,
    CONTROL_ENABLED,
    SCHEDULER_CONTROL_JOB,
    _is_job_enabled_in_factory,
    get_job_control_values,
    is_job_enabled,
    set_job_enabled,
)
from tts_erp_v2.sync_worker.execution import run_scheduled_job_once
from tts_erp_v2.sync_worker.registry import JOBS, JobSpec, Schedule
from tts_erp_v2.sync_worker.shops import (
    NON_PRODUCTION_SHOP_PREFIXES,
    _enumerate_tiktok_shops,
)

log = logging.getLogger("tts_erp_v2.sync_worker.scheduler")

# Catch-up fires are staggered after startup to avoid launching all overdue jobs
# at once. Each job category has its own bounded executor so long upstream
# requests cannot consume the slots reserved for system maintenance.
_MAX_CATCHUP_SPREAD = 300
# The production host has 4 GiB. deploy_sync_remote.sh gives the parent and
# all seven short-lived children a combined MemoryHigh=1536M/MemoryMax=2G.
# Reuse APScheduler 3.x named pools (MIT), without another queue or dependency.
# https://apscheduler.readthedocs.io/en/3.x/userguide.html#configuring-the-scheduler
_EXECUTOR_WORKERS = {"tiktok": 3, "default": 2, "miaoshou": 2}
_BEIJING = ZoneInfo("Asia/Shanghai")


class TickResult(StrEnum):
    """What one scheduled tick did.

    Never persisted: a row per tick would flood integration.sync_runs, whose
    partial unique index sync_runs_active only tolerates one active run per job.
    """

    RAN = "ran"
    SKIPPED = "skipped"
    BUSY = "busy"


@dataclass(frozen=True)
class TickOutcome:
    """One tick decision plus the reason a caller or log line can name."""

    result: TickResult
    reason: str


def _make_executor(
    spec: JobSpec,
    session_factory: Callable[[], Session],
    draining=None,
) -> Callable[[], TickOutcome]:
    """Check the operator switch and the job gate, then start one tick."""

    def run() -> TickOutcome:
        if draining is not None and draining.is_set():
            log.debug("[%s] draining — skipping tick", spec.job_name)
            return TickOutcome(TickResult.SKIPPED, "draining")
        if not _is_job_enabled_in_factory(session_factory, spec.job_name):
            log.info("[%s] disabled by operator — skipping tick", spec.job_name)
            return TickOutcome(TickResult.SKIPPED, "disabled by operator")
        tick_at = None
        if spec.tick_gate is not None:
            # The job owns its clock; the scheduler only supplies the instant.
            gate = spec.tick_gate(session_factory, datetime.now(UTC))
            if not gate.open:
                log.debug("[%s] %s — skipping tick", spec.job_name, gate.reason)
                return TickOutcome(TickResult.SKIPPED, gate.reason)
            if spec.submit_forecast_tick:
                tick_at = gate.stamp
        if spec.queued:
            from .queue import Busy, submit
            try:
                if tick_at is not None:
                    submit(session_factory, spec.job_name, "scheduled", forecast_tick=tick_at)
                else:
                    submit(session_factory, spec.job_name, "scheduled")
            except Busy:
                log.warning("[%s] active run; skipping overlapping tick", spec.job_name)
                return TickOutcome(TickResult.BUSY, "active run")
            return TickOutcome(TickResult.RAN, "queued run submitted")
        _run_scheduled_job_child(spec.job_name, session_factory)
        return TickOutcome(TickResult.RAN, "child process started")

    return run


def _overdue_first_runs(
    session_factory: Callable[[], Session],
    *,
    now: datetime,
    jitter_seconds: int,
) -> dict[str, datetime]:
    """Stagger overdue or never-successful jobs instead of resetting cadence.

    IntervalTrigger's default first fire is start + interval. Without catch-up,
    frequent restarts can indefinitely starve long-interval jobs. Recent success
    keeps the default; unreadable history also keeps it because failure to read
    cannot distinguish a never-run job from one that succeeded recently.
    """
    try:
        with session_factory() as session, session.begin():
            rows = session.execute(
                select(SyncJob.job_name, func.max(SyncJob.finished_at))
                .where(
                    SyncJob.status == "succeeded",
                    SyncJob.job_name.in_(list(JOBS)),
                )
                .group_by(SyncJob.job_name)
            ).all()
    except Exception:
        log.debug("catch-up scheduling: sync_jobs history unavailable", exc_info=True)
        return {}

    overdue: dict[str, datetime] = {}
    history = dict(rows)
    for name, spec in JOBS.items():
        last = history.get(name)
        if last is not None:
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            if last + timedelta(seconds=spec.interval_seconds) > now:
                continue  # still within cadence — keep start + interval
        spread = min(spec.interval_seconds, _MAX_CATCHUP_SPREAD)
        overdue[name] = now + timedelta(seconds=random.uniform(0, spread))
    return overdue


def _executor_for_job(spec: JobSpec) -> str:
    """Reserve separate pools for TikTok, Miaoshou and system jobs.

    The default executor is the system pool. In particular, image mirroring
    uses the system pool even though its implementation is in jobs/tiktok/.
    A job that needs its own pool declares it on the JobSpec, so no pool is
    ever chosen from the job name.
    """
    return spec.pool or ("tiktok" if spec.is_tiktok else "default")


def build_scheduler(
    session_factory: Callable[[], Session] | None = None,
    *,
    jitter_seconds: int = 30,
    draining=None,
) -> BlockingScheduler:
    """Return an unstarted UTC scheduler for every registered job.

    The daemon starts it; CLI list only inspects it with a non-connecting
    session factory. IntervalTrigger owns recurring jitter; startup catch-up
    uses its existing min(interval, 300s) spread independently.
    """
    if session_factory is None:
        # Only create the default factory when explicitly building a scheduler.
        from tts_erp_v2.db.base import get_session_factory

        session_factory = get_session_factory()

    sched = BlockingScheduler(
        timezone="UTC",
        executors={
            name: ThreadPoolExecutor(max_workers=workers)
            for name, workers in _EXECUTOR_WORKERS.items()
        },
    )
    now = datetime.now(UTC)
    overdue_runs = _overdue_first_runs(
        session_factory, now=now, jitter_seconds=jitter_seconds
    )
    for name, spec in JOBS.items():
        extra: dict = {}
        first_fire = overdue_runs.get(name)
        if spec.schedule == Schedule.FORECAST_SLOT:
            # Only the inexpensive slot check runs every five minutes. No jitter
            # and no startup-relative offset, even after several deployments.
            trigger = CronTrigger(minute="*/5", second=0, timezone=forecast_schedule.REPORTING_TIMEZONE)
        elif spec.schedule == Schedule.DAILY_WINDOW:
            # A restart may fall after today's deadline but less than 24 h
            # since yesterday's late run. Check the business date immediately.
            trigger = CronTrigger(hour="9-23", minute="*/15", second=0, timezone=_BEIJING)
            extra["next_run_time"] = now
        else:
            if first_fire is not None:
                extra["next_run_time"] = first_fire
            trigger = IntervalTrigger(seconds=spec.interval_seconds, jitter=jitter_seconds)
        sched.add_job(
            _make_executor(spec, session_factory, draining),
            trigger=trigger,
            id=name,
            name=name,
            executor=_executor_for_job(spec),
            max_instances=1,
            coalesce=True,
            misfire_grace_time=spec.interval_seconds,
            replace_existing=True,
            **extra,
        )
    log.info(
        "Scheduled child concurrency: TikTok=%d system=%d Miaoshou=%d",
        _EXECUTOR_WORKERS["tiktok"],
        _EXECUTOR_WORKERS["default"],
        _EXECUTOR_WORKERS["miaoshou"],
    )
    return sched


__all__ = [
    "CONTROL_DISABLED",
    "CONTROL_ENABLED",
    "JOBS",
    "NON_PRODUCTION_SHOP_PREFIXES",
    "SCHEDULER_CONTROL_JOB",
    "JobSpec",
    "TickOutcome",
    "TickResult",
    "_enumerate_tiktok_shops",
    "build_scheduler",
    "get_job_control_values",
    "is_job_enabled",
    "run_scheduled_job_once",
    "set_job_enabled",
]
