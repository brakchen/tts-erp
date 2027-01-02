"""Lifecycle of one ``integration.sync_runs`` batch, declared once.

The stored strings are the contract with ``alembic/versions/0120_sync_runs.py``
and with the ``sync_runs_active`` partial unique index, which is the only other
place that names the active states. This module adds no constraint of its own:
it exists so Python code stops re-typing the same bare strings, and so the set
of states that hold a job's single-flight slot is written down.

Deliberately not covered: ``integration.sync_jobs.status`` (per-attempt audit
rows with their own lifecycle) and the ``status`` key inside a job's returned
result dict, which is the business job's own vocabulary (``fetched``, ``sent``,
``needs_review``, ...) rather than a batch state.
"""

from __future__ import annotations

from enum import StrEnum


class RunStatus(StrEnum):
    """Exact values written to ``integration.sync_runs.status``."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    PARTIAL = "partial"
    NEEDS_REVIEW = "needs_review"
    CANCELLED = "cancelled"


# Mirrors the partial unique index sync_runs_active (alembic 0120_sync_runs):
# only these rows occupy a job's single-flight slot, so submit() fails Busy
# while one exists and insert is free again once the row becomes terminal.
ACTIVE_STATUSES: frozenset[RunStatus] = frozenset(
    {RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.NEEDS_REVIEW}
)

TERMINAL_STATUSES: frozenset[RunStatus] = frozenset(
    {
        RunStatus.SUCCEEDED,
        RunStatus.FAILED,
        RunStatus.SKIPPED,
        RunStatus.PARTIAL,
        RunStatus.CANCELLED,
    }
)

# Same-row transitions the worker and the recovery API perform. A replay never
# appears here: it inserts a new queued row pointing at the old one through
# replay_of, leaving the terminal row untouched.
TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    # claim() takes a queued row; cancel_run() only cancels before that.
    RunStatus.QUEUED: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED}),
    # finish(), the dispatch compensation and review_run() all end a running row.
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.SKIPPED,
            RunStatus.PARTIAL,
            RunStatus.NEEDS_REVIEW,
        }
    ),
    # resolve_run() records an operator verdict; needs_review stays active until
    # then, which is why it is not terminal.
    RunStatus.NEEDS_REVIEW: frozenset(
        {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.PARTIAL}
    ),
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.SKIPPED: frozenset(),
    RunStatus.PARTIAL: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}


def occupies_slot(status: str) -> bool:
    """True while the row holds its job's single-flight slot."""
    return status in ACTIVE_STATUSES


def is_terminal(status: str) -> bool:
    """True once the row can no longer change except by a new replay row."""
    return status in TERMINAL_STATUSES


def can_transition(source: str, target: str) -> bool:
    """True for the same-row transitions the worker and API perform."""
    try:
        allowed = TRANSITIONS[RunStatus(source)]
    except ValueError:
        return False
    return target in allowed


__all__ = [
    "ACTIVE_STATUSES",
    "TERMINAL_STATUSES",
    "TRANSITIONS",
    "RunStatus",
    "can_transition",
    "is_terminal",
    "occupies_slot",
]
