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


from ._archive_tables import (
    ARCHIVE_TABLES,
    archive_tables,
    assert_purge_confirmed,
    purge_tables,
    verify_checksum,
)
from ._archive_tables import (
    Iterable as Iterable,
    deque as deque,
    left_hot_window as left_hot_window,
)
from ._config import (
    ArchiveConfigError,
    ArchiveTable,
    DEFAULT_BATCH_SIZE,
    DEFAULT_BUCKET,
    DEFAULT_MAX_ROWS,
    MAX_BATCH_SIZE,
    MAX_MAX_ROWS,
    ObjectPutResult,
    PURGE_ALLOW_ENV,
    PURGE_ALLOW_VALUE,
    PURGE_CONFIRM_PHRASE,
    PayloadRow,
    PendingMeta,
    PurgeNotConfirmedError,
    RawArchiveStore,
    archive_bucket_name,
    clamp_batch_size,
    clamp_max_rows,
)
from ._config import (
    Any as Any,
    BATCH_SIZE_ENV as BATCH_SIZE_ENV,
    BUCKET_ENV as BUCKET_ENV,
    BinaryIO as BinaryIO,
    DEFAULT_MAX_PAYLOAD_BYTES as DEFAULT_MAX_PAYLOAD_BYTES,
    JSON_CHUNK_SIZE as JSON_CHUNK_SIZE,
    MAX_PAYLOAD_BYTES as MAX_PAYLOAD_BYTES,
    MAX_PAYLOAD_BYTES_ENV as MAX_PAYLOAD_BYTES_ENV,
    MAX_ROWS_ENV as MAX_ROWS_ENV,
    Mapping as Mapping,
    PayloadTooLargeError as PayloadTooLargeError,
    Protocol as Protocol,
    TMP_DIR_ENV as TMP_DIR_ENV,
    _RESERVED_BUCKETS as _RESERVED_BUCKETS,
    _env_int as _env_int,
    _reserved_bucket_names as _reserved_bucket_names,
    clamp_max_payload_bytes as clamp_max_payload_bytes,
    dataclass as dataclass,
    date as date,
    datetime as datetime,
    log as log,
    logging as logging,
    os as os,
)
from ._payload import (
    archive_date_for,
    build_archive_document,
    build_object_key,
    canonical_json,
    gzip_bytes,
    sha256_hex,
)
from ._payload import (
    Decimal as Decimal,
    UTC as UTC,
    _json_default as _json_default,
    _row_has_payload as _row_has_payload,
    fields_from_row as fields_from_row,
    gunzip_bytes as gunzip_bytes,
    gzip as gzip,
    hashlib as hashlib,
    heat_instant_for as heat_instant_for,
    io as io,
    json as json,
    normalize_etag as normalize_etag,
    normalize_metadata as normalize_metadata,
    payload_column_hash as payload_column_hash,
    to_utc_date as to_utc_date,
    to_utc_datetime as to_utc_datetime,
    write_archive_gzip as write_archive_gzip,
)
from ._sql import SqlArchiveRepository, load_payload_sql, pending_meta_sql
from ._sql import (
    Session as Session,
    null_payload_sql as null_payload_sql,
    purge_candidate_sql as purge_candidate_sql,
    text as text,
    timedelta as timedelta,
    write_pointer_sql as write_pointer_sql,
)
from ._upload import MinioRawArchiveStore, upload_row
from ._upload import _ensure_archive_object as _ensure_archive_object, tempfile as tempfile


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
