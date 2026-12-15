"""Cold-archive raw payloads to a private MinIO bucket.

Uploads gzipped JSON for five raw tables and writes cold-store pointers
afterwards. Emptying (NULLing) hot payloads is a separate, default-off
step that requires explicit confirmation. The scheduled job never purges.

Object key layout::

    raw-v1/{table}/{yyyy}/{mm}/{dd}/{id}.json.gz

This module does not create the bucket, does not write to the media or
publish buckets, and never issues presigned or public URLs for raw objects.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import logging
import os
import tempfile
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, BinaryIO, Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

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


ARCHIVE_TABLES: dict[str, ArchiveTable] = {
    "raw_records": ArchiveTable(
        key="raw_records",
        schema="integration",
        table="raw_records",
        payload_columns=("payload",),
        heat_window_days=14,
        date_mode="captured_at",
        hash_column="payload_hash",
    ),
    "ad_raw_log": ArchiveTable(
        key="ad_raw_log",
        schema="plugin",
        table="ad_raw_log",
        payload_columns=("request_body", "response_body"),
        heat_window_days=14,
        date_mode="day_or_created_at",
    ),
    "intercepted_requests": ArchiveTable(
        key="intercepted_requests",
        schema="plugin",
        table="intercepted_requests",
        payload_columns=(
            "request_headers",
            "request_body",
            "response_headers",
            "response_body",
        ),
        heat_window_days=7,
        date_mode="captured_at",
    ),
    "package_raw_records": ArchiveTable(
        key="package_raw_records",
        schema="miaoshou",
        table="package_raw_records",
        payload_columns=("payload",),
        heat_window_days=14,
        date_mode="captured_at",
        hash_column="payload_hash",
    ),
    "purchase_order_raw_records": ArchiveTable(
        key="purchase_order_raw_records",
        schema="miaoshou",
        table="purchase_order_raw_records",
        payload_columns=("payload",),
        heat_window_days=14,
        date_mode="captured_at",
        hash_column="payload_hash",
    ),
}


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


def to_utc_date(value: date | datetime | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC).date()
    return value


def to_utc_datetime(value: date | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime(value.year, value.month, value.day, tzinfo=UTC)


def archive_date_for(table: ArchiveTable, row: Mapping[str, Any]) -> date | None:
    if table.date_mode == "day_or_created_at":
        day = to_utc_date(row.get("day"))
        if day is not None:
            return day
        return to_utc_date(row.get("created_at"))
    return to_utc_date(row.get("captured_at"))


def heat_instant_for(table: ArchiveTable, row: Mapping[str, Any]) -> datetime | None:
    """Instant used to decide whether the row has left the hot window."""
    if table.date_mode == "day_or_created_at" and row.get("day") is not None:
        return to_utc_datetime(row.get("day"))
    if table.date_mode == "day_or_created_at":
        return to_utc_datetime(row.get("created_at"))
    return to_utc_datetime(row.get("captured_at"))


def build_object_key(table_key: str, row_id: int, when: date) -> str:
    return (
        f"raw-v1/{table_key}/"
        f"{when.year:04d}/{when.month:02d}/{when.day:02d}/"
        f"{row_id}.json.gz"
    )


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"cannot JSON-encode {type(value).__name__}")


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def payload_column_hash(payload: Any) -> str:
    """Match existing payload_hash convention (default json separators)."""
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=_json_default)
    return sha256_hex(canonical.encode("utf-8"))


def gzip_bytes(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, compresslevel=9) as gz:
        gz.write(data)
    return buf.getvalue()


def gunzip_bytes(data: bytes) -> bytes:
    return gzip.decompress(data)


def build_archive_document(table: ArchiveTable, row_id: int, fields: Mapping[str, Any]) -> tuple[bytes, str]:
    fields_json = canonical_json(dict(fields))
    fields_sha256 = sha256_hex(fields_json)
    document = {
        "v": 1,
        "schema": table.schema,
        "table": table.table,
        "id": row_id,
        "fields_sha256": fields_sha256,
        "fields": dict(fields),
    }
    return canonical_json(document), fields_sha256


def write_archive_gzip(
    stream: BinaryIO, table: ArchiveTable, row_id: int, fields: Mapping[str, Any]
) -> str:
    """Write the existing canonical raw-v1 document without whole-document copies.

    fields sorts before the other envelope keys, so hash and compress it once,
    then append its digest. JSONEncoder.iterencode is the stdlib streaming API:
    https://docs.python.org/3.13/library/json.html#json.JSONEncoder.iterencode
    """
    encoder = json.JSONEncoder(
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_json_default
    )
    digest = hashlib.sha256()
    buffer = bytearray()
    with gzip.GzipFile(fileobj=stream, mode="wb", mtime=0, compresslevel=6) as compressed:
        compressed.write(b'{"fields":')
        for part in encoder.iterencode(dict(fields)):
            # iterencode may emit one entire string value; do not also make a
            # full UTF-8 copy. The SQL guard bounds the decoded value itself.
            for offset in range(0, len(part), JSON_CHUNK_SIZE):
                buffer.extend(part[offset : offset + JSON_CHUNK_SIZE].encode("utf-8"))
                if len(buffer) >= JSON_CHUNK_SIZE:
                    digest.update(buffer)
                    compressed.write(buffer)
                    buffer.clear()
        if buffer:
            digest.update(buffer)
            compressed.write(buffer)
        fields_sha256 = digest.hexdigest()
        tail = canonical_json(
            {
                "fields_sha256": fields_sha256,
                "id": row_id,
                "schema": table.schema,
                "table": table.table,
                "v": 1,
            }
        )
        compressed.write(b",")
        compressed.write(tail[1:])
    return fields_sha256


def normalize_etag(etag: str | None) -> str:
    if not etag:
        return ""
    return str(etag).strip().strip('"')


def normalize_metadata(metadata: Mapping[str, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in dict(metadata or {}).items():
        name = str(key).lower().removeprefix("x-amz-meta-")
        out[name] = "" if value is None else str(value)
    return out


def pending_meta_sql(table: ArchiveTable) -> str:
    """Id + date columns only — never the jsonb payloads."""
    if table.date_mode == "day_or_created_at":
        date_cols = "id, day, created_at"
    else:
        date_cols = "id, captured_at"
    present = " OR ".join(f'"{col}" IS NOT NULL' for col in table.payload_columns)
    return (
        f"SELECT {date_cols} FROM {table.qualified} "
        f"WHERE cold_object_key IS NULL AND ({present}) AND id > :after_id "
        f"ORDER BY id LIMIT :limit"
    )


def load_payload_sql(table: ArchiveTable) -> str:
    """Gate the actual uncompressed JSON text size before driver decoding.

    Materialization and CASE use one snapshot; a separate preflight SELECT
    would race updates and pg_column_size can undercount toasted JSONB.
    """
    cols = ["id"]
    if table.date_mode == "day_or_created_at":
        cols.extend(["day", "created_at"])
    else:
        cols.append("captured_at")
    if table.hash_column:
        cols.append(f'"{table.hash_column}"')
    metadata = ", ".join(cols)
    payloads = ", ".join(f'"{col}"' for col in table.payload_columns)
    nbytes = " + ".join(
        f'coalesce(octet_length("{col}"::text), 0)::bigint' for col in table.payload_columns
    )
    bounded_payloads = ", ".join(
        f'CASE WHEN payload_bytes <= :max_payload_bytes THEN "{col}" END AS "{col}"'
        for col in table.payload_columns
    )
    return (
        f"WITH sized AS MATERIALIZED ("
        f"SELECT {metadata}, {payloads}, ({nbytes}) AS payload_bytes "
        f"FROM {table.qualified} WHERE id = :id AND cold_object_key IS NULL) "
        f"SELECT {metadata}, {bounded_payloads}, payload_bytes FROM sized"
    )


def write_pointer_sql(table: ArchiveTable) -> str:
    return (
        f"UPDATE {table.qualified} "
        f"SET cold_object_key = :key, cold_etag = :etag, "
        f"cold_bytes = :nbytes, cold_uploaded_at = :uploaded_at "
        f"WHERE id = :id AND (cold_object_key IS NULL OR cold_object_key = :key)"
    )


def purge_candidate_sql(table: ArchiveTable) -> str:
    if table.date_mode == "day_or_created_at":
        date_cols = "id, day, created_at"
        heat_pred = (
            "((day IS NOT NULL AND day <= :cutoff_date) "
            "OR (day IS NULL AND created_at < :cutoff_ts))"
        )
    else:
        date_cols = "id, captured_at"
        heat_pred = "captured_at < :cutoff_ts"
    present = " OR ".join(f'"{col}" IS NOT NULL' for col in table.payload_columns)
    payload_cols = ", ".join(f'"{col}"' for col in table.payload_columns)
    hash_col = f', "{table.hash_column}"' if table.hash_column else ""
    return (
        f"SELECT {date_cols}, {payload_cols}{hash_col}, "
        f"cold_object_key, cold_etag, cold_bytes, cold_uploaded_at "
        f"FROM {table.qualified} "
        f"WHERE cold_object_key IS NOT NULL AND ({present}) AND ({heat_pred}) "
        f"AND id > :after_id "
        f"ORDER BY id LIMIT :limit"
    )


def null_payload_sql(table: ArchiveTable) -> str:
    assignments = ", ".join(f'"{col}" = NULL' for col in table.payload_columns)
    return (
        f"UPDATE {table.qualified} "
        f"SET {assignments} "
        f"WHERE id = :id AND cold_object_key = :key"
    )


def _row_has_payload(table: ArchiveTable, row: Mapping[str, Any]) -> bool:
    return any(row.get(col) is not None for col in table.payload_columns)


def fields_from_row(table: ArchiveTable, row: Mapping[str, Any]) -> dict[str, Any]:
    return {col: row.get(col) for col in table.payload_columns}


class SqlArchiveRepository:
    """Short-transaction access to the five raw tables via catalog SQL."""

    def list_pending(
        self, session: Session, table: ArchiveTable, batch_size: int, *, after_id: int = 0
    ) -> list[PendingMeta]:
        sql = text(pending_meta_sql(table))
        with session.begin():
            rows = session.execute(sql, {"limit": batch_size, "after_id": after_id}).mappings().all()
        pending: list[PendingMeta] = []
        for row in rows:
            when = archive_date_for(table, row)
            if when is None:
                log.warning(
                    "raw archive skip row without date table=%s id=%s",
                    table.key,
                    row.get("id"),
                )
                continue
            pending.append(
                PendingMeta(
                    id=int(row["id"]),
                    archive_date=when,
                    captured_at=row.get("captured_at"),
                    day=row.get("day"),
                    created_at=row.get("created_at"),
                )
            )
        return pending

    def load_payload(
        self, session: Session, table: ArchiveTable, meta: PendingMeta, *, max_payload_bytes: int
    ) -> PayloadRow | None:
        sql = text(load_payload_sql(table))
        with session.begin():
            row = session.execute(
                sql, {"id": meta.id, "max_payload_bytes": max_payload_bytes}
            ).mappings().one_or_none()
        if row is None:
            return None
        if row["payload_bytes"] > max_payload_bytes:
            raise PayloadTooLargeError(
                f"table={table.key} id={meta.id} bytes={row['payload_bytes']} "
                f"limit={max_payload_bytes}"
            )
        if not _row_has_payload(table, row):
            return None
        hash_value = row.get(table.hash_column) if table.hash_column else None
        return PayloadRow(
            id=int(row["id"]),
            archive_date=meta.archive_date,
            fields=fields_from_row(table, row),
            payload_hash=str(hash_value) if hash_value else None,
            heat_instant=heat_instant_for(table, {**meta.__dict__, **dict(row)}),
        )

    def write_pointer(
        self,
        session: Session,
        table: ArchiveTable,
        *,
        row_id: int,
        object_key: str,
        etag: str,
        nbytes: int,
        uploaded_at: datetime,
    ) -> int:
        sql = text(write_pointer_sql(table))
        with session.begin():
            result = session.execute(
                sql,
                {
                    "id": row_id,
                    "key": object_key,
                    "etag": etag,
                    "nbytes": nbytes,
                    "uploaded_at": uploaded_at,
                },
            )
            return int(result.rowcount or 0)

    def list_purge_candidates(
        self,
        session: Session,
        table: ArchiveTable,
        *,
        now: datetime,
        batch_size: int,
        after_id: int = 0,
    ) -> list[PayloadRow]:
        cutoff = now - timedelta(days=table.heat_window_days)
        sql = text(purge_candidate_sql(table))
        with session.begin():
            rows = session.execute(
                sql,
                {
                    "limit": batch_size,
                    "cutoff_ts": cutoff,
                    "cutoff_date": cutoff.date(),
                    "after_id": after_id,
                },
            ).mappings().all()
        out: list[PayloadRow] = []
        for row in rows:
            when = archive_date_for(table, row)
            if when is None:
                continue
            hash_value = row.get(table.hash_column) if table.hash_column else None
            out.append(
                PayloadRow(
                    id=int(row["id"]),
                    archive_date=when,
                    fields=fields_from_row(table, row),
                    payload_hash=str(hash_value) if hash_value else None,
                    cold_object_key=row.get("cold_object_key"),
                    cold_etag=row.get("cold_etag"),
                    heat_instant=heat_instant_for(table, row),
                )
            )
        return out

    def null_payloads(
        self,
        session: Session,
        table: ArchiveTable,
        *,
        row_id: int,
        object_key: str,
    ) -> int:
        sql = text(null_payload_sql(table))
        with session.begin():
            result = session.execute(sql, {"id": row_id, "key": object_key})
            return int(result.rowcount or 0)


class MinioRawArchiveStore:
    """Bind the shared MinioClient to the private raw-archive bucket."""

    def __init__(self, client: Any) -> None:
        self._client = client

    @classmethod
    def from_env(cls) -> MinioRawArchiveStore:
        from tts_erp_v2.storage.minio_client import MinioClient

        return cls(MinioClient.from_env().with_bucket(archive_bucket_name()))

    def bucket(self) -> str:
        return self._client.bucket

    def put_gzip(
        self, object_key: str, stream: BinaryIO, length: int, metadata: Mapping[str, str]
    ) -> ObjectPutResult:
        self._client.put_stream(
            object_key,
            stream,
            length,
            "application/gzip",
            metadata=dict(metadata),
            part_size=5 * 1024 * 1024,
            num_parallel_uploads=1,
        )
        info = self._client.stat(object_key)
        return ObjectPutResult(
            etag=normalize_etag(info.get("etag")),
            size=int(info["size"]),
            metadata=normalize_metadata(info.get("metadata")),
        )

    def get_bytes(self, object_key: str) -> bytes:
        return self._client.get_bytes(object_key)

    def stat(self, object_key: str) -> dict[str, Any]:
        info = self._client.stat(object_key)
        return {
            **info,
            "etag": normalize_etag(info.get("etag")),
            "metadata": normalize_metadata(info.get("metadata")),
        }


def _ensure_archive_object(
    store: RawArchiveStore,
    key: str,
    stream: BinaryIO,
    length: int,
    metadata: dict[str, str],
) -> ObjectPutResult:
    """Repair missing pointers only when the existing object matches this row."""
    from tts_erp_v2.storage.minio_client import ObjectNotFound

    try:
        info = store.stat(key)
    except ObjectNotFound:
        result = store.put_gzip(key, stream, length, metadata)
    else:
        result = ObjectPutResult(
            etag=normalize_etag(info.get("etag")),
            size=int(info["size"]),
            metadata=normalize_metadata(info.get("metadata")),
        )
        # Legacy gzip encoders can produce different lengths for identical content.
        if result.size != length and 0 < result.size <= length * 2 + 1024:
            import io

            existing = store.get_bytes(key)
            if len(existing) != result.size:
                raise ValueError("raw archive length mismatch")
            stream.seek(0)
            with gzip.GzipFile(fileobj=io.BytesIO(existing)) as old, gzip.GzipFile(fileobj=stream) as new:
                while True:
                    chunk = new.read(65536)
                    if old.read(65536) != chunk:
                        raise ValueError("raw archive content mismatch")
                    if not chunk:
                        break
            length = result.size
    if not result.etag or result.size != length or any(
        result.metadata.get(field) != value for field, value in metadata.items()
    ):
        raise ValueError("raw archive object does not match the expected row")
    return result


def upload_row(
    *,
    table: ArchiveTable,
    row: PayloadRow,
    store: RawArchiveStore,
    session: Session,
    repo: SqlArchiveRepository,
    now: datetime | None = None,
) -> bool:
    """Upload one row outside a PG transaction, then write the pointer.

    Returns True when the pointer was written. Failures leave the hot
    payload in place for a later retry. The same id always uses the same
    object key, so a retry can verify an existing object without overwriting it.
    """
    object_key = build_object_key(table.key, row.id, row.archive_date)
    try:
        # Always file-backed: a spooled buffer still makes large records occupy
        # RAM until rollover. Context cleanup also covers disk/upload failures.
        with tempfile.TemporaryFile(dir=os.environ.get(TMP_DIR_ENV) or None) as compressed:
            fields_sha256 = write_archive_gzip(compressed, table, row.id, row.fields)
            length = compressed.tell()
            compressed.seek(0)
            metadata = {
                "fields-sha256": fields_sha256,
                "archive-table": table.key,
                "archive-id": str(row.id),
            }
            put = _ensure_archive_object(store, object_key, compressed, length, metadata)
    except Exception:
        log.exception(
            "raw archive upload failed table=%s id=%s key=%s",
            table.key,
            row.id,
            object_key,
        )
        return False
    uploaded_at = now or datetime.now(UTC)
    try:
        updated = repo.write_pointer(
            session,
            table,
            row_id=row.id,
            object_key=object_key,
            etag=put.etag,
            nbytes=put.size,
            uploaded_at=uploaded_at,
        )
    except Exception:
        log.exception(
            "raw archive pointer write failed table=%s id=%s key=%s",
            table.key,
            row.id,
            object_key,
        )
        return False
    if updated <= 0:
        log.warning(
            "raw archive pointer write updated 0 rows table=%s id=%s key=%s",
            table.key,
            row.id,
            object_key,
        )
        return False
    log.info(
        "raw archive uploaded table=%s id=%s key=%s bytes=%s",
        table.key,
        row.id,
        object_key,
        put.size,
    )
    return True


def archive_tables(
    session: Session,
    *,
    store: RawArchiveStore,
    repo: SqlArchiveRepository | None = None,
    tables: Iterable[str] | None = None,
    batch_size: int | None = None,
    max_rows: int | None = None,
    max_payload_bytes: int | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Upload pending rows and write pointers. Never nulls payloads."""
    repo = repo or SqlArchiveRepository()
    size = clamp_batch_size(batch_size)
    remaining = clamp_max_rows(max_rows)
    payload_limit = clamp_max_payload_bytes(max_payload_bytes)
    selected = list(tables) if tables is not None else list(ARCHIVE_TABLES)
    queue = deque(dict.fromkeys(selected))
    cursors = dict.fromkeys(selected, 0)
    uploaded = 0
    failed = 0
    scanned = 0
    while remaining > 0 and queue:
        key = queue.popleft()
        table = ARCHIVE_TABLES[key]
        limit = min(size, remaining)
        pending = repo.list_pending(session, table, limit, after_id=cursors[key])
        if not pending:
            continue
        cursors[key] = max(meta.id for meta in pending)
        for meta in pending:
            scanned += 1
            remaining -= 1
            row = None
            try:
                row = repo.load_payload(session, table, meta, max_payload_bytes=payload_limit)
                if row is None:
                    continue
                if upload_row(
                    table=table,
                    row=row,
                    store=store,
                    session=session,
                    repo=repo,
                    now=now,
                ):
                    uploaded += 1
                else:
                    failed += 1
            except PayloadTooLargeError as error:
                failed += 1
                log.warning("raw archive payload too large; retained hot: %s", error)
            except Exception:
                failed += 1
                log.exception("raw archive row failed table=%s id=%s", key, meta.id)
            finally:
                # Release the decoded tree before loading the next row.
                row = None
        if len(pending) == limit:
            queue.append(key)
    return {
        "rows_total": scanned,
        "rows_inserted": uploaded,
        "rows_failed": failed,
    }


