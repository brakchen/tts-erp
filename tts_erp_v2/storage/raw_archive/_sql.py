"""归档/清理用 SQL 语句与数据库仓储。"""


from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from ._config import ArchiveTable, PayloadRow, PayloadTooLargeError, PendingMeta, log
from ._payload import (
    _row_has_payload,
    archive_date_for,
    fields_from_row,
    heat_instant_for,
)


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
