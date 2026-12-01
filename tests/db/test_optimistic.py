"""Unit tests for tts_erp_v2.db.optimistic — conflict marker only, no DB.

Covers the remaining piece of the module after the retry helper was removed:
``OptimisticConflictError`` is a ``ValueError`` with the stable
``TASK_VERSION_CONFLICT`` code, so existing API handlers map it to HTTP 409
without a dedicated mapping.
"""

from __future__ import annotations

import pytest

from tts_erp_v2.db.optimistic import OptimisticConflictError

pytestmark = pytest.mark.layer_unit


def test_optimistic_conflict_error_is_value_error_with_stable_code() -> None:
    exc = OptimisticConflictError()
    assert isinstance(exc, ValueError)
    assert str(exc) == "TASK_VERSION_CONFLICT"
