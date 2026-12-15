"""Unit tests for the raw cold-archive uploader and default-off purge path."""

from __future__ import annotations

import gzip
import io
import json
import tracemalloc
import weakref
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from tts_erp_v2.jobs import raw_cold_archive as job
from tts_erp_v2.storage.minio_client import ObjectNotFound
from tts_erp_v2.storage.raw_archive import (
    ARCHIVE_TABLES,
    DEFAULT_BATCH_SIZE,
    DEFAULT_BUCKET,
    DEFAULT_MAX_ROWS,
    MAX_BATCH_SIZE,
    MAX_MAX_ROWS,
    MAX_PAYLOAD_BYTES,
    ArchiveConfigError,
    MinioRawArchiveStore,
    ObjectPutResult,
    PayloadRow,
    PayloadTooLargeError,
    PendingMeta,
    PurgeNotConfirmedError,
    SqlArchiveRepository,
    archive_bucket_name,
    archive_date_for,
    archive_tables,
    assert_purge_confirmed,
    build_archive_document,
    build_object_key,
    canonical_json,
    clamp_batch_size,
    clamp_max_payload_bytes,
    clamp_max_rows,
    gzip_bytes,
    load_payload_sql,
    pending_meta_sql,
    purge_tables,
    sha256_hex,
    upload_row,
    write_archive_gzip,
)

pytestmark = [pytest.mark.layer_unit]


class FakeStore:
    def __init__(self, bucket: str = DEFAULT_BUCKET) -> None:
        self._bucket = bucket
        self.objects: dict[str, tuple[bytes, dict[str, str], str]] = {}
        self.put_calls = 0
        self.fail_on_put = False
        self.fail_keys: set[str] = set()

    def bucket(self) -> str:
        return self._bucket

    def put_gzip(self, object_key, stream, length, metadata) -> ObjectPutResult:
        self.put_calls += 1
        if self.fail_on_put or object_key in self.fail_keys:
            raise RuntimeError("upload failed")
        data = stream.read()
        assert len(data) == length
        etag = sha256_hex(data)[:16]
        self.objects[object_key] = (data, dict(metadata), etag)
        return ObjectPutResult(etag=etag, size=len(data), metadata=dict(metadata))

    def get_bytes(self, object_key: str) -> bytes:
        return self.objects[object_key][0]

    def stat(self, object_key: str) -> dict[str, Any]:
        if object_key not in self.objects:
            raise ObjectNotFound(object_key)
        data, metadata, etag = self.objects[object_key]
        return {"size": len(data), "etag": etag, "content_type": "application/gzip", "metadata": metadata}


class FakeRepo(SqlArchiveRepository):
    def __init__(self) -> None:
        self.pending: dict[str, list[PendingMeta]] = {}
        self.payloads: dict[str, dict[int, PayloadRow]] = {}
        self.pointers: dict[str, dict[int, dict[str, Any]]] = {}
        self.nulled: list[tuple[str, int]] = []
        self.write_fail_ids: set[int] = set()
        self.write_zero_ids: set[int] = set()
        self.list_sql_seen: list[str] = []

    def list_pending(self, session, table, batch_size, *, after_id=0):
        self.list_sql_seen.append(pending_meta_sql(table))
        rows = sorted(
            (row for row in self.pending.get(table.key, []) if row.id > after_id),
            key=lambda row: row.id,
        )
        return rows[:batch_size]

    def load_payload(self, session, table, meta, *, max_payload_bytes):
        by_id = self.payloads.get(table.key, {})
        return by_id.get(meta.id)

    def write_pointer(self, session, table, *, row_id, object_key, etag, nbytes, uploaded_at):
        if row_id in self.write_fail_ids:
            raise RuntimeError("pointer write failed")
        if row_id in self.write_zero_ids:
            return 0
        self.pointers.setdefault(table.key, {})[row_id] = {
            "key": object_key,
            "etag": etag,
            "bytes": nbytes,
            "uploaded_at": uploaded_at,
        }
        # Once pointed, it is no longer pending.
        self.pending[table.key] = [
            meta for meta in self.pending.get(table.key, []) if meta.id != row_id
        ]
        return 1

    def list_purge_candidates(self, session, table, *, now, batch_size, after_id=0):
        rows = []
        for row in sorted(self.payloads.get(table.key, {}).values(), key=lambda item: item.id):
            if row.id <= after_id:
                continue
            pointer = self.pointers.get(table.key, {}).get(row.id)
            if not pointer:
                continue
            if (table.key, row.id) in self.nulled:
                continue
            rows.append(
                PayloadRow(
                    id=row.id,
                    archive_date=row.archive_date,
                    fields=row.fields,
                    payload_hash=row.payload_hash,
                    cold_object_key=pointer["key"],
                    cold_etag=pointer["etag"],
                    heat_instant=row.heat_instant or datetime(
                        row.archive_date.year,
                        row.archive_date.month,
                        row.archive_date.day,
                        tzinfo=UTC,
                    ),
                )
            )
        return rows[:batch_size]

    def null_payloads(self, session, table, *, row_id, object_key):
        self.nulled.append((table.key, row_id))
        return 1


