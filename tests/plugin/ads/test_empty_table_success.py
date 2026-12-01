"""Unit tests for the ad_raw_log empty-table-success predicate."""

from __future__ import annotations

import pytest

from tts_erp_v2.plugin.ads.empty_table_success import compute_empty_table_success

SUCCESS_BODY = {"status": 200, "body": {"code": 0, "data": {"table": []}}}


@pytest.mark.parametrize(
    ("kind", "status", "body", "expected"),
    [
        ("daily", 200, SUCCESS_BODY, True),
        ("daily", 204, SUCCESS_BODY, True),
        ("daily", 200, {"status": 200, "body": {"code": 0, "data": {"table": [{"id": 1}]}}}, False),
        ("daily", 200, {"status": 200, "body": {"code": 4, "data": {"table": []}}}, False),
        ("daily", 200, {"status": 200, "body": {"code": "0", "data": {"table": []}}}, False),
        ("daily", 500, SUCCESS_BODY, False),
        ("daily", 199, SUCCESS_BODY, False),
        ("today", 200, SUCCESS_BODY, None),
        ("campaignSnapshot", 200, SUCCESS_BODY, None),
        (None, 200, SUCCESS_BODY, None),
        ("daily", None, SUCCESS_BODY, None),
        ("daily", 200, None, None),
        ("daily", 200, {}, None),
        ("daily", 200, {"body": {"code": 0, "data": {}}}, None),
        ("daily", 200, {"body": {"data": {"table": []}}}, None),
        ("daily", 500, None, False),
        ("daily", 200, {"body": {"code": 0.0, "data": {"table": []}}}, True),
        ("daily", 200, {"body": {"code": False, "data": {"table": []}}}, False),
    ],
)
def test_compute_empty_table_success(kind, status, body, expected) -> None:
    assert compute_empty_table_success(kind, status, body) is expected
