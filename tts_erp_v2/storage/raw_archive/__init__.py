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
from ._archive_tables import Iterable as Iterable
from ._archive_tables import deque as deque
from ._archive_tables import left_hot_window as left_hot_window
from ._config import _RESERVED_BUCKETS as _RESERVED_BUCKETS
from ._config import BATCH_SIZE_ENV as BATCH_SIZE_ENV
from ._config import BUCKET_ENV as BUCKET_ENV
from ._config import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_BUCKET,
    DEFAULT_MAX_ROWS,
    MAX_BATCH_SIZE,
    MAX_MAX_ROWS,
    PURGE_ALLOW_ENV,
    PURGE_ALLOW_VALUE,
    PURGE_CONFIRM_PHRASE,
    ArchiveConfigError,
    ArchiveTable,
    ObjectPutResult,
    PayloadRow,
    PendingMeta,
    PurgeNotConfirmedError,
    RawArchiveStore,
    archive_bucket_name,
    clamp_batch_size,
    clamp_max_rows,
)
from ._config import DEFAULT_MAX_PAYLOAD_BYTES as DEFAULT_MAX_PAYLOAD_BYTES
from ._config import JSON_CHUNK_SIZE as JSON_CHUNK_SIZE
from ._config import MAX_PAYLOAD_BYTES as MAX_PAYLOAD_BYTES
from ._config import MAX_PAYLOAD_BYTES_ENV as MAX_PAYLOAD_BYTES_ENV
from ._config import MAX_ROWS_ENV as MAX_ROWS_ENV
from ._config import TMP_DIR_ENV as TMP_DIR_ENV
from ._config import Any as Any
from ._config import BinaryIO as BinaryIO
from ._config import Mapping as Mapping
from ._config import PayloadTooLargeError as PayloadTooLargeError
from ._config import Protocol as Protocol
from ._config import _env_int as _env_int
from ._config import _reserved_bucket_names as _reserved_bucket_names
from ._config import clamp_max_payload_bytes as clamp_max_payload_bytes
from ._config import dataclass as dataclass
from ._config import date as date
from ._config import datetime as datetime
from ._config import log as log
from ._config import logging as logging
from ._config import os as os
from ._payload import UTC as UTC
from ._payload import Decimal as Decimal
from ._payload import _json_default as _json_default
from ._payload import _row_has_payload as _row_has_payload
from ._payload import (
    archive_date_for,
    build_archive_document,
    build_object_key,
    canonical_json,
    gzip_bytes,
    sha256_hex,
)
from ._payload import fields_from_row as fields_from_row
from ._payload import gunzip_bytes as gunzip_bytes
from ._payload import gzip as gzip
from ._payload import hashlib as hashlib
from ._payload import heat_instant_for as heat_instant_for
from ._payload import io as io
from ._payload import json as json
from ._payload import normalize_etag as normalize_etag
from ._payload import normalize_metadata as normalize_metadata
from ._payload import payload_column_hash as payload_column_hash
from ._payload import to_utc_date as to_utc_date
from ._payload import to_utc_datetime as to_utc_datetime
from ._payload import write_archive_gzip as write_archive_gzip
from ._sql import Session as Session
from ._sql import SqlArchiveRepository, load_payload_sql, pending_meta_sql
from ._sql import null_payload_sql as null_payload_sql
from ._sql import purge_candidate_sql as purge_candidate_sql
from ._sql import text as text
from ._sql import timedelta as timedelta
from ._sql import write_pointer_sql as write_pointer_sql
from ._upload import MinioRawArchiveStore, upload_row
from ._upload import _ensure_archive_object as _ensure_archive_object
from ._upload import tempfile as tempfile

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