def _payload_row(
    table_key: str,
    row_id: int,
    when: date,
    fields: dict[str, Any],
    *,
    payload_hash: str | None = None,
    heat_instant: datetime | None = None,
) -> PayloadRow:
    return PayloadRow(
        id=row_id,
        archive_date=when,
        fields=fields,
        payload_hash=payload_hash,
        heat_instant=heat_instant,
    )


def _seed(repo: FakeRepo, table_key: str, row: PayloadRow) -> None:
    repo.pending.setdefault(table_key, []).append(
        PendingMeta(id=row.id, archive_date=row.archive_date)
    )
    repo.payloads.setdefault(table_key, {})[row.id] = row


# ── object key / date rules ──────────────────────────────────────────


def test_object_key_uses_utc_day_and_table_name() -> None:
    assert (
        build_object_key("raw_records", 42, date(2026, 1, 5))
        == "raw-v1/raw_records/2026/01/05/42.json.gz"
    )


def test_raw_records_and_intercept_use_captured_at_utc() -> None:
    # 故意构造 naive 值：本用例验证归档按 UTC 而不是本机日历切天。
    naive = {"captured_at": datetime(2026, 3, 1, 20, 0, 0)}  # noqa: DTZ001
    aware = {"captured_at": datetime(2026, 3, 2, 1, 0, 0, tzinfo=UTC)}
    # Naive is treated as UTC, not as a local day.
    assert archive_date_for(ARCHIVE_TABLES["raw_records"], naive) == date(2026, 3, 1)
    assert archive_date_for(ARCHIVE_TABLES["intercepted_requests"], aware) == date(2026, 3, 2)


def test_ad_raw_log_prefers_day_then_created_at() -> None:
    table = ARCHIVE_TABLES["ad_raw_log"]
    assert archive_date_for(table, {"day": date(2026, 4, 9), "created_at": datetime(2026, 4, 10, tzinfo=UTC)}) == date(2026, 4, 9)
    assert archive_date_for(table, {"day": None, "created_at": datetime(2026, 4, 10, 3, tzinfo=UTC)}) == date(2026, 4, 10)


def test_miaoshou_tables_use_captured_at() -> None:
    row = {"captured_at": datetime(2026, 5, 20, 23, 30, tzinfo=UTC), "created_at": datetime(2026, 5, 21, tzinfo=UTC)}
    assert archive_date_for(ARCHIVE_TABLES["package_raw_records"], row) == date(2026, 5, 20)
    assert archive_date_for(ARCHIVE_TABLES["purchase_order_raw_records"], row) == date(2026, 5, 20)


def test_batch_size_clamped_between_one_and_one_hundred() -> None:
    assert clamp_batch_size(0) == 1
    assert clamp_batch_size(50) == 50
    assert clamp_batch_size(100) == MAX_BATCH_SIZE
    assert clamp_batch_size(500) == MAX_BATCH_SIZE
    assert clamp_batch_size(None) == DEFAULT_BATCH_SIZE


def test_pending_sql_does_not_select_jsonb_payloads() -> None:
    for key, table in ARCHIVE_TABLES.items():
        sql = pending_meta_sql(table)
        assert "cold_object_key IS NULL" in sql
        assert "ORDER BY id" in sql
        assert "LIMIT :limit" in sql
        for col in table.payload_columns:
            assert f'"{col}" IS NOT NULL' in sql
            # The SELECT list must not pull the jsonb body.
            select_list = sql.split("FROM", 1)[0]
            assert f'"{col}"' not in select_list, (key, sql)
        assert "jsonb" not in sql.lower()


