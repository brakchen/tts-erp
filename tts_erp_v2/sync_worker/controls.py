"""Persistent operator switches for scheduled ticks, not manual execution."""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.integration import SyncCursor
from tts_erp_v2.sync_worker.registry import JOBS

log = logging.getLogger("tts_erp_v2.sync_worker.scheduler")

# Reserved cursor namespace; scope is a registered JOBS key, not a watermark.
SCHEDULER_CONTROL_JOB = "scheduler.job_controls"
CONTROL_ENABLED = "enabled"
CONTROL_DISABLED = "disabled"


def is_job_enabled(session: Session, job_name: str) -> bool:
    """Missing rows and unknown values default to enabled."""
    value = session.execute(
        select(SyncCursor.cursor_value).where(
            SyncCursor.job_name == SCHEDULER_CONTROL_JOB,
            SyncCursor.scope == job_name,
        )
    ).scalar_one_or_none()
    return value != CONTROL_DISABLED


def set_job_enabled(session: Session, job_name: str, enabled: bool) -> None:
    """Persist a switch for a registered job in the caller's transaction."""
    if job_name not in JOBS:
        supported = ", ".join(sorted(JOBS.keys()))
        raise KeyError(f"unknown job {job_name!r}; available: {supported}")
    session.execute(
        text(
            "INSERT INTO integration.sync_cursors (job_name, scope, cursor_value) "
            "VALUES (:control_job, :job_name, :value) "
            "ON CONFLICT (job_name, scope) DO UPDATE SET "
            "  cursor_value = EXCLUDED.cursor_value, "
            "  cursor_epoch_ms = NULL, "
            "  updated_at = now()"
        ),
        {
            "control_job": SCHEDULER_CONTROL_JOB,
            "job_name": job_name,
            "value": CONTROL_ENABLED if enabled else CONTROL_DISABLED,
        },
    )


def get_job_control_values(session: Session) -> dict[str, str]:
    """Return raw persisted controls for registered jobs only."""
    rows = session.execute(
        select(SyncCursor.scope, SyncCursor.cursor_value).where(
            SyncCursor.job_name == SCHEDULER_CONTROL_JOB,
            SyncCursor.scope.in_(JOBS.keys()),
        )
    ).all()
    return {str(scope): str(value) for scope, value in rows}


def _is_job_enabled_in_factory(
    session_factory: Callable[[], Session], job_name: str
) -> bool:
    try:
        with session_factory() as session, session.begin():
            return is_job_enabled(session, job_name)
    except Exception:
        log.exception("[%s] could not read scheduler control; failing open", job_name)
        return True


__all__ = [
    "CONTROL_DISABLED",
    "CONTROL_ENABLED",
    "SCHEDULER_CONTROL_JOB",
    "get_job_control_values",
    "is_job_enabled",
    "set_job_enabled",
]
