"""Retired collection prices have no execution, transport or storage surface."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

RETIRED_JOBS = (
    "miaoshou.common_collect_box",
    "miaoshou.sync_source_cost_to_master",
    "miaoshou.purchase_price_clean",
)
RETIRED_COLUMNS = {
    "source_unit_cost",
    "source_min_unit_cost",
    "source_max_unit_cost",
}
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("job_name", RETIRED_JOBS)
def test_retired_collection_job_rejected_before_database_setup(job_name):
    from tts_erp_v2.sync_worker.execution import run_scheduled_job_once
    from tts_erp_v2.sync_worker.registry import JOBS

    assert job_name not in JOBS
    factory = MagicMock(name="TEST_session_factory")
    with pytest.raises(KeyError, match="unknown job"):
        run_scheduled_job_once(job_name, session_factory=factory)
    factory.assert_not_called()


@pytest.mark.parametrize("job_name", RETIRED_JOBS)
def test_retired_collection_job_cannot_be_revived(
    api_client, readwrite_key, job_name, monkeypatch
):
    from tts_erp_v2.api.v2 import admin

    execute = MagicMock(name="TEST_no_upstream_execution")
    monkeypatch.setattr(admin, "run_scheduled_job_once", execute)
    headers = {"Authorization": f"Bearer {readwrite_key}"}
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
    execute.assert_not_called()


def test_retired_collection_jobs_absent_from_management_list(api_client, readwrite_key):
    response = api_client.get(
        "/v2/sync/jobs",
        headers={"Authorization": f"Bearer {readwrite_key}"},
    )
    assert response.status_code == 200, response.text
    names = {job["job_name"] for job in response.json()["jobs"]}
    assert names.isdisjoint(RETIRED_JOBS)
    assert len(names) == 18


@pytest.mark.parametrize("job_name", RETIRED_JOBS)
def test_retired_collection_implementation_is_absent(job_name):
    module = "tts_erp_v2.jobs." + job_name
    assert importlib.util.find_spec(module) is None


def test_retired_collection_entry_scripts_are_absent():
    assert not (ROOT / "scripts/oneoff_trigger_common_collect_box.py").exists()
    assert not (ROOT / "spu_daily.py").exists()


def test_product_openapi_has_no_listing_price(api_client):
    properties = api_client.app.openapi()["components"]["schemas"]["ChannelProductOut"][
        "properties"
    ]
    assert RETIRED_COLUMNS.isdisjoint(properties)
    assert {"unit_cost", "currency"} <= properties.keys()


def test_product_queries_do_not_read_listing_prices():
    from tts_erp_v2.api.v2.commerce import (
        SQL_GET_CHANNEL_PRODUCT,
        SQL_LIST_CHANNEL_PRODUCTS,
    )

    for query in (SQL_GET_CHANNEL_PRODUCT, SQL_LIST_CHANNEL_PRODUCTS):
        assert "procurement_products" not in query
        assert all(column not in query for column in RETIRED_COLUMNS)
        assert "manual_product_costs" in query
        assert "miaoshou.purchase_prices" not in query


def test_procurement_model_has_no_listing_price():
    from tts_erp_v2.db.models.procurement import ProcurementProduct

    columns = set(ProcurementProduct.__table__.columns.keys())
    assert columns.isdisjoint(RETIRED_COLUMNS)
    assert {"source_item_id", "source_item_url", "title"} <= columns


def test_drop_migration_preserves_shared_product_rows(db_engine):
    spec = importlib.util.spec_from_file_location(
        "TEST_retire_migration",
        ROOT / "alembic/versions/0090_retire_source_prices.py",
    )
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with db_engine.connect() as connection:
        transaction = connection.begin()
        try:
            with Operations.context(MigrationContext.configure(connection)):
                migration.downgrade()
                account = connection.execute(
                    text(
                        "INSERT INTO procurement.procurement_accounts (provider, external_account_id) "
                        "VALUES ('miaoshou', 'TEST_RETIRE_PRESERVE') RETURNING id"
                    )
                ).scalar_one()
                product = connection.execute(
                    text(
                        "INSERT INTO procurement.procurement_products "
                        "(procurement_account_id, external_product_id, title, source_item_id, "
                        "source_unit_cost, source_min_unit_cost, source_max_unit_cost) "
                        "VALUES (:account, 'TEST_RETIRE_PRODUCT', 'TEST keep metadata', "
                        "'TEST_OFFER', 12, 10, 14) RETURNING id"
                    ),
                    {"account": account},
                ).scalar_one()
                migration.upgrade()
            row = connection.execute(
                text(
                    "SELECT title, source_item_id FROM procurement.procurement_products WHERE id=:id"
                ),
                {"id": product},
            ).one()
            assert tuple(row) == ("TEST keep metadata", "TEST_OFFER")
            columns = {
                column["name"]
                for column in inspect(connection).get_columns(
                    "procurement_products",
                    schema="procurement",
                )
            }
            assert columns.isdisjoint(RETIRED_COLUMNS)
        finally:
            transaction.rollback()


def test_migrated_storage_keeps_products_and_effective_prices(db_engine):
    inspector = inspect(db_engine)
    assert inspector.has_table("procurement_products", schema="procurement")
    assert inspector.has_table("manual_product_costs", schema="procurement")
    assert inspector.has_table("purchase_prices", schema="miaoshou")
    columns = {
        column["name"]
        for column in inspector.get_columns(
            "procurement_products", schema="procurement"
        )
    }
    assert columns.isdisjoint(RETIRED_COLUMNS)
    assert {"source_item_id", "source_item_url", "title"} <= columns