def test_load_sql_restricts_to_given_ids() -> None:
    sql = load_payload_sql(ARCHIVE_TABLES["raw_records"])
    assert "WHERE id = :id" in sql
    assert '"payload"' in sql


# ── upload / pointer / failure ───────────────────────────────────────


def test_upload_writes_pointer_after_put_and_is_idempotent() -> None:
    repo = FakeRepo()
    store = FakeStore()
    table = ARCHIVE_TABLES["raw_records"]
    when = date(2026, 6, 1)
    row = _payload_row("raw_records", 7, when, {"payload": {"hello": "world"}})
    _seed(repo, "raw_records", row)
    session = object()

    first = archive_tables(session, store=store, repo=repo, tables=["raw_records"])
    assert first == {"rows_total": 1, "rows_inserted": 1, "rows_failed": 0}
    key = build_object_key("raw_records", 7, when)
    assert key in store.objects
    assert repo.pointers["raw_records"][7]["key"] == key

    # Repeat: no longer pending, but a direct retry reuses the verified object.
    _seed(repo, "raw_records", row)
    second = upload_row(table=table, row=row, store=store, session=session, repo=repo)
    assert second is True
    assert store.put_calls == 1
    assert list(store.objects) == [key]


def test_upload_failure_leaves_payload_and_skips_pointer() -> None:
    repo = FakeRepo()
    store = FakeStore()
    store.fail_on_put = True
    row = _payload_row("raw_records", 8, date(2026, 6, 2), {"payload": {"n": 1}})
    _seed(repo, "raw_records", row)
    result = archive_tables(object(), store=store, repo=repo, tables=["raw_records"])
    assert result["rows_failed"] == 1
    assert result["rows_inserted"] == 0
    assert repo.pointers == {}
    assert 8 in repo.payloads["raw_records"]


def test_pointer_write_failure_keeps_row_pending_for_retry() -> None:
    repo = FakeRepo()
    store = FakeStore()
    repo.write_fail_ids.add(9)
    row = _payload_row("ad_raw_log", 9, date(2026, 6, 3), {"request_body": {"q": 1}, "response_body": {"code": "0"}})
    _seed(repo, "ad_raw_log", row)
    result = archive_tables(object(), store=store, repo=repo, tables=["ad_raw_log"])
    assert result["rows_failed"] == 1
    assert "ad_raw_log" not in repo.pointers
    # The next tick must repair the pointer without a second upload.
    key = build_object_key("ad_raw_log", 9, date(2026, 6, 3))
    assert key in store.objects
    data, meta, _ = store.objects[key]
    legacy = data + gzip.compress(b"")
    store.objects[key] = (legacy, meta, sha256_hex(legacy)[:16])
    repo.write_fail_ids.clear()
    assert archive_tables(object(), store=store, repo=repo, tables=["ad_raw_log"])["rows_inserted"] == 1
    assert store.put_calls == 1
    data, _, etag = store.objects[key]
    pointer = repo.pointers["ad_raw_log"][9]
    assert (pointer["key"], pointer["etag"], pointer["bytes"]) == (key, etag, len(data))
    assert not repo.nulled


def test_archive_processes_only_requested_batch_size() -> None:
    repo = FakeRepo()
    store = FakeStore()
    for row_id in range(1, 6):
        row = _payload_row("raw_records", row_id, date(2026, 7, 1), {"payload": {"id": row_id}})
        _seed(repo, "raw_records", row)
    result = archive_tables(
        object(), store=store, repo=repo, tables=["raw_records"], batch_size=2, max_rows=2
    )
    assert result["rows_total"] == 2
    assert len(repo.pointers["raw_records"]) == 2


