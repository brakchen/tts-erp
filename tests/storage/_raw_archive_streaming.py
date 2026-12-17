"""目录、CLI、流式上传与边界用例。"""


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
from unittest.mock import MagicMock

import pytest

from tts_erp_v2.jobs import raw_cold_archive as job
from tts_erp_v2.storage.raw_archive import (
    ARCHIVE_TABLES,
    DEFAULT_MAX_ROWS,
    MAX_MAX_ROWS,
    MAX_PAYLOAD_BYTES,
    MinioRawArchiveStore,
    ObjectPutResult,
    PayloadTooLargeError,
    PendingMeta,
    archive_tables,
    build_archive_document,
    build_object_key,
    canonical_json,
    clamp_max_payload_bytes,
    clamp_max_rows,
    gzip_bytes,
    purge_tables,
    sha256_hex,
    upload_row,
    write_archive_gzip,
)


from tests.storage._raw_archive_support import FakeRepo, FakeStore, _payload_row, _seed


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
