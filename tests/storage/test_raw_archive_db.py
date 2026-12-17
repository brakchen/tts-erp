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


@pytest.mark.parametrize(
    "counts,status",
    [
        ((0, 0, 0), "succeeded"),
        ((500, 500, 0), "succeeded"),
        ((500, 490, 10), "partial"),
        ((3, 0, 3), "failed"),
        ((2, 2, 1), "needs_review"),
    ],
)
def test_archive_queue(db_session, monkeypatch, counts, status):
    from sqlalchemy.orm import sessionmaker

    from tts_erp_v2.jobs import raw_cold_archive as job
    from tts_erp_v2.sync_worker import queue

    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    calls = []

    def upload(session):
        calls.append(session)
        return dict(
            zip(("rows_total", "rows_inserted", "rows_failed"), counts, strict=True)
        )

    monkeypatch.setattr(job, "run", upload)
    monkeypatch.setattr(job, "purge_tables", lambda *a, **kw: pytest.fail("purge"))
    monkeypatch.setattr(
        queue,
        "_enumerate_tiktok_shops",
        lambda *a, **kw: pytest.fail("shop enumeration"),
    )
    monkeypatch.setattr(
        queue.subprocess,
        "run",
        lambda cmd, check: queue.execute(factory, int(cmd[-1]), cmd[-2]),
    )
    rid = queue.submit(factory, job.JOB_NAME, "scheduled")
    queue.dispatch(factory, job.JOB_NAME)
    assert len(calls) == 1
    with factory() as s:
        assert s.execute(
            text(
                "select targets,status,successes,failures from integration.sync_runs where id=:id"
            ),
            {"id": rid},
        ).one() == (
            ["system"],
            status,
            int(status == "succeeded"),
            int(status == "failed"),
        )
        audit = s.execute(
            text("""select status,rows_total,rows_inserted,rows_failed,extra->>'queue_attempt'
          from integration.sync_jobs where job_name=:job and extra->>'queue_run_id'=:rid"""),
            {"job": job.JOB_NAME, "rid": str(rid)},
        ).one()
        assert audit == ("failed" if counts[2] else "succeeded", *counts, "1")


def test_queue_repairs_failed_pointer_without_second_put(db_session, monkeypatch):
    """Exercise the real archive loop and SQL transactions across two ticks."""
    import gzip
    from dataclasses import replace

    from sqlalchemy.orm import sessionmaker

    from tests.storage.test_raw_archive import FakeStore
    from tts_erp_v2.storage import raw_archive
    from tts_erp_v2.storage.raw_archive import _archive_tables
    from tts_erp_v2.sync_worker import queue

    table = replace(
        ARCHIVE_TABLES["raw_records"], schema="pg_temp", table="test_archive_tick"
    )
    # 归档循环在子模块里读取本模块全局 ARCHIVE_TABLES，patch 必须打在子模块上。
    monkeypatch.setattr(_archive_tables, "ARCHIVE_TABLES", {table.key: table})
    store = FakeStore()
    monkeypatch.setattr(raw_archive.MinioRawArchiveStore, "from_env", lambda: store)
    monkeypatch.setattr(
        queue.subprocess,
        "run",
        lambda cmd, check: queue.execute(factory, int(cmd[-1]), cmd[-2]),
    )
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    with factory.begin() as s:
        s.execute(
            text("""CREATE TEMP TABLE test_archive_tick (
            id bigint PRIMARY KEY, captured_at timestamptz, payload jsonb NOT NULL,
            payload_hash text, cold_object_key text, cold_bytes bigint, cold_etag text,
            cold_uploaded_at timestamptz,
            CONSTRAINT test_pointer_failure CHECK (id <> 2 OR cold_object_key IS NULL))""")
        )
        s.execute(
            text("""INSERT INTO test_archive_tick (id,captured_at,payload)
            SELECT i,now(),jsonb_build_object('TEST_id',i) FROM generate_series(1,3) AS i""")
        )

    name = "raw.cold_archive"
    for expected, counts in [("partial", (3, 2, 1)), ("succeeded", (1, 1, 0))]:
        rid = queue.submit(factory, name, "scheduled")
        queue.dispatch(factory, name)
        with factory.begin() as s:
            assert (
                s.scalar(
                    text("SELECT status FROM integration.sync_runs WHERE id=:id"),
                    {"id": rid},
                )
                == expected
            )
            assert (
                s.execute(
                    text("""SELECT rows_total,rows_inserted,rows_failed
                FROM integration.sync_jobs WHERE job_name=:name AND extra->>'queue_run_id'=:rid"""),
                    {"name": name, "rid": str(rid)},
                ).one()
                == counts
            )
            rows = s.execute(text("SELECT * FROM test_archive_tick ORDER BY id")).all()
            assert len(rows) == 3 and store.put_calls == 3
            for row in rows:
                assert row.payload == {"TEST_id": row.id}
                if row.id == 2 and expected == "partial":
                    assert row.cold_object_key is None
                    continue
                data, _, etag = store.objects[row.cold_object_key]
                assert (row.cold_bytes, row.cold_etag) == (len(data), etag)
                assert json.loads(gzip.decompress(data))["fields"] == {
                    "payload": row.payload
                }
            if expected == "partial":
                s.execute(
                    text(
                        "ALTER TABLE test_archive_tick DROP CONSTRAINT test_pointer_failure"
                    )
                )