def assert_purge_confirmed(
    *,
    confirm: bool,
    confirm_phrase: str | None,
    allow_env: str | None = None,
) -> None:
    env_value = (
        PURGE_ALLOW_VALUE
        if allow_env == PURGE_ALLOW_VALUE
        else (os.environ.get(PURGE_ALLOW_ENV, "") if allow_env is None else allow_env)
    )
    if (
        confirm is True
        and confirm_phrase == PURGE_CONFIRM_PHRASE
        and env_value == PURGE_ALLOW_VALUE
    ):
        return
    raise PurgeNotConfirmedError(
        "payload purge is disabled unless --confirm-purge-payloads "
        f"--confirm-phrase {PURGE_CONFIRM_PHRASE} is passed and "
        f"{PURGE_ALLOW_ENV}={PURGE_ALLOW_VALUE}"
    )


def left_hot_window(table: ArchiveTable, row: PayloadRow, now: datetime) -> bool:
    instant = row.heat_instant or to_utc_datetime(row.archive_date)
    if instant is None:
        return False
    return instant <= now - timedelta(days=table.heat_window_days)


def verify_checksum(table: ArchiveTable, row: PayloadRow, store: RawArchiveStore) -> bool:
    if not row.cold_object_key:
        return False
    current_hash = sha256_hex(canonical_json(row.fields))
    if table.hash_column and row.payload_hash:
        hashed = None
        if table.payload_columns == ("payload",) and "payload" in row.fields:
            hashed = payload_column_hash(row.fields["payload"])
        if hashed is not None and hashed != row.payload_hash:
            log.warning(
                "raw archive purge hash column mismatch table=%s id=%s",
                table.key,
                row.id,
            )
            return False
    try:
        info = store.stat(row.cold_object_key)
        if row.cold_etag and normalize_etag(info.get("etag")) != normalize_etag(row.cold_etag):
            log.warning(
                "raw archive purge etag mismatch table=%s id=%s",
                table.key,
                row.id,
            )
            return False
        blob = store.get_bytes(row.cold_object_key)
        document = json.loads(gunzip_bytes(blob).decode("utf-8"))
    except Exception:
        log.exception(
            "raw archive purge could not read object table=%s id=%s",
            table.key,
            row.id,
        )
        return False
    archived_fields = document.get("fields")
    archived_hash = document.get("fields_sha256")
    recomputed = sha256_hex(canonical_json(archived_fields))
    meta_hash = normalize_metadata(info.get("metadata")).get("fields-sha256")
    if archived_hash != current_hash or recomputed != current_hash:
        log.warning(
            "raw archive purge checksum mismatch table=%s id=%s",
            table.key,
            row.id,
        )
        return False
    if meta_hash and meta_hash != current_hash:
        log.warning(
            "raw archive purge metadata hash mismatch table=%s id=%s",
            table.key,
            row.id,
        )
        return False
    return True


