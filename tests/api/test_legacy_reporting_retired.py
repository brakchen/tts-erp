"""Retirement contract: no legacy execution/read surface; current costs stay live."""

from __future__ import annotations

import importlib.util
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from sqlalchemy import text

RETIRED_JOBS = ("reporting.cost_snapshots", "reporting.profit_daily")
RETIRED_PATHS = ("/v2/reporting/cost-snapshots", "/v2/reporting/profit-daily")


@pytest.mark.parametrize("path", RETIRED_PATHS)
def test_retired_reporting_routes_return_404(api_client, readonly_key, path):
    response = api_client.get(path, headers={"Authorization": f"Bearer {readonly_key}"})
    assert response.status_code == 404, response.text


def test_retired_reporting_contracts_absent_from_openapi(api_client):
    app = api_client.app
    assert isinstance(app, FastAPI)
    schema = app.openapi()
    assert not set(RETIRED_PATHS) & schema["paths"].keys()
    assert (
        not {"CostSnapshotOut", "ProfitDailyOut"}
        & schema["components"]["schemas"].keys()
    )
    assert (
        "calculation_version"
        not in schema["components"]["schemas"]["CoverageReport"]["properties"]
    )


def test_coverage_no_longer_exposes_snapshot_version(api_client, readonly_key):
    response = api_client.get(
        "/v2/reporting/coverage", headers={"Authorization": f"Bearer {readonly_key}"}
    )
    assert response.status_code == 200, response.text
    assert {
        "total_spus",
        "active_spus",
        "costed_spus",
        "missing_cost_spus",
    } <= response.json().keys()
    assert "calculation_version" not in response.json()


def test_coverage_sql_does_not_read_retained_snapshot_tables():
    from tts_erp_v2.api.v2.reporting import SQL_COVERAGE_REPORT

    assert "product_cost_snapshots" not in SQL_COVERAGE_REPORT
    assert "product_profit_daily" not in SQL_COVERAGE_REPORT
    assert "manual_product_costs" in SQL_COVERAGE_REPORT


@pytest.mark.parametrize("job_name", RETIRED_JOBS)
def test_retired_jobs_cannot_execute_or_create_sessions(job_name):
    from tts_erp_v2.sync_worker.execution import run_scheduled_job_once
    from tts_erp_v2.sync_worker.registry import JOBS

    assert len(JOBS) == 18
    assert job_name not in JOBS
    factory = MagicMock(name="TEST_session_factory")
    with pytest.raises(KeyError, match="unknown job"):
        run_scheduled_job_once(job_name, session_factory=factory)
    factory.assert_not_called()


@pytest.mark.parametrize("job_name", RETIRED_JOBS)
def test_admin_cannot_revive_retired_jobs(api_client, readwrite_key, job_name):
    headers = {
        "Authorization": f"Bearer {readwrite_key}",
        "X-Requested-With": "tts-erp",
    }
    for method, suffix, body in [
        ("POST", "trigger", {}),
        ("PATCH", "enabled", {"enabled": True}),
    ]:
        response = api_client.request(
            method,
            f"/v2/admin/sync-jobs/{job_name}/{suffix}",
            headers=headers,
            json=body,
        )
        assert response.status_code == 404, response.text


@pytest.mark.parametrize(
    "module",
    [
        "tts_erp_v2.jobs.reporting",
        "tts_erp_v2.reporting.cost_snapshots",
        "tts_erp_v2.reporting.profit_daily",
        "tts_erp_v2.reporting.coverage",
    ],
)
def test_retired_implementation_modules_are_absent(module):
    assert importlib.util.find_spec(module) is None


def test_retired_orm_mappings_are_not_runtime_exports():
    from tts_erp_v2.db import models
    from tts_erp_v2.db.base import Base

    assert not hasattr(models, "ProductCostSnapshot")
    assert not hasattr(models, "ProductProfitDaily")
    assert "reporting.product_cost_snapshots" not in Base.metadata.tables
    assert "reporting.product_profit_daily" not in Base.metadata.tables


def test_retained_historical_tables_are_not_dropped(db_engine):
    with db_engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT to_regclass('reporting.product_cost_snapshots'), "
                "to_regclass('reporting.product_profit_daily')"
            )
        ).one()
    assert all(value is not None for value in row)


def test_llm_context_does_not_promote_retired_reporting(api_client, readonly_key):
    response = api_client.get(
        "/v2/llm-context", headers={"Authorization": f"Bearer {readonly_key}"}
    )
    assert response.status_code == 200, response.text
    assert all(path not in response.text for path in RETIRED_PATHS)
    assert "prefer reading those over recomputing" not in response.text
    assert "/v2/analytics/spu-roi" in response.text
