"""Batch independent PostgreSQL reads on the caller's snapshot connection.

Uses the existing psycopg >=3.3 dependency (LGPL-3.0):
https://www.psycopg.org/psycopg3/docs/advanced/pipeline.html
SQLAlchemy retains connection, transaction and pool ownership. Only untyped
static TextClause fact queries belong here; ORM/entity reads stay with Session.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any, cast

import psycopg
from psycopg.rows import dict_row
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause


@dataclass(frozen=True)
class ReadQuery:
    statement: TextClause
    params: Mapping[str, Any]


def read_batch(
    session: Session, queries: Mapping[str, ReadQuery]
) -> dict[str, list[dict[str, Any]]]:
    """Send a dependency-ready batch before reading any of its results.

    The caller already owns a read-only repeatable-read snapshot. Never open,
    commit or roll back another transaction here, and never return partial data
    if a statement fails. Cursors close on both success and failure; the caller
    rolls back a failed transaction through the usual request Session cleanup.
    """
    if not queries:
        return {}
    connection = session.connection()
    driver = cast(psycopg.Connection[Any], connection.connection.driver_connection)
    # Compile binds with SQLAlchemy's psycopg dialect: repeated names, casts and
    # literal percent signs must retain driver parameter binding, never inline.
    compiled = {}
    for name, query in queries.items():
        statement = query.statement.compile(dialect=connection.dialect)
        compiled[name] = (str(statement), statement.construct_params(query.params))
    try:
        with ExitStack() as cursors:
            pending = {}
            with driver.pipeline():
                for name, (statement, params) in compiled.items():
                    cursor = cursors.enter_context(driver.cursor(row_factory=dict_row))
                    cursor.execute(statement, params)
                    pending[name] = cursor
            # Exiting the pipeline synchronizes once, with every result buffered.
            return {name: cursor.fetchall() for name, cursor in pending.items()}
    except psycopg.Error as exc:
        # Raw-driver disconnects bypass SQLAlchemy's execute error handler.
        # Discard a dead pooled connection rather than returning it to the pool.
        if driver.closed:
            connection.invalidate(exc)
        raise