def purge_tables(
    session: Session,
    *,
    store: RawArchiveStore,
    repo: SqlArchiveRepository | None = None,
    tables: Iterable[str] | None = None,
    batch_size: int | None = None,
    max_rows: int | None = None,
    now: datetime | None = None,
    confirm: bool = False,
    confirm_phrase: str | None = None,
    allow_env: str | None = None,
) -> dict[str, int]:
    """Null payloads only after confirmation, pointer, checksum, and heat window."""
    assert_purge_confirmed(
        confirm=confirm, confirm_phrase=confirm_phrase, allow_env=allow_env
    )
    repo = repo or SqlArchiveRepository()
    size = clamp_batch_size(batch_size)
    remaining = clamp_max_rows(max_rows)
    clock = now or datetime.now(UTC)
    selected = list(tables) if tables is not None else list(ARCHIVE_TABLES)
    purged = 0
    skipped = 0
    scanned = 0
    for key in selected:
        table = ARCHIVE_TABLES[key]
        after_id = 0
        while remaining > 0:
            candidates = repo.list_purge_candidates(
                session,
                table,
                now=clock,
                batch_size=min(size, remaining),
                after_id=after_id,
            )
            if not candidates:
                break
            after_id = max(row.id for row in candidates)
            for row in candidates:
                scanned += 1
                remaining -= 1
                if not left_hot_window(table, row, clock):
                    skipped += 1
                    continue
                if not verify_checksum(table, row, store):
                    skipped += 1
                    continue
                try:
                    repo.null_payloads(
                        session,
                        table,
                        row_id=row.id,
                        object_key=row.cold_object_key or "",
                    )
                except Exception:
                    log.exception(
                        "raw archive purge update failed table=%s id=%s",
                        table.key,
                        row.id,
                    )
                    skipped += 1
                    continue
                purged += 1
                log.info(
                    "raw archive purged payload table=%s id=%s key=%s",
                    table.key,
                    row.id,
                    row.cold_object_key,
                )
            if len(candidates) < size:
                break
    return {
        "rows_total": scanned,
        "rows_inserted": purged,
        "rows_failed": skipped,
    }


__all__ = [
    "ARCHIVE_TABLES",
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_BUCKET",
    "DEFAULT_MAX_ROWS",
    "MAX_BATCH_SIZE",
    "MAX_MAX_ROWS",
    "PURGE_ALLOW_ENV",
    "PURGE_ALLOW_VALUE",
    "PURGE_CONFIRM_PHRASE",
    "ArchiveConfigError",
    "ArchiveTable",
    "MinioRawArchiveStore",
    "ObjectPutResult",
    "PayloadRow",
    "PendingMeta",
    "PurgeNotConfirmedError",
    "RawArchiveStore",
    "SqlArchiveRepository",
    "archive_bucket_name",
    "archive_date_for",
    "archive_tables",
    "assert_purge_confirmed",
    "build_archive_document",
    "build_object_key",
    "canonical_json",
    "clamp_batch_size",
    "clamp_max_rows",
    "gzip_bytes",
    "load_payload_sql",
    "pending_meta_sql",
    "purge_tables",
    "sha256_hex",
    "upload_row",
    "verify_checksum",
]
