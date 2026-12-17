"""pytestmark、FakeStore/FakeRepo 与播种辅助。"""


from __future__ import annotations


from datetime import UTC, date, datetime
from typing import Any

import pytest

from tts_erp_v2.storage.minio_client import ObjectNotFound
from tts_erp_v2.storage.raw_archive import (
    DEFAULT_BUCKET,
    ObjectPutResult,
    PayloadRow,
    PendingMeta,
    SqlArchiveRepository,
    pending_meta_sql,
    sha256_hex,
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
