"""Backfill ``miaoshou.tiktok_purchase_order_links`` from historical raw records.

Candidates are read in ``captured_at``/``id`` order and skipped once any link
references them. The global backfill checkpoint lives in
``integration.sync_cursors`` and advances in the same transaction as each
batch's persisted outcomes, so repeated runs with ``max_rows`` resume after the
previous batch. Hot payloads go straight to the shared ``persist_order`` entry point;
cold rows are read from the raw archive (outside database transactions) and
verified before anything is written.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import SyncCursor
from tts_erp_v2.db.models.miaoshou import MiaoshouPurchaseOrderRawRecord
from tts_erp_v2.storage.raw_archive import (
    ARCHIVE_TABLES,
    MinioRawArchiveStore,
    canonical_json,
    gunzip_bytes,
    normalize_etag,
    normalize_metadata,
    payload_column_hash,
    sha256_hex,
)
from tts_erp_v2.sync_worker import watermarks

from ._persist import persist_order, record_issue

_ARCHIVE_TABLE = ARCHIVE_TABLES["purchase_order_raw_records"]

_BACKFILL_JOB_NAME = "miaoshou.purchase_order_links.backfill"

_BACKFILL_SCOPE = "all"

_CANDIDATE_SELECT = """
SELECT r.id, r.credential_id, r.external_purchase_order_id, r.endpoint, r.payload,
       r.payload_hash, r.captured_at,
       r.cold_object_key, r.cold_etag, r.cold_bytes
