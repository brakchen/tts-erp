"""Covering-index behavior on the isolated PostgreSQL database."""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, inspect, text
from sqlalchemy.exc import IntegrityError

from tts_erp_v2.db.models import AdRawLog

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

INDEX = "ix_ad_raw_log_empty_observation"


def _migration():
    path = Path(__file__).parents[2] / "alembic/versions/0091_ad_observation_index.py"
    spec = importlib.util.spec_from_file_location("TEST_ad_observation_index", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _apply(db_engine, *, downgrade=False):
    migration = _migration()
    with db_engine.connect() as connection:
        context = MigrationContext.configure(connection)
        migration.op = Operations(context)
        with context.begin_transaction():
            (migration.downgrade if downgrade else migration.upgrade)()


def test_empty_observation_index_matches_model_and_covers_metadata(db_engine):
    actual = next(
        index
        for index in inspect(db_engine).get_indexes("ad_raw_log", schema="plugin")
        if index["name"] == INDEX
    )
    model = next(index for index in AdRawLog.__table__.indexes if index.name == INDEX)
    assert (
        actual["column_names"]
        == [column.name for column in model.columns]
        == ["seller_id", "endpoint", "kind", "day"]
    )
    assert (
        actual["dialect_options"]["postgresql_include"]
        == list(model.dialect_options["postgresql"]["include"])
        == ["advertiser_id", "campaign_id"]
    )
    predicate = actual["dialect_options"]["postgresql_where"]
    assert "empty_table_success IS TRUE" in predicate
    assert "campaign_id IS NOT NULL" in predicate
    assert "endpoint" not in predicate and "kind" not in predicate
    assert "response_body" not in str(actual)


def test_generic_prepared_observation_query_can_use_index_only_scan(db_engine):
    # Endpoint/kind partial predicates cannot match unknown generic-plan values.
    with db_engine.begin() as connection:
        connection.execute(text("SET LOCAL plan_cache_mode = force_generic_plan"))
        connection.execute(text("SET LOCAL enable_seqscan = off"))
        connection.execute(text("SET LOCAL enable_bitmapscan = off"))
        connection.execute(
            text("""
            PREPARE TEST_empty_observation (text, text, text, date) AS
            SELECT DISTINCT advertiser_id, campaign_id, day
            FROM plugin.ad_raw_log
            WHERE seller_id = $1 AND endpoint = $2 AND kind = $3 AND day <= $4
              AND campaign_id IS NOT NULL AND empty_table_success IS TRUE
        """)
        )
        try:
            plan = connection.execute(
                text("""
                EXPLAIN (FORMAT JSON) EXECUTE TEST_empty_observation(
                    'TEST_SELLER', 'TEST_ENDPOINT', 'daily', DATE '2026-12-01'
                )
            """)
            ).scalar_one()[0]["Plan"]
        finally:
            connection.execute(text("DEALLOCATE TEST_empty_observation"))

    def nodes(node):
        yield node
        for child in node.get("Plans", []):
            yield from nodes(child)

    assert any(
        node.get("Index Name") == INDEX and node["Node Type"] == "Index Only Scan"
        for node in nodes(plan)
    )


def test_concurrent_index_retry_repairs_invalid_build_without_changing_rows(db_engine):
    seller = "TEST_INVALID_OBSERVATION_INDEX"
    rows = [
        {
            "seller_id": seller,
            "advertiser_id": "TEST_ADV",
            "campaign_id": "TEST_CAMPAIGN",
            "endpoint": "TEST_ENDPOINT",
            "kind": "daily",
            "day": date(2026, 12, 1),
            "request_url": "https://example.invalid",
            "request_method": "POST",
            "empty_table_success": True,
        }
        for _ in range(2)
    ]
    try:
        with db_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.execute(text(f"DROP INDEX CONCURRENTLY plugin.{INDEX}"))
            connection.execute(AdRawLog.__table__.insert(), rows)
            with pytest.raises(IntegrityError):
                connection.execute(
                    text(
                        f"CREATE UNIQUE INDEX CONCURRENTLY {INDEX} "
                        "ON plugin.ad_raw_log (seller_id)"
                    )
                )
            connection.rollback()
            assert (
                connection.execute(
                    text(
                        "SELECT indisvalid FROM pg_index "
                        f"WHERE indexrelid = 'plugin.{INDEX}'::regclass"
                    )
                ).scalar_one()
                is False
            )

        _apply(db_engine)
        with db_engine.connect() as connection:
            oid, valid, unique = connection.execute(
                text(
                    "SELECT indexrelid, indisvalid, indisunique FROM pg_index "
                    f"WHERE indexrelid = 'plugin.{INDEX}'::regclass"
                )
            ).one()
        assert valid and not unique
        _apply(db_engine)
        with db_engine.connect() as connection:
            assert (
                connection.execute(
                    text(f"SELECT 'plugin.{INDEX}'::regclass::oid")
                ).scalar_one()
                == oid
            )
        _apply(db_engine, downgrade=True)
        with db_engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT count(*) FROM plugin.ad_raw_log WHERE seller_id = :seller"
                    ),
                    {"seller": seller},
                ).scalar_one()
                == 2
            )
    finally:
        with db_engine.begin() as connection:
            connection.execute(delete(AdRawLog).where(AdRawLog.seller_id == seller))
        _apply(db_engine)
