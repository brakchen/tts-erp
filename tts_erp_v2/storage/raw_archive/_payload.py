"""载荷时间/对象键计算、规范化 JSON 与 gzip 编码、归档文档组装。"""


from __future__ import annotations


import gzip
import hashlib
import io
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, BinaryIO



from ._config import ArchiveTable, JSON_CHUNK_SIZE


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


def _row_has_payload(table: ArchiveTable, row: Mapping[str, Any]) -> bool:
    return any(row.get(col) is not None for col in table.payload_columns)


def fields_from_row(table: ArchiveTable, row: Mapping[str, Any]) -> dict[str, Any]:
    return {col: row.get(col) for col in table.payload_columns}
