"""Live smoke for the surviving coverage read API; opt-in E2E environment only."""

from __future__ import annotations

from tests.e2e.conftest import request_json


def test_reporting_coverage():
    """Current purchase-price coverage reads without a scheduled rebuild."""
    status, body = request_json("GET", "/v2/reporting/coverage")
    assert status == 200, body
    assert "calculation_version" not in body
