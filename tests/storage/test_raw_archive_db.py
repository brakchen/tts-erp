"""Exercise JSONB size gating in PostgreSQL before driver deserialization."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text

from tts_erp_v2.storage.raw_archive import (
    ARCHIVE_TABLES,
    ArchiveTable,
    PayloadTooLargeError,
    PendingMeta,
    SqlArchiveRepository,
    load_payload_sql,
)

pytestmark = [pytest.mark.layer_integration, pytest.mark.requires_db]


@pytest.mark.parametrize("source", ARCHIVE_TABLES.values(), ids=ARCHIVE_TABLES.keys())
def test_sql_withholds_toasted_oversized_bodies_and_preserves_small_rows(db_session, source):
    table = ArchiveTable(
        key="TEST_archive", schema="pg_temp", table="TEST_archive",
        payload_columns=source.payload_columns, heat_window_days=14,
        date_mode=source.date_mode, hash_column=source.hash_column,
    )
    payload_cols = ", ".join(f'"{col}" jsonb' for col in table.payload_columns)
    db_session.execute(text(
        f'CREATE TEMP TABLE "TEST_archive" (id bigint PRIMARY KEY, '
        f'captured_at timestamptz, day date, created_at timestamptz, '
        f'payload_hash text, cold_object_key text, {payload_cols})'
    ))
    names = ", ".join(f'"{col}"' for col in table.payload_columns)
    values = ", ".join(f'CAST(:{col} AS jsonb)' for col in table.payload_columns)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    for row_id, content in ((1, {"TEST_value": "小"}), (2, {"TEST_value": "中" * 100000})):
        db_session.execute(text(
            f'INSERT INTO "TEST_archive" (id, captured_at, day, created_at, {names}) '
            f'VALUES (:id, :now, :day, :now, {values})'
        ), {"id": row_id, "now": now, "day": now.date(), **{
            col: json.dumps(content, ensure_ascii=False) for col in table.payload_columns
        }})
    db_session.commit()

    # Prove the large value is compressed in storage, but the guard uses its
    # full text bytes and returns SQL NULL for every body before psycopg sees it.
    with db_session.begin():
        size = db_session.execute(text(
            f'SELECT pg_column_size("{table.payload_columns[0]}") '
            'FROM "TEST_archive" WHERE id = 2'
        )).scalar_one()
        withheld = db_session.execute(text(load_payload_sql(table)), {
            "id": 2, "max_payload_bytes": 4096,
        }).mappings().one()
    assert size < 4096
    assert withheld["payload_bytes"] > 300000
    assert all(withheld[col] is None for col in table.payload_columns)

    repo = SqlArchiveRepository()
    assert [r.id for r in repo.list_pending(db_session, table, 5, after_id=1)] == [2]
    small = repo.load_payload(db_session, table, PendingMeta(1, date(2026, 1, 1)), max_payload_bytes=4096)
    assert small.fields == {col: {"TEST_value": "小"} for col in table.payload_columns}
    with pytest.raises(PayloadTooLargeError, match="id=2"):
        repo.load_payload(db_session, table, PendingMeta(2, date(2026, 1, 1)), max_payload_bytes=4096)

    # The comparison is inclusive, and sums all body/header columns.
    exact = withheld["payload_bytes"]
    with pytest.raises(PayloadTooLargeError):
        repo.load_payload(db_session, table, PendingMeta(2, now.date()), max_payload_bytes=exact - 1)
    loaded = repo.load_payload(db_session, table, PendingMeta(2, now.date()), max_payload_bytes=exact)
    assert loaded.fields[table.payload_columns[0]]["TEST_value"] == "中" * 100000
