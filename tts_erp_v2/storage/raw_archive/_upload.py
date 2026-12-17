"""单行冷归档上传：对象存储写入与失败修复。"""


from __future__ import annotations

import gzip
import os
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, BinaryIO

from sqlalchemy.orm import Session

from ._config import (
    TMP_DIR_ENV,
    ArchiveTable,
    ObjectPutResult,
    PayloadRow,
    RawArchiveStore,
    archive_bucket_name,
    log,
)
from ._payload import (
    build_object_key,
    normalize_etag,
    normalize_metadata,
    write_archive_gzip,
)
from ._sql import SqlArchiveRepository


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
    except Exception:  # noqa: BLE001 — 上传失败保留热载荷等待重试，返回 False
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
    except Exception:  # noqa: BLE001 — 指针写入失败保留热载荷等待重试，返回 False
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
