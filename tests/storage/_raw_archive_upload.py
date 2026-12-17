"""对象键/日期规则与上传、指针、失败重试用例。"""


from __future__ import annotations


import gzip
from datetime import UTC, date, datetime

import pytest

from tts_erp_v2.storage.raw_archive import (
    ARCHIVE_TABLES,
    DEFAULT_BATCH_SIZE,
    MAX_BATCH_SIZE,
    ArchiveConfigError,
    archive_bucket_name,
    archive_date_for,
    archive_tables,
    build_object_key,
    clamp_batch_size,
    load_payload_sql,
    pending_meta_sql,
    sha256_hex,
    upload_row,
)


from tests.storage._raw_archive_support import FakeRepo, FakeStore, _payload_row, _seed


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
