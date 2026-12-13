"""Exercise the internal comparison command against synthetic forecast pairs."""

from __future__ import annotations

import json
from contextlib import nullcontext
from decimal import Decimal

import pytest

from tests.analytics.test_forecast_audit import CUT, _sold
from tests.analytics.test_forecast_comparison import _pair
from tts_erp_v2.analytics.forecast_audit import __main__ as cli
from tts_erp_v2.analytics.forecast_audit import comparison
from tts_erp_v2.analytics.forecast_audit.repository import save_outcomes


def test_compare_empty_read_only_snapshot(capsys):
    cli.main(["compare", "--shop-pk", str(2**63 - 1), "--daily"])
    report = json.loads(capsys.readouterr().out)
    assert report["calculated_at"]
    assert report["summary"] is None
    assert report["daily"] == []


def test_compare_signed_coverage_and_limit(db_session, monkeypatch, capsys):
    first, shadow = _pair(db_session)
    second, _ = _pair(db_session, key="B")
    signed = first.orders[0]
    assert (
        save_outcomes(db_session, [_sold(signed, day=(first.cutoff_at - CUT).days + 1)])
        == 1
    )

    # Expose this test's uncommitted rows in the existing rollback transaction.
    monkeypatch.setattr(
        cli, "get_session_factory", lambda: lambda: nullcontext(db_session)
    )
    monkeypatch.setattr(
        comparison, "consistent_read_snapshot", lambda _: nullcontext(CUT)
    )
    cli.main(["compare"])
    report = json.loads(capsys.readouterr().out)
    assert "daily" not in report
    summary = report["summary"]
    assert summary["scope"] == "signed_all" and summary["shop_pk"] is None
    assert summary["incomplete_shop_days"] == 2
    assert summary["complete_shop_days"] == 0
    assert summary["v15_mae_cny"] is summary["v16_mae_cny"] is None

    cli.main(["compare", "--daily", "1"])
    report = json.loads(capsys.readouterr().out)
    assert report["summary"] == summary
    (day,) = report["daily"]
    assert day["shop_pk"] == signed.shop_pk < second.orders[0].shop_pk
    assert day["baseline_run_id"] == str(first.run_id)
    assert day["shadow_run_id"] == str(shadow.run_id)
    assert day["order_count"] == 3 and day["confirmed_count"] == 1
    assert day["unconfirmed_count"] == 2 and day["complete"] is False
    assert day["actual_cny"] is day["v16_abs_error_cny"] is None
    assert Decimal(day["matched_actual_cny"]) == 45
    assert "order_pk" not in day and "orders" not in day

    cli.main(
        [
            "compare",
            "--shop-pk",
            str(signed.shop_pk),
            "--scope",
            "signed_d14",
            "--daily",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    (day,) = report["daily"]
    assert day["shop_pk"] == report["summary"]["shop_pk"] == signed.shop_pk
    assert day["scope"] == "signed_d14" and day["complete"] is True
    assert day["order_count"] == day["confirmed_count"] == 1
    assert report["summary"]["complete_shop_days"] == 1
    for model in ("v15", "v16"):
        assert Decimal(report["summary"][f"{model}_mae_cny"]) == Decimal(
            day[f"{model}_abs_error_cny"]
        )


@pytest.mark.parametrize(
    "option,value",
    [("--daily", "0"), ("--daily", "101"), ("--shop-pk", "-1"), ("--scope", "orders")],
)
def test_compare_rejects_invalid_filters(option, value, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["compare", option, value])
    assert exc.value.code == 2
    assert option in capsys.readouterr().err
