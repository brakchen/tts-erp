"""Unit tests for tts_erp_v2.db.optimistic — pure retry logic, no DB.

Covers the optimistic-locking retry helper in isolation:

1. ``optimistic_retry`` returns the closure's result on first success.
2. Conflicts (``OptimisticConflictError`` / ``StaleDataError`` /
   ``IntegrityError``) are retried until success.
3. ``on_conflict`` runs before each retry (used for ``session.rollback``).
4. Non-conflict exceptions propagate immediately without retry.
5. The conflict exception is re-raised once ``max_attempts`` is exhausted.
6. ``max_attempts < 1`` is rejected.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from tts_erp_v2.db.optimistic import OptimisticConflictError, optimistic_retry

pytestmark = pytest.mark.layer_unit


def test_retry_returns_result_on_first_success() -> None:
    assert optimistic_retry(lambda: "ok", base_backoff_seconds=0) == "ok"


def test_retry_recovers_after_conflict() -> None:
    calls: list[int] = []

    def attempt() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise OptimisticConflictError()
        return "recovered"

    assert optimistic_retry(attempt, base_backoff_seconds=0) == "recovered"
    assert len(calls) == 3


def test_retry_retries_stale_data_and_integrity_errors() -> None:
    calls: list[str] = []

    def attempt() -> str:
        if not calls:
            calls.append("stale")
            raise StaleDataError("TEST_stale")
        calls.append("integrity")
        raise IntegrityError("TEST_stmt", {}, Exception("TEST_integrity"))

    with pytest.raises(IntegrityError):
        optimistic_retry(attempt, max_attempts=2, base_backoff_seconds=0)
    assert calls == ["stale", "integrity"]


def test_retry_calls_on_conflict_before_each_retry() -> None:
    rollbacks: list[int] = []
    attempts: list[int] = []

    def attempt() -> str:
        attempts.append(1)
        if len(attempts) == 1:
            raise OptimisticConflictError()
        return "done"

    def rollback() -> None:
        rollbacks.append(len(attempts))

    result = optimistic_retry(
        attempt,
        base_backoff_seconds=0,
        on_conflict=rollback,
    )
    assert result == "done"
    # One conflict → one rollback, observed after the first attempt.
    assert rollbacks == [1]


def test_retry_reraises_after_max_attempts() -> None:
    calls: list[int] = []

    def attempt() -> None:
        calls.append(1)
        raise OptimisticConflictError()

    with pytest.raises(OptimisticConflictError, match="TASK_VERSION_CONFLICT"):
        optimistic_retry(attempt, max_attempts=2, base_backoff_seconds=0)
    assert len(calls) == 2


def test_retry_does_not_retry_foreign_exceptions() -> None:
    calls: list[int] = []

    def attempt() -> None:
        calls.append(1)
        raise RuntimeError("TEST_boom")

    with pytest.raises(RuntimeError, match="TEST_boom"):
        optimistic_retry(attempt, base_backoff_seconds=0)
    assert len(calls) == 1


def test_retry_rejects_max_attempts_below_one() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        optimistic_retry(lambda: None, max_attempts=0, base_backoff_seconds=0)


def test_optimistic_conflict_error_is_value_error_with_stable_code() -> None:
    exc = OptimisticConflictError()
    assert isinstance(exc, ValueError)
    assert str(exc) == "TASK_VERSION_CONFLICT"
