"""归档表登记与表驱动的归档/清理主流程。"""


from __future__ import annotations

import json
import os
from collections import deque
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from ._config import (
    PURGE_ALLOW_ENV,
    PURGE_ALLOW_VALUE,
    PURGE_CONFIRM_PHRASE,
    ArchiveTable,
    PayloadRow,
    PayloadTooLargeError,
    PurgeNotConfirmedError,
    RawArchiveStore,
    clamp_batch_size,
    clamp_max_payload_bytes,
    clamp_max_rows,
    log,
)
from ._payload import (
    canonical_json,
    gunzip_bytes,
    normalize_etag,
    normalize_metadata,
    payload_column_hash,
    sha256_hex,
    to_utc_datetime,
)
from ._sql import SqlArchiveRepository
from ._upload import upload_row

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
            except Exception:  # noqa: BLE001 — 单行归档失败只计数，不能中断整批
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
    except Exception:  # noqa: BLE001 — 对象读取失败视为校验不通过，跳过该行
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
                except Exception:  # noqa: BLE001 — 单行清理失败跳过并计数，不中断整批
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
