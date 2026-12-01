"""Optimistic-locking conflict marker.

Call sites read without a row lock, then issue a conditional
``UPDATE ... WHERE <stable predicate>`` and raise ``OptimisticConflictError``
when the predicate matches zero rows (a concurrent writer moved first). The
exception is surfaced to the caller as-is: retrying means re-reading the
latest row state, and that decision belongs to the upstream caller, not to a
hidden retry loop inside the service layer.
"""

from __future__ import annotations


class OptimisticConflictError(ValueError):
    """A conditional UPDATE matched zero rows because a concurrent writer moved first.

    It subclasses ``ValueError`` so existing API handlers that map domain
    ``ValueError`` codes to HTTP 409 report it as ``TASK_VERSION_CONFLICT``
    without a new mapping. Callers that want to retry re-read the row and
    re-run their read-modify-write themselves.
    """

    def __init__(self, message: str = "TASK_VERSION_CONFLICT") -> None:
        super().__init__(message)


__all__ = ["OptimisticConflictError"]