FROM miaoshou.purchase_order_raw_records AS r
WHERE NOT EXISTS (
    SELECT 1
    FROM miaoshou.tiktok_purchase_order_links AS l
    WHERE l.raw_record_id = r.id
)
"""

_CANDIDATE_ORDER = """
ORDER BY r.captured_at, r.id
LIMIT :limit
"""

_CANDIDATE_FIRST_SQL = text(_CANDIDATE_SELECT + _CANDIDATE_ORDER)
_CANDIDATE_AFTER_SQL = text(
    _CANDIDATE_SELECT
    + "AND (r.captured_at, r.id) > (:after_captured_at, :after_id)\n"
    + _CANDIDATE_ORDER
)


class _ArchiveReader(Protocol):
    def get_bytes(self, object_key: str) -> bytes: ...

    def stat(self, object_key: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class _RawSnapshot:
    id: int
    credential_id: int | None
    external_purchase_order_id: str | None
    endpoint: str
    payload: Any
    payload_hash: str
    captured_at: datetime
    cold_object_key: str | None
    cold_etag: str | None
    cold_bytes: int | None


@dataclass(frozen=True)
class _Outcome:
    snapshot: _RawSnapshot
    payload: dict[str, Any] | None
    issue_type: str | None
    issue_detail: str | None


class _PayloadRejected(Exception):
    def __init__(self, issue_type: str, detail: str) -> None:
        super().__init__(detail)
        self.issue_type = issue_type
        self.detail = detail


_ARCHIVE_INFRA_ERRORS = (ConnectionError, TimeoutError, OSError)


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _load_checkpoint(session: Session) -> tuple[datetime, int] | None:
    row = session.execute(
        select(SyncCursor.id, SyncCursor.cursor_value).where(
            SyncCursor.job_name == _BACKFILL_JOB_NAME,
            SyncCursor.scope == _BACKFILL_SCOPE,
        )
    ).first()
    if row is None:
        return None
    raw_value = row.cursor_value
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise ValueError("backfill cursor is missing")
    try:
        document = json.loads(raw_value)
    except json.JSONDecodeError as exc:
        raise ValueError("backfill cursor is not valid JSON") from exc
    if not isinstance(document, dict):
        raise TypeError("backfill cursor must be a JSON object")
    captured_raw = document.get("captured_at")
    record_id = document.get("id")
    if not isinstance(captured_raw, str) or not captured_raw.strip():
        raise ValueError("backfill cursor is missing captured_at")
    try:
        captured_at = datetime.fromisoformat(captured_raw)
    except ValueError as exc:
        raise ValueError("backfill cursor captured_at is invalid") from exc
    if captured_at.tzinfo is None:
        raise ValueError("backfill cursor captured_at must be timezone-aware")
    if isinstance(record_id, bool) or not isinstance(record_id, int) or record_id <= 0:
        raise ValueError("backfill cursor id is invalid")
    return (_to_utc(captured_at), record_id)


def _save_checkpoint(
    session: Session,
    *,
    captured_at: datetime,
    record_id: int,
) -> None:
    captured = _to_utc(captured_at)
    watermarks.set_cursor(
        session,
        job_name=_BACKFILL_JOB_NAME,
        scope=_BACKFILL_SCOPE,
        cursor_value=json.dumps(
            {"captured_at": captured.isoformat(), "id": record_id},
            ensure_ascii=False,
            sort_keys=True,
        ),
        cursor_epoch_ms=int(captured.timestamp() * 1000),
    )


def _snapshot(row: Mapping[str, Any]) -> _RawSnapshot:
    cold_bytes = row.get("cold_bytes")
    return _RawSnapshot(
        id=int(row["id"]),
        credential_id=(
            int(row["credential_id"]) if row.get("credential_id") is not None else None
        ),
        external_purchase_order_id=row.get("external_purchase_order_id"),
        endpoint=str(row.get("endpoint") or ""),
        payload=row.get("payload"),
        payload_hash=str(row.get("payload_hash") or ""),
        captured_at=_to_utc(row["captured_at"]),
        cold_object_key=row.get("cold_object_key"),
        cold_etag=row.get("cold_etag"),
        cold_bytes=int(cold_bytes) if cold_bytes is not None else None,
    )


def _verify_payload_hash(snapshot: _RawSnapshot, payload: dict[str, Any]) -> None:
    if snapshot.payload_hash != payload_column_hash(payload):
        raise _PayloadRejected(
            "backfill_payload_hash_mismatch",
            "raw payload_hash does not match payload",
        )


def _hot_payload(snapshot: _RawSnapshot) -> dict[str, Any]:
    if snapshot.payload is None:
        raise _PayloadRejected(
            "backfill_payload_missing",
            "raw record has neither hot nor cold payload",
        )
    if not isinstance(snapshot.payload, dict):
        raise _PayloadRejected(
            "backfill_payload_invalid",
            "hot payload is not a JSON object",
        )
    _verify_payload_hash(snapshot, snapshot.payload)
    return snapshot.payload


def _cold_payload(snapshot: _RawSnapshot, store: _ArchiveReader) -> dict[str, Any]:
    object_key = snapshot.cold_object_key
    if not object_key:
        raise _PayloadRejected(
            "backfill_payload_missing",
            "raw record has neither hot nor cold payload",
        )
    try:
        info = store.stat(object_key)
    except _ARCHIVE_INFRA_ERRORS:
        raise
    except Exception as exc:  # 单行归档对象异常记录 issue 后继续
        raise _PayloadRejected(
            "backfill_archive_unreadable",
            f"archive stat failed: {type(exc).__name__}",
        ) from exc

    if snapshot.cold_bytes is not None:
        size = info.get("size")
        if isinstance(size, bool) or not isinstance(size, int):
            raise _PayloadRejected(
                "backfill_archive_size_mismatch",
                "archive stat did not report an integer size",
            )
        if size != snapshot.cold_bytes:
            raise _PayloadRejected(
                "backfill_archive_size_mismatch",
                "archive object size does not match cold_bytes",
            )
    if snapshot.cold_etag:
        etag = normalize_etag(info.get("etag"))
        if not etag or etag != normalize_etag(snapshot.cold_etag):
            raise _PayloadRejected(
                "backfill_archive_etag_mismatch",
                "archive object etag does not match cold_etag",
            )
    raw_metadata = info.get("metadata")
    metadata = normalize_metadata(
        raw_metadata if isinstance(raw_metadata, Mapping) else None
    )

    try:
        blob = store.get_bytes(object_key)
    except _ARCHIVE_INFRA_ERRORS:
        raise
    except Exception as exc:  # 单行归档对象异常记录 issue 后继续
        raise _PayloadRejected(
            "backfill_archive_unreadable",
            f"archive read failed: {type(exc).__name__}",
        ) from exc

    try:
        document = json.loads(gunzip_bytes(blob).decode("utf-8"))
    except Exception as exc:  # 单行归档解析失败记录 issue 后继续
        raise _PayloadRejected(
            "backfill_archive_unreadable",
            f"archive parse failed: {type(exc).__name__}",
        ) from exc

    if not isinstance(document, dict):
        raise _PayloadRejected(
            "backfill_archive_invalid",
            "archive document is not a JSON object",
        )
    if document.get("v") != 1:
        raise _PayloadRejected(
            "backfill_archive_invalid",
            "archive document version mismatch",
        )
    if document.get("schema") != _ARCHIVE_TABLE.schema:
        raise _PayloadRejected(
            "backfill_archive_invalid",
            "archive document schema mismatch",
        )
    if document.get("table") != _ARCHIVE_TABLE.table:
        raise _PayloadRejected(
            "backfill_archive_invalid",
            "archive document table mismatch",
        )
    if document.get("id") != snapshot.id:
        raise _PayloadRejected(
            "backfill_archive_invalid",
            "archive document id mismatch",
        )
    fields = document.get("fields")
    if not isinstance(fields, dict):
        raise _PayloadRejected(
            "backfill_archive_invalid",
            "archive document fields is not a JSON object",
        )
    declared_hash = document.get("fields_sha256")
    recomputed_hash = sha256_hex(canonical_json(fields))
    if not isinstance(declared_hash, str) or declared_hash != recomputed_hash:
        raise _PayloadRejected(
            "backfill_archive_fields_digest_mismatch",
            "archive fields_sha256 does not match fields",
        )
    if metadata.get("fields-sha256") != declared_hash:
        raise _PayloadRejected(
            "backfill_archive_metadata_digest_mismatch",
            "archive metadata digest does not match fields_sha256",
        )
    payload = fields.get("payload")
    if not isinstance(payload, dict):
        raise _PayloadRejected(
            "backfill_archive_payload_invalid",
            "archived payload is not a JSON object",
        )
    _verify_payload_hash(snapshot, payload)
    return payload


def _resolve_outcome(
    snapshot: _RawSnapshot,
    archive_store: _ArchiveReader | None,
) -> tuple[_Outcome, _ArchiveReader | None]:
    if snapshot.payload is not None:
        try:
            payload = _hot_payload(snapshot)
        except _PayloadRejected as rejected:
            return (
                _Outcome(snapshot, None, rejected.issue_type, rejected.detail),
                archive_store,
            )
        return _Outcome(snapshot, payload, None, None), archive_store

    if not snapshot.cold_object_key:
        return (
            _Outcome(
                snapshot,
                None,
                "backfill_payload_missing",
                "raw record has neither hot nor cold payload",
            ),
            archive_store,
        )

    store = archive_store
    if store is None:
        store = MinioRawArchiveStore.from_env()
    try:
        payload = _cold_payload(snapshot, store)
    except _PayloadRejected as rejected:
        return (
            _Outcome(snapshot, None, rejected.issue_type, rejected.detail),
            store,
        )
    return _Outcome(snapshot, payload, None, None), store


def _persist_outcome(session: Session, outcome: _Outcome) -> bool:
    snapshot = outcome.snapshot
    if outcome.payload is None:
        record_issue(
            session,
            credential_id=snapshot.credential_id,
            issue_type=outcome.issue_type or "backfill_payload_invalid",
            external_id=snapshot.external_purchase_order_id,
            details={
                "raw_record_id": snapshot.id,
                "reason": outcome.issue_detail,
            },
        )
        return False
    try:
        with session.begin_nested():
            raw_record = session.get(MiaoshouPurchaseOrderRawRecord, snapshot.id)
            if raw_record is None:
                raise LookupError("raw record no longer exists")
            persist_order(
                session,
                order=outcome.payload,
                credential_id=snapshot.credential_id,
                raw_record=raw_record,
                captured_at=snapshot.captured_at,
                source_endpoint=snapshot.endpoint,
            )
    except Exception as exc:  # noqa: BLE001 — 单行失败记录 issue 后继续
        record_issue(
            session,
            credential_id=snapshot.credential_id,
            issue_type="backfill_persist_failed",
            external_id=snapshot.external_purchase_order_id,
            details={
                "raw_record_id": snapshot.id,
                "error": type(exc).__name__,
            },
        )
        return False
    return True


def backfill_purchase_order_links(
    session: Session,
    *,
    archive_store: _ArchiveReader | None = None,
    batch_size: int = 100,
    max_rows: int | None = None,
) -> dict[str, int]:
    """Populate links from existing purchase-order raw rows without soft deletes."""
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    if max_rows is not None and max_rows <= 0:
        raise ValueError("max_rows must be positive")

    store = archive_store
    remaining = max_rows
    scanned = 0
    processed = 0
    failed = 0

    while remaining is None or remaining > 0:
        limit = batch_size if remaining is None else min(batch_size, remaining)
        with session.begin():
            checkpoint = _load_checkpoint(session)
            if checkpoint is None:
                rows = (
                    session.execute(_CANDIDATE_FIRST_SQL, {"limit": limit})
                    .mappings()
                    .all()
                )
            else:
                rows = (
                    session.execute(
                        _CANDIDATE_AFTER_SQL,
                        {
                            "limit": limit,
                            "after_captured_at": checkpoint[0],
                            "after_id": checkpoint[1],
                        },
                    )
                    .mappings()
                    .all()
                )
        if not rows:
            break

        snapshots = [_snapshot(row) for row in rows]
        scanned += len(snapshots)
        if remaining is not None:
            remaining -= len(snapshots)

        outcomes: list[_Outcome] = []
        for snapshot in snapshots:
            outcome, store = _resolve_outcome(snapshot, store)
            outcomes.append(outcome)

        with session.begin():
            for outcome in outcomes:
                if _persist_outcome(session, outcome):
                    processed += 1
                else:
                    failed += 1
            last = snapshots[-1]
            _save_checkpoint(
                session,
                captured_at=last.captured_at,
                record_id=last.id,
            )

    return {
        "rows_scanned": scanned,
        "rows_processed": processed,
        "rows_failed": failed,
    }
