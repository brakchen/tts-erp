"""Short-lived scheduled children and audit compensation for abnormal exits.

The parent only schedules and waits. A finished tick is a dead process so the
kernel reclaims its heap; do not replace this with in-process job execution.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.integration import SyncJob

log = logging.getLogger("tts_erp_v2.sync_worker.scheduler")


def _scheduled_child_command(job_name: str) -> list[str]:
    """One-shot CLI that exits when the tick finishes."""
    return [sys.executable, "-m", "tts_erp_v2.sync_worker.main", "run", job_name]


def _close_orphaned_running_row(
    job_name: str,
    returncode: int,
    session_factory: Callable[[], Session],
) -> None:
    """Close the latest still-running row when a child cannot finish its audit.

    SIGKILL/SIGTERM can bypass jobs.runner's exception handling. Already
    finished rows must not change; bookkeeping failure must not break a tick.
    Scheduler max_instances=1 limits overlap within this parent process.
    """
    try:
        with session_factory() as session, session.begin():
            row = session.execute(
                select(SyncJob)
                .where(
                    SyncJob.job_name == job_name,
                    SyncJob.status == "running",
                )
                .order_by(SyncJob.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            if row is None:
                return
            row.status = "failed"
            row.finished_at = datetime.now(UTC)
            row.error_message = (
                f"one-shot child exited {returncode} before it could finish its "
                "sync_jobs row (worker killed — OOM/SIGTERM); closed by the parent"
            )
            log.error(
                "[%s] closed orphaned running sync_jobs row id=%s after child exit %s",
                job_name,
                row.id,
                returncode,
            )
    except Exception:  # bookkeeping must never break the tick
        log.exception("[%s] could not close orphaned running row", job_name)


def _run_scheduled_job_child(
    job_name: str, session_factory: Callable[[], Session]
) -> None:
    """Run one tick in a short-lived child and wait for it to exit."""
    completed = subprocess.run(_scheduled_child_command(job_name), check=False)
    if completed.returncode != 0:
        log.error("[%s] one-shot child exited %s", job_name, completed.returncode)
        _close_orphaned_running_row(job_name, completed.returncode, session_factory)
