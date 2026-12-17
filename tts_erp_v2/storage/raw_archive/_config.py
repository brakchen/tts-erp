"""冷归档常量、错误类型、表描述与对象模型类型。"""


from __future__ import annotations


import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, BinaryIO, Protocol



log = logging.getLogger("tts_erp_v2.storage.raw_archive")


DEFAULT_BUCKET = "tts-erp-raw-archive"


BUCKET_ENV = "RAW_ARCHIVE_MINIO_BUCKET"


BATCH_SIZE_ENV = "RAW_COLD_ARCHIVE_BATCH_SIZE"


MAX_ROWS_ENV = "RAW_COLD_ARCHIVE_MAX_ROWS"


MAX_PAYLOAD_BYTES_ENV = "RAW_COLD_ARCHIVE_MAX_PAYLOAD_BYTES"


TMP_DIR_ENV = "RAW_COLD_ARCHIVE_TMPDIR"


PURGE_ALLOW_ENV = "RAW_COLD_ARCHIVE_ALLOW_PURGE"


PURGE_ALLOW_VALUE = "CONFIRM"


PURGE_CONFIRM_PHRASE = "PURGE_HOT_PAYLOADS"


DEFAULT_BATCH_SIZE = 50


MAX_BATCH_SIZE = 100


DEFAULT_MAX_ROWS = 500


MAX_MAX_ROWS = 1000


DEFAULT_MAX_PAYLOAD_BYTES = 8 * 1024 * 1024


MAX_PAYLOAD_BYTES = 16 * 1024 * 1024


JSON_CHUNK_SIZE = 64 * 1024


# Explicit phrase an operator must pass to the purge path.
# Keeping it here (not in logs) so tests and the CLI share one value.


class PurgeNotConfirmedError(RuntimeError):
    """Raised when the purge path is invoked without explicit confirmation."""


class ArchiveConfigError(RuntimeError):
    """Raised when the raw-archive bucket configuration is invalid."""


class PayloadTooLargeError(RuntimeError):
    """The SQL projection withheld a payload exceeding the decoding budget."""


@dataclass(frozen=True)
class ArchiveTable:
    """Catalog entry for one raw table the archiver may process."""

    key: str
    schema: str
    table: str
    payload_columns: tuple[str, ...]
    heat_window_days: int
    date_mode: str  # "captured_at" | "day_or_created_at"
    hash_column: str | None = None

    @property
    def qualified(self) -> str:
        return f'"{self.schema}"."{self.table}"'


# Miaoshou raw tables use captured_at (timezone-aware, indexed) as the
# UTC day for object keys — the same capture-time meaning as
# integration.raw_records and plugin.intercepted_requests. created_at is
# the insert clock and is only a fallback for ad_raw_log when day is null.


@dataclass(frozen=True)
class PendingMeta:
    id: int
    archive_date: date
    captured_at: datetime | None = None
    day: date | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class PayloadRow:
    id: int
    archive_date: date
    fields: dict[str, Any]
    payload_hash: str | None = None
    cold_object_key: str | None = None
    cold_etag: str | None = None
    heat_instant: datetime | None = None


@dataclass(frozen=True)
class ObjectPutResult:
    etag: str
    size: int
    metadata: dict[str, str]


class RawArchiveStore(Protocol):
    def bucket(self) -> str: ...

    def put_gzip(
        self, object_key: str, stream: BinaryIO, length: int, metadata: Mapping[str, str]
    ) -> ObjectPutResult: ...

    def get_bytes(self, object_key: str) -> bytes: ...

    def stat(self, object_key: str) -> dict[str, Any]: ...


# Buckets the archiver must never write to. Env value wins; otherwise the
# in-code default is used (MINIO_BUCKET has no implicit default).
_RESERVED_BUCKETS: tuple[tuple[str, str | None], ...] = (
    ("MINIO_BUCKET", None),
    ("MEDIA_MINIO_BUCKET", "tts-erp-media"),
    ("TIKTOK_PUBLISH_MINIO_BUCKET", "tiktok-video"),
    ("RUNNINGHUB_MINIO_BUCKET", "tts-erp-runninghub"),
)


def _reserved_bucket_names() -> dict[str, str]:
    reserved: dict[str, str] = {}
    for env_name, default in _RESERVED_BUCKETS:
        raw = os.environ.get(env_name, "").strip()
        if raw:
            reserved[env_name] = raw
        elif default:
            reserved[env_name] = default
    return reserved


def archive_bucket_name() -> str:
    bucket = os.environ.get(BUCKET_ENV, DEFAULT_BUCKET).strip() or DEFAULT_BUCKET
    if not bucket:
        raise ArchiveConfigError(f"{BUCKET_ENV} must not be empty")
    for env_name, reserved in _reserved_bucket_names().items():
        if bucket == reserved:
            raise ArchiveConfigError(
                f"raw archive must not reuse {env_name} bucket {reserved!r}"
            )
    return bucket


def clamp_batch_size(value: int | None = None) -> int:
    if value is None:
        value = _env_int(BATCH_SIZE_ENV, DEFAULT_BATCH_SIZE)
    return max(1, min(int(value), MAX_BATCH_SIZE))


def clamp_max_rows(value: int | None = None) -> int:
    if value is None:
        value = _env_int(MAX_ROWS_ENV, DEFAULT_MAX_ROWS)
    return max(1, min(int(value), MAX_MAX_ROWS))


def clamp_max_payload_bytes(value: int | None = None) -> int:
    if value is None:
        value = _env_int(MAX_PAYLOAD_BYTES_ENV, DEFAULT_MAX_PAYLOAD_BYTES)
    return max(1, min(int(value), MAX_PAYLOAD_BYTES))


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return int(raw)