def test_default_bucket_is_private_raw_archive_not_media(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAW_ARCHIVE_MINIO_BUCKET", raising=False)
    monkeypatch.delenv("MEDIA_MINIO_BUCKET", raising=False)
    monkeypatch.delenv("TIKTOK_PUBLISH_MINIO_BUCKET", raising=False)
    monkeypatch.delenv("RUNNINGHUB_MINIO_BUCKET", raising=False)
    monkeypatch.setenv("MINIO_BUCKET", "tts-erp-spu-images")
    assert archive_bucket_name() == "tts-erp-raw-archive"
    monkeypatch.setenv("RAW_ARCHIVE_MINIO_BUCKET", "tts-erp-spu-images")
    with pytest.raises(ArchiveConfigError):
        archive_bucket_name()


@pytest.mark.parametrize(
    ("env_name", "default_or_value", "set_env"),
    [
        ("MEDIA_MINIO_BUCKET", "tts-erp-media", False),
        ("TIKTOK_PUBLISH_MINIO_BUCKET", "tiktok-video", False),
        ("RUNNINGHUB_MINIO_BUCKET", "tts-erp-runninghub", False),
        ("MEDIA_MINIO_BUCKET", "custom-media-bucket", True),
        ("TIKTOK_PUBLISH_MINIO_BUCKET", "custom-video-bucket", True),
        ("RUNNINGHUB_MINIO_BUCKET", "custom-runninghub-bucket", True),
    ],
)
def test_archive_bucket_rejects_reserved_buckets(
    monkeypatch: pytest.MonkeyPatch,
    env_name: str,
    default_or_value: str,
    set_env: bool,
) -> None:
    for name in (
        "RAW_ARCHIVE_MINIO_BUCKET",
        "MINIO_BUCKET",
        "MEDIA_MINIO_BUCKET",
        "TIKTOK_PUBLISH_MINIO_BUCKET",
        "RUNNINGHUB_MINIO_BUCKET",
    ):
        monkeypatch.delenv(name, raising=False)
    if set_env:
        monkeypatch.setenv(env_name, default_or_value)
    monkeypatch.setenv("RAW_ARCHIVE_MINIO_BUCKET", default_or_value)
    with pytest.raises(ArchiveConfigError, match=env_name):
        archive_bucket_name()


# ── purge confirmation and guards ────────────────────────────────────


def test_purge_without_confirmation_raises_and_does_not_null() -> None:
    repo = FakeRepo()
    store = FakeStore()
    with pytest.raises(PurgeNotConfirmedError):
        purge_tables(
            object(),
            store=store,
            repo=repo,
            confirm=False,
            confirm_phrase="",
            allow_env="",
        )
    assert repo.nulled == []


def test_purge_requires_phrase_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(PurgeNotConfirmedError):
        assert_purge_confirmed(confirm=True, confirm_phrase="PURGE_HOT_PAYLOADS", allow_env="")
    with pytest.raises(PurgeNotConfirmedError):
        assert_purge_confirmed(confirm=True, confirm_phrase="wrong", allow_env="CONFIRM")
    assert_purge_confirmed(
        confirm=True, confirm_phrase="PURGE_HOT_PAYLOADS", allow_env="CONFIRM"
    )


def test_purge_skips_rows_still_inside_heat_window() -> None:
    repo = FakeRepo()
    store = FakeStore()
    now = datetime(2026, 8, 20, tzinfo=UTC)
    # intercept window is 7 days; 3 days ago must not purge.
    when = date(2026, 8, 17)
    row = _payload_row(
        "intercepted_requests",
        11,
        when,
        {"request_headers": {"h": 1}, "request_body": {}, "response_headers": {}, "response_body": {}},
        heat_instant=datetime(2026, 8, 17, tzinfo=UTC),
    )
    _seed(repo, "intercepted_requests", row)
    assert archive_tables(object(), store=store, repo=repo, tables=["intercepted_requests"])["rows_inserted"] == 1
    result = purge_tables(
        object(),
        store=store,
        repo=repo,
        tables=["intercepted_requests"],
        now=now,
        confirm=True,
        confirm_phrase="PURGE_HOT_PAYLOADS",
        allow_env="CONFIRM",
    )
    assert result["rows_inserted"] == 0
    assert repo.nulled == []


def test_purge_skips_checksum_mismatch() -> None:
    repo = FakeRepo()
    store = FakeStore()
    now = datetime(2026, 9, 20, tzinfo=UTC)
    when = date(2026, 8, 1)
    row = _payload_row(
        "raw_records",
        12,
        when,
        {"payload": {"ok": True}},
        heat_instant=datetime(2026, 8, 1, tzinfo=UTC),
    )
    _seed(repo, "raw_records", row)
    archive_tables(object(), store=store, repo=repo, tables=["raw_records"])
    # Tamper with the hot payload after upload.
    repo.payloads["raw_records"][12] = _payload_row(
        "raw_records",
        12,
        when,
        {"payload": {"ok": False}},
        heat_instant=datetime(2026, 8, 1, tzinfo=UTC),
    )
    result = purge_tables(
        object(),
        store=store,
        repo=repo,
        tables=["raw_records"],
        now=now,
        confirm=True,
        confirm_phrase="PURGE_HOT_PAYLOADS",
        allow_env="CONFIRM",
    )
    assert result["rows_inserted"] == 0
    assert repo.nulled == []


def test_purge_nulls_only_when_pointer_hash_and_window_pass() -> None:
    repo = FakeRepo()
    store = FakeStore()
    now = datetime(2026, 9, 20, tzinfo=UTC)
    when = date(2026, 8, 1)
    payload = {"hello": "world"}
    from tts_erp_v2.storage.raw_archive import payload_column_hash

    row = _payload_row(
        "package_raw_records",
        13,
        when,
        {"payload": payload},
        payload_hash=payload_column_hash(payload),
        heat_instant=datetime(2026, 8, 1, tzinfo=UTC),
    )
    _seed(repo, "package_raw_records", row)
    archive_tables(object(), store=store, repo=repo, tables=["package_raw_records"])
    result = purge_tables(
        object(),
        store=store,
        repo=repo,
        tables=["package_raw_records"],
        now=now,
        confirm=True,
        confirm_phrase="PURGE_HOT_PAYLOADS",
        allow_env="CONFIRM",
    )
    assert result["rows_inserted"] == 1
    assert repo.nulled == [("package_raw_records", 13)]


def test_run_scheduled_never_calls_purge(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_run_job(session, *, job_name):
        class _Job:
            rows_total = 0
            rows_inserted = 0
            rows_failed = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        assert job_name == job.JOB_NAME
        return _Job()

    def fake_archive(*args, **kwargs):
        calls.append("archive")
        return {"rows_total": 0, "rows_inserted": 0, "rows_failed": 0}

    def fake_purge(*args, **kwargs):
        calls.append("purge")
        raise AssertionError("scheduled path must not purge")

    monkeypatch.setattr(job, "run_job", fake_run_job)
    monkeypatch.setattr(job, "archive_tables", fake_archive)
    monkeypatch.setattr(job, "purge_tables", fake_purge)
    monkeypatch.setattr(job, "MinioRawArchiveStore", type("S", (), {"from_env": staticmethod(lambda: FakeStore())}))

    result = job.run_scheduled(object())
    assert result["rows_total"] == 0
    assert calls == ["archive"]


def test_archive_document_hash_matches_fields() -> None:
    table = ARCHIVE_TABLES["raw_records"]
    fields = {"payload": {"a": 1, "b": 2}}
    body, digest = build_archive_document(table, 1, fields)
    assert digest == sha256_hex(canonical_json(fields))
    assert gzip_bytes(body).startswith(b"\x1f\x8b")


def test_all_five_tables_are_catalogued() -> None:
    assert set(ARCHIVE_TABLES) == {
        "raw_records",
        "ad_raw_log",
        "intercepted_requests",
        "package_raw_records",
        "purchase_order_raw_records",
    }
    assert ARCHIVE_TABLES["intercepted_requests"].heat_window_days == 7
    for key in ("raw_records", "ad_raw_log", "package_raw_records", "purchase_order_raw_records"):
        assert ARCHIVE_TABLES[key].heat_window_days == 14


def test_clamp_max_rows_has_hard_cap() -> None:
    assert clamp_max_rows(None) == DEFAULT_MAX_ROWS
    assert clamp_max_rows(0) == 1
    assert clamp_max_rows(500) == 500
    assert clamp_max_rows(1000) == MAX_MAX_ROWS
    assert clamp_max_rows(5000) == MAX_MAX_ROWS


def test_pointer_write_zero_rows_is_failure() -> None:
    repo = FakeRepo()
    store = FakeStore()
    repo.write_zero_ids.add(21)
    row = _payload_row("raw_records", 21, date(2026, 6, 4), {"payload": {"n": 1}})
    _seed(repo, "raw_records", row)
    result = archive_tables(object(), store=store, repo=repo, tables=["raw_records"])
    assert result == {"rows_total": 1, "rows_inserted": 0, "rows_failed": 1}
    assert repo.pointers == {}
    assert 21 in repo.payloads["raw_records"]


def test_purge_checksum_failure_does_not_block_later_rows() -> None:
    repo = FakeRepo()
    store = FakeStore()
    now = datetime(2026, 9, 20, tzinfo=UTC)
    when = date(2026, 8, 1)
    heat = datetime(2026, 8, 1, tzinfo=UTC)
    bad = _payload_row("raw_records", 31, when, {"payload": {"ok": True}}, heat_instant=heat)
    good = _payload_row("raw_records", 32, when, {"payload": {"ok": True}}, heat_instant=heat)
    _seed(repo, "raw_records", bad)
    _seed(repo, "raw_records", good)
    assert archive_tables(object(), store=store, repo=repo, tables=["raw_records"])["rows_inserted"] == 2
    repo.payloads["raw_records"][31] = _payload_row(
        "raw_records", 31, when, {"payload": {"ok": False}}, heat_instant=heat
    )
    result = purge_tables(
        object(),
        store=store,
        repo=repo,
        tables=["raw_records"],
        now=now,
        batch_size=1,
        confirm=True,
        confirm_phrase="PURGE_HOT_PAYLOADS",
        allow_env="CONFIRM",
    )
    assert result["rows_inserted"] == 1
    assert result["rows_failed"] == 1
    assert repo.nulled == [("raw_records", 32)]


def test_cli_purge_requires_destructive_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAW_COLD_ARCHIVE_ALLOW_PURGE", "CONFIRM")
    monkeypatch.setattr(job, "_session", lambda: MagicMock())
    called: list[dict] = []

    def fake_guard(**kwargs):
        called.append(kwargs)
        raise SystemExit(2)

    monkeypatch.setattr(
        "tts_erp_v2.api.deps.require_destructive_script_guard", fake_guard
    )

    def fail_purge(*args, **kwargs):
        raise AssertionError("purge_tables must not run when the prod guard refuses")

    monkeypatch.setattr(job, "purge_tables", fail_purge)
    with pytest.raises(SystemExit) as excinfo:
        job.main(
            [
                "purge",
                "--confirm-purge-payloads",
                "--confirm-phrase",
                "PURGE_HOT_PAYLOADS",
            ]
        )
    assert excinfo.value.code == 2
    assert called == [
        {
            "script_name": "raw_cold_archive_purge",
            "confirmation": True,
            "dangerous": True,
        }
    ]


def test_cli_upload_does_not_call_destructive_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    session = MagicMock()
    monkeypatch.setattr(job, "_session", lambda: session)
    monkeypatch.setattr(
        job,
        "run",
        lambda *args, **kwargs: {"rows_total": 0, "rows_inserted": 0, "rows_failed": 0},
    )

    def boom(**kwargs):
        raise AssertionError("upload must not call require_destructive_script_guard")

    monkeypatch.setattr(
        "tts_erp_v2.api.deps.require_destructive_script_guard", boom
    )
    assert job.main(["upload"]) == 0


@pytest.mark.parametrize("table_key", list(ARCHIVE_TABLES))
def test_streamed_document_is_byte_compatible_with_v1(table_key) -> None:
    fields = {
        "payload": {
            "z": [None, False, 1, 1.25, Decimal("1.230"), {"中": "引号\"\n\\"}],
            "a": datetime(2026, 1, 1, tzinfo=UTC),
            "empty": {},
            "string": "中𠮷" * 70000,
        }
    }
    table = ARCHIVE_TABLES[table_key]
    expected, expected_hash = build_archive_document(table, 1, fields)
    stream = io.BytesIO()
    actual_hash = write_archive_gzip(stream, table, 1, fields)
    assert actual_hash == expected_hash
    assert gzip.decompress(stream.getvalue()) == expected


def test_failed_first_page_does_not_block_later_pages_and_retries_next_run() -> None:
    repo, store = FakeRepo(), FakeStore()
    for row_id in range(1, 7):
        _seed(repo, "raw_records", _payload_row("raw_records", row_id, date(2026, 1, 1), {"payload": {"id": row_id}}))
    store.fail_keys = {build_object_key("raw_records", n, date(2026, 1, 1)) for n in (1, 2)}
    result = archive_tables(object(), store=store, repo=repo, tables=["raw_records"], batch_size=2)
    assert result == {"rows_total": 6, "rows_inserted": 4, "rows_failed": 2}
    assert store.put_calls == 6
    assert set(repo.pointers["raw_records"]) == {3, 4, 5, 6}
    store.fail_keys.clear()
    assert archive_tables(object(), store=store, repo=repo, tables=["raw_records"])["rows_inserted"] == 2


def test_oversized_or_broken_row_does_not_block_later_rows(caplog) -> None:
    class RejectingRepo(FakeRepo):
        def load_payload(self, session, table, meta, *, max_payload_bytes):
            if meta.id == 1:
                raise PayloadTooLargeError(f"id=1 bytes=999 limit={max_payload_bytes}")
            if meta.id == 2:
                raise ValueError("TEST_bad_row")
            return super().load_payload(session, table, meta, max_payload_bytes=max_payload_bytes)

    repo, store = RejectingRepo(), FakeStore()
    for n in range(1, 4):
        _seed(repo, "raw_records", _payload_row("raw_records", n, date(2026, 1, 1), {"payload": {"id": n}}))
    result = archive_tables(object(), store=store, repo=repo, tables=["raw_records"], batch_size=1, max_payload_bytes=100)
    assert result == {"rows_total": 3, "rows_inserted": 1, "rows_failed": 2}
    assert set(repo.pointers["raw_records"]) == {3}
    assert repo.nulled == []
    assert "bytes=999 limit=100" in caplog.text


def test_tables_rotate_before_first_table_backlog_consumes_budget() -> None:
    repo, store = FakeRepo(), FakeStore()
    for key in ("raw_records", "ad_raw_log"):
        for n in range(1, 5):
            _seed(repo, key, _payload_row(key, n, date(2026, 1, 1), {"payload": {"id": n}}))
    result = archive_tables(object(), store=store, repo=repo, tables=["raw_records", "ad_raw_log"], batch_size=2, max_rows=4)
    assert result["rows_inserted"] == 4
    assert set(repo.pointers["raw_records"]) == {1, 2}
    assert set(repo.pointers["ad_raw_log"]) == {1, 2}


def test_decoded_row_released_before_next_load() -> None:
    class EphemeralRepo(FakeRepo):
        last = None

        def load_payload(self, session, table, meta, *, max_payload_bytes):
            assert self.last is None or self.last() is None
            row = _payload_row(table.key, meta.id, meta.archive_date, {"payload": {"id": meta.id}})
            self.last = weakref.ref(row)
            return row

    repo, store = EphemeralRepo(), FakeStore()
    repo.pending["raw_records"] = [PendingMeta(n, date(2026, 1, 1)) for n in range(1, 4)]
    result = archive_tables(object(), store=store, repo=repo, tables=["raw_records"])
    assert result["rows_inserted"] == 3
    assert repo.last() is None


@pytest.mark.parametrize("fail_upload", [False, True])
def test_upload_closes_temporary_file_on_success_and_failure(monkeypatch, fail_upload) -> None:
    from tts_erp_v2.storage import raw_archive

    streams = []
    real_tempfile = raw_archive.tempfile.TemporaryFile

    def tracked_tempfile(**kwargs):
        stream = real_tempfile(**kwargs)
        streams.append(stream)
        return stream

    monkeypatch.setattr(raw_archive.tempfile, "TemporaryFile", tracked_tempfile)
    store, repo = FakeStore(), FakeRepo()
    store.fail_on_put = fail_upload
    row = _payload_row("raw_records", 1, date(2026, 1, 1), {"payload": {"id": 1}})
    assert upload_row(table=ARCHIVE_TABLES["raw_records"], row=row, store=store, session=object(), repo=repo) is not fail_upload
    assert len(streams) == 1 and streams[0].closed
    assert bool(repo.pointers) is not fail_upload


def test_serialization_or_disk_failure_leaves_hot_row_pending(monkeypatch) -> None:
    from tts_erp_v2.storage import raw_archive

    def no_disk(**kwargs):
        raise OSError("TEST_disk_full")

    monkeypatch.setattr(raw_archive.tempfile, "TemporaryFile", no_disk)
    repo, store = FakeRepo(), FakeStore()
    _seed(repo, "raw_records", _payload_row("raw_records", 1, date(2026, 1, 1), {"payload": {"id": 1}}))
    result = archive_tables(object(), store=store, repo=repo, tables=["raw_records"])
    assert result == {"rows_total": 1, "rows_inserted": 0, "rows_failed": 1}
    assert store.put_calls == 0 and not repo.pointers and not repo.nulled


def test_minio_archive_upload_bounds_multipart_buffers() -> None:
    client = MagicMock()
    client.stat.return_value = {"etag": "TEST_etag", "size": 3}
    stream = io.BytesIO(b"abc")
    put = MinioRawArchiveStore(client).put_gzip("TEST_key", stream, 3, {"fields-sha256": "TEST_hash"})
    client.put_stream.assert_called_once_with(
        "TEST_key", stream, 3, "application/gzip", metadata={"fields-sha256": "TEST_hash"},
        part_size=5 * 1024 * 1024, num_parallel_uploads=1,
    )
    assert put.size == 3


def test_payload_limit_configuration_cannot_exceed_hard_cap(monkeypatch) -> None:
    monkeypatch.setenv("RAW_COLD_ARCHIVE_MAX_PAYLOAD_BYTES", "1234")
    assert clamp_max_payload_bytes() == 1234
    assert clamp_max_payload_bytes(MAX_PAYLOAD_BYTES * 10) == MAX_PAYLOAD_BYTES
    assert clamp_max_payload_bytes(0) == 1


def test_large_array_compression_does_not_allocate_whole_document(tmp_path) -> None:
    # Build input before tracing: this check isolates serialization copies.
    fields = {"payload": ["TEST_" + "x" * 100 for _ in range(40000)]}
    with (tmp_path / "TEST_archive.gz").open("w+b") as stream:
        tracemalloc.start()
        try:
            write_archive_gzip(stream, ARCHIVE_TABLES["raw_records"], 1, fields)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 2 * 1024 * 1024, peak
        stream.seek(0)
        with gzip.GzipFile(fileobj=stream) as decoded:
            assert json.load(decoded)["fields"] == fields


def test_scheduled_partial_failure_is_visible_in_job_status(monkeypatch) -> None:
    audit = SimpleNamespace(status="running")

    @contextmanager
    def audit_job(*args, **kwargs):
        yield audit

    monkeypatch.setattr(job, "run_job", audit_job)
    monkeypatch.setattr(job, "run", lambda *args, **kwargs: {
        "rows_total": 2, "rows_inserted": 1, "rows_failed": 1,
    })
    assert job.run_scheduled(object())["rows_inserted"] == 1
    assert audit.status == "failed"
    assert audit.rows_total == 2 and audit.rows_inserted == 1 and audit.rows_failed == 1


@pytest.mark.parametrize("problem", ["hash", "id", "table", "size", "etag", "timeout", "post_put"])
def test_conflicting_archive_never_registered_or_overwritten(monkeypatch, problem):
    repo, store = FakeRepo(), FakeStore()
    key = "raw_records"
    row = _payload_row(key, 8, date(2026, 1, 1), {"payload": {"id": 8}})
    _seed(repo, key, row)

    def conflict(*args):
        if problem == "timeout":
            raise TimeoutError
        info = original(*args)
        if problem in {"size", "etag"}:
            info[problem] = 0 if problem == "size" else ""
        else:
            field = {
                "hash": "fields-sha256",
                "id": "archive-id",
                "table": "archive-table",
            }[problem]
            info["metadata"][field] = "wrong"
        return info

    original = store.stat
    if problem == "post_put":
        put = store.put_gzip

        def bad_put(*args):
            result = put(*args)
            return ObjectPutResult(result.etag, result.size, {})

        monkeypatch.setattr(store, "put_gzip", bad_put)
    else:
        if problem != "timeout":
            repo.write_fail_ids.add(8)
            archive_tables(object(), store=store, repo=repo, tables=[key])
            repo.write_fail_ids.clear()
        monkeypatch.setattr(store, "stat", conflict)
    result = archive_tables(object(), store=store, repo=repo, tables=[key])
    assert result["rows_failed"] == 1 and not repo.pointers and not repo.nulled
    assert store.put_calls == int(problem != "timeout")
