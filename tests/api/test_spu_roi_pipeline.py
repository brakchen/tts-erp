"""Real psycopg batching, snapshot and cleanup tests in the isolated runner."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import psycopg
import pytest
from psycopg.pq import PipelineStatus, TransactionStatus
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery, read_batch
from tts_erp_v2.analytics.spu_profitability._snapshot import consistent_read_snapshot

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


def test_batch_sends_all_queries_before_fetch_and_keeps_snapshot(db_engine):
    actions = []
    used_cursors = []

    class RecordingCursor(psycopg.Cursor):
        def execute(self, *args, **kwargs):
            actions.append("execute")
            used_cursors.append(self)
            assert self.connection.info.pipeline_status == PipelineStatus.ON
            return super().execute(*args, **kwargs)

        def fetchall(self):
            actions.append("fetch")
            return super().fetchall()

    at = datetime(2026, 12, 4, tzinfo=UTC)
    params = {"amount": Decimal("1.23456789"), "at": at, "ids": [1, 3], "nil": None}
    query = ReadQuery(
        text(
            "SELECT pg_backend_pid() AS pid, pg_current_snapshot()::text AS snapshot, "
            "current_setting('transaction_read_only') AS ro, "
            "current_setting('transaction_isolation') AS isolation, "
            "CAST(:amount AS numeric) AS amount, CAST(:at AS timestamptz) AS at, "
            "CAST(:ids AS bigint[]) AS ids, CAST(:nil AS text) AS nil, "
            "CAST(:amount AS numeric) * 2 AS doubled, 'TEST_100%' AS label"
        ),
        params,
    )
    with Session(db_engine) as session, consistent_read_snapshot(session):
        driver = session.connection().connection.driver_connection
        before = session.execute(
            text("SELECT pg_backend_pid(), pg_current_snapshot()::text")
        ).one()
        original_factory = driver.cursor_factory
        driver.cursor_factory = RecordingCursor
        try:
            rows = read_batch(session, {"first": query, "second": query})
        finally:
            driver.cursor_factory = original_factory
        assert actions == ["execute", "execute", "fetch", "fetch"]
        assert all(cursor.closed for cursor in used_cursors)
        assert driver.info.pipeline_status == PipelineStatus.OFF
        assert rows["first"] == rows["second"]
        row = rows["first"][0]
        assert (row["pid"], row["snapshot"]) == tuple(before)
        assert (row["ro"], row["isolation"]) == ("on", "repeatable read")
        assert row["amount"] == params["amount"]
        assert row["doubled"] == Decimal("2.46913578")
        assert row["at"] == at and row["ids"] == [1, 3] and row["nil"] is None
        assert row["label"] == "TEST_100%"


def test_batch_error_returns_no_partial_result_and_rolls_back_cleanly(db_engine):
    with Session(db_engine) as session, consistent_read_snapshot(session):
        driver = session.connection().connection.driver_connection
        with pytest.raises(psycopg.errors.DivisionByZero):
            read_batch(
                session,
                {
                    "first": ReadQuery(text("SELECT 1 AS value"), {}),
                    "bad": ReadQuery(
                        text("SELECT 1 / CAST(:zero AS int)"), {"zero": 0}
                    ),
                    "last": ReadQuery(text("SELECT 2 AS value"), {}),
                },
            )
        assert driver.info.pipeline_status == PipelineStatus.OFF
        assert driver.info.transaction_status == TransactionStatus.INERROR
        session.rollback()
        assert session.execute(text("SELECT 42")).scalar_one() == 42


def test_batch_discards_closed_connection(db_engine):
    with Session(db_engine) as session, consistent_read_snapshot(session):
        connection = session.connection()
        connection.connection.driver_connection.close()
        with pytest.raises(psycopg.OperationalError):
            read_batch(session, {"first": ReadQuery(text("SELECT 1"), {})})
        assert connection.invalidated
        session.rollback()
        assert session.execute(text("SELECT 42")).scalar_one() == 42


def test_empty_batch_does_not_start_transaction(db_engine):
    with Session(db_engine) as session:
        assert read_batch(session, {}) == {}
        assert not session.in_transaction()
