"""Optimistic-locking helpers: conflict marker + bounded retry with backoff.

Call sites read without a row lock, then issue a conditional
``UPDATE ... WHERE <stable predicate>`` and raise ``OptimisticConflictError``
when the predicate matches zero rows (a concurrent writer moved first).
``optimistic_retry`` re-runs the whole read-modify-write closure a few times
so transient conflicts resolve without holding ``FOR UPDATE`` across the
transaction.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

R = TypeVar("R")

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BASE_BACKOFF_SECONDS = 0.05


class OptimisticConflictError(ValueError):
    """A conditional UPDATE matched zero rows because a concurrent writer moved first.

    Retrying re-reads the latest row state, so the exception is the retry
    signal for the optimistic-locking pattern. It subclasses ``ValueError`` so
    existing API handlers that map domain ``ValueError`` codes to HTTP 409
    report it as ``TASK_VERSION_CONFLICT`` without a new mapping.
    """

    def __init__(self, message: str = "TASK_VERSION_CONFLICT") -> None:
        super().__init__(message)


def optimistic_retry(
    fn: Callable[[], R],
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    base_backoff_seconds: float = DEFAULT_BASE_BACKOFF_SECONDS,
    on_conflict: Callable[[], None] | None = None,
) -> R:
    """Run ``fn``, retrying optimistic-lock conflicts with exponential backoff.

    Retries on ``OptimisticConflictError`` / ``StaleDataError`` (CAS predicate
    missed) and ``IntegrityError`` (a unique constraint lost to a concurrent
    insert, e.g. two publishers computing the same next version). Any other
    exception propagates immediately. ``on_conflict`` runs before each retry —
    pass ``session.rollback`` so a poisoned transaction is usable again. After
    ``max_attempts`` failures the conflict exception is re-raised for the
    caller to map (HTTP 409, or drop the work item in a worker).
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    attempt = 0
    while True:
        try:
            return fn()
        except (OptimisticConflictError, StaleDataError, IntegrityError):
            attempt += 1
            if attempt >= max_attempts:
                raise
            if on_conflict is not None:
                on_conflict()
            time.sleep(base_backoff_seconds * (2 ** (attempt - 1)))


__all__ = [
    "DEFAULT_BASE_BACKOFF_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "OptimisticConflictError",
    "optimistic_retry",
]
