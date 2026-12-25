"""MCP sync-job cursor index migration behavior."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError

from tts_erp_v2.db.models.integration import SyncJob

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

INDEX = "ix_sync_jobs_name_status_started_id"


def _migration():
    path = Path(__file__).parents[2] / "alembic/versions/0135_mcp_sync_jobs_index.py"
    spec = importlib.util.spec_from_file_location("TEST_mcp_sync_jobs_index", path)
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


def test_concurrent_index_retry_repairs_invalid_build(db_engine):
    job_name = "TEST_INVALID_MCP_INDEX"
    try:
        with db_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.execute(text(f"DROP INDEX CONCURRENTLY integration.{INDEX}"))
            connection.execute(
                SyncJob.__table__.insert(),
                [
                    {"job_name": job_name, "status": "succeeded"},
                    {"job_name": job_name, "status": "succeeded"},
                ],
            )
            with pytest.raises(IntegrityError):
                connection.execute(
                    text(
                        f"CREATE UNIQUE INDEX CONCURRENTLY {INDEX} "
                        "ON integration.sync_jobs (job_name)"
                    )
                )
            connection.rollback()
            assert (
                connection.execute(
                    text(
                        "SELECT indisvalid FROM pg_index "
                        f"WHERE indexrelid = 'integration.{INDEX}'::regclass"
                    )
                ).scalar_one()
                is False
            )

        _apply(db_engine)
        with db_engine.connect() as connection:
            oid, valid, unique = connection.execute(
                text(
                    "SELECT indexrelid, indisvalid, indisunique FROM pg_index "
                    f"WHERE indexrelid = 'integration.{INDEX}'::regclass"
                )
            ).one()
        assert valid and not unique

        _apply(db_engine)
        with db_engine.connect() as connection:
            assert (
                connection.execute(
                    text(f"SELECT 'integration.{INDEX}'::regclass::oid")
                ).scalar_one()
                == oid
            )

        _apply(db_engine, downgrade=True)
        with db_engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT count(*) FROM integration.sync_jobs WHERE job_name=:job"
                    ),
                    {"job": job_name},
                ).scalar_one()
                == 2
            )
    finally:
        with db_engine.begin() as connection:
            connection.execute(delete(SyncJob).where(SyncJob.job_name == job_name))
        _apply(db_engine)
