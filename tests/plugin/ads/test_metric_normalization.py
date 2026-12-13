"""Core advertising metrics are normalized before reaching SQL bindings."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from tts_erp_v2.plugin.ads import repository

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_unit]

_DECIMAL_FIELDS = (
    "mixed_real_cost",
    "onsite_roi2_shopping_value",
    "onsite_mixed_real_roi2_shopping",
)
_INTEGER_FIELD = "onsite_roi2_shopping_sku"
_METRIC_FIELDS = (*_DECIMAL_FIELDS, _INTEGER_FIELD)


class _RecordingSession:
    """Exercise the real repository call site without opening a database."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.commits = 0

    def execute(self, statement, parameters):
        sql = str(statement)
        self.calls.append((sql, deepcopy(parameters)))
        return SimpleNamespace(
            rowcount=1,
            first=lambda: None,
            scalar_one=lambda: None,
            all=lambda: [1] * (len(parameters) if isinstance(parameters, list) else 1),
        )

    def commit(self) -> None:
        self.commits += 1


def _fact_bindings(session: _RecordingSession) -> dict[str, Any]:
    sql, params = next(
        call for call in session.calls if "INSERT INTO plugin.ad_daily" in call[0]
    )
    assert sql
    return params[0] if isinstance(params, list) else params


def _raw_bindings(session: _RecordingSession) -> dict[str, Any]:
    _, params = next(
        call for call in session.calls if "INSERT INTO plugin.ad_raw_log" in call[0]
    )
    return params


def _write(rows: list[dict[str, Any]], session: _RecordingSession):
    return repository.upsert_daily_rows(
        session,
        seller_id="TEST_metric_seller",
        advertiser_id="TEST_metric_advertiser",
        endpoint="/oec_ads/shopping/v1/oec/stat/post_product_list",
        campaign_id="TEST_metric_campaign",
        day=date(2026, 11, 14),
        rows=rows,
        request_url="https://seller.example.test/analytics",
        request_body={"page": 1},
        response_status=200,
        response_body={"body": {"data": {"table": rows}}},
        created_at=datetime(2026, 11, 25, 9, 56, tzinfo=UTC),
        request_id="TEST_metric_request",
        source="tiktok-shop-data-sync",
    )


@pytest.mark.parametrize("placeholder", [None, "", " \t\r\n", "-", " - "])
def test_missing_metrics_bind_null_and_leave_raw_rows_unchanged(placeholder):
    rows = [
        {
            "product_id": "TEST_metric_product",
            **dict.fromkeys(_METRIC_FIELDS, placeholder),
        }
    ]
    original = deepcopy(rows)
    session = _RecordingSession()

    assert _write(rows, session) == 1

    metrics = _fact_bindings(session)
    assert {field: metrics[field] for field in _METRIC_FIELDS} == dict.fromkeys(
        _METRIC_FIELDS
    )
    assert rows == original
    assert session.commits == 1
    archived = json.loads(_raw_bindings(session)["response_body"])
    assert archived["body"]["data"]["table"] == original


def test_numeric_zero_remains_zero_with_typed_sql_bindings():
    row = {
        "product_id": "TEST_metric_zero",
        "mixed_real_cost": 0,
        "onsite_roi2_shopping_value": "0.0000",
        "onsite_mixed_real_roi2_shopping": 0.0,
        "onsite_roi2_shopping_sku": "0",
    }
    session = _RecordingSession()
    _write([row], session)

    bindings = _fact_bindings(session)
    for field in _DECIMAL_FIELDS:
        assert type(bindings[field]) is Decimal
        assert bindings[field] == Decimal(0)
    assert type(bindings[_INTEGER_FIELD]) is int
    assert bindings[_INTEGER_FIELD] == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" 1.2500 ", Decimal("1.2500")),
        ("1e-3", Decimal("0.001")),
        (-4.5, Decimal("-4.5")),
        ("9999999999999999.9999", Decimal("9999999999999999.9999")),
    ],
)
def test_decimal_metrics_are_parsed_without_binary_float_conversion(raw, expected):
    row = {"product_id": "TEST_metric_decimal", **dict.fromkeys(_DECIMAL_FIELDS, raw)}
    session = _RecordingSession()
    _write([row], session)
    for field in _DECIMAL_FIELDS:
        assert type(_fact_bindings(session)[field]) is Decimal
        assert _fact_bindings(session)[field] == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" 2 ", 2),
        ("2.0", 2),
        (2.0, 2),
        (str(2**63 - 1), 2**63 - 1),
        (-(2**63), -(2**63)),
    ],
)
def test_order_counts_are_exact_integers_within_bigint_range(raw, expected):
    session = _RecordingSession()
    _write([{"product_id": "TEST_metric_count", _INTEGER_FIELD: raw}], session)
    assert type(_fact_bindings(session)[_INTEGER_FIELD]) is int
    assert _fact_bindings(session)[_INTEGER_FIELD] == expected


@pytest.mark.parametrize("field", _METRIC_FIELDS)
@pytest.mark.parametrize(
    "invalid",
    [
        True,
        False,
        [],
        {},
        "not-a-number",
        "NaN",
        "Infinity",
        float("nan"),
        float("inf"),
    ],
)
def test_invalid_metrics_fail_explicitly_without_committing(field, invalid):
    session = _RecordingSession()
    row = {"product_id": "TEST_metric_invalid", field: invalid}
    with pytest.raises(ValueError, match=field):
        _write([row], session)
    assert session.commits == 0


@pytest.mark.parametrize("invalid", ["2.5", 2.5, str(2**63), -(2**63) - 1])
def test_fractional_or_overflowing_order_counts_do_not_truncate(invalid):
    session = _RecordingSession()
    with pytest.raises(ValueError, match=_INTEGER_FIELD):
        _write(
            [{"product_id": "TEST_metric_fraction", _INTEGER_FIELD: invalid}], session
        )
    assert session.commits == 0


@pytest.mark.parametrize("invalid", ["1e16", "-1e16", "9999999999999999.99999"])
def test_decimal_metrics_outside_column_range_fail_before_database_write(invalid):
    session = _RecordingSession()
    with pytest.raises(ValueError, match="mixed_real_cost"):
        _write(
            [{"product_id": "TEST_metric_overflow", "mixed_real_cost": invalid}],
            session,
        )
    assert session.commits == 0
