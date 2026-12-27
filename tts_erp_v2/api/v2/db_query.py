"""/v2/db/* — 通用只读数据库表查询 HTTP API（供 MCP 服务器调用）。

固定契约
--------
* ``GET /v2/db/tables``：在当前身份可查的表中搜索、分页。
* ``GET /v2/db/tables/{schema}/{table}``：查看可读字段。
* ``GET /v2/db/query/{schema}/{table}``：按列等值过滤、排序、分页读取单表。

安全边界
--------
* 最低档位 readonly，逐表检查业务页面、可见字段及店铺范围。
* 标识符一律先经 SQLAlchemy Inspector 反射结果校验，再用 Core ``Table`` /
  ``select()`` 绑定参数查询；不接受 raw SQL、写操作或任意函数。
* 凭证 / 密钥 / 会话相关表整表排除，名称含敏感词的列隐藏；隐藏列也不能作为
  过滤或排序列（422）。
* ``pg_*`` / ``information_schema`` 与 ``public`` 不暴露（v2 业务表不在
  public，也不恢复 v1 public 业务表）。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from time import monotonic
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Time,
    Uuid,
    and_,
    func,
    inspect,
    or_,
    select,
    text,
    tuple_,
)
from sqlalchemy.engine import Inspector
from sqlalchemy.exc import NoSuchTableError

from tts_erp_v2.access import AccessGrant
from tts_erp_v2.accounts.table_access import (
    TABLE_RULES,
    can_read_table,
    is_table_admin,
    row_filter,
)
from tts_erp_v2.api.deps import SessionDep

router = APIRouter(prefix="/v2/db", tags=["db"])

_RESERVED_QUERY_PARAMS = frozenset(
    {"limit", "offset", "order_by", "order", "cursor", "include_total"}
)

_EXCLUDED_SCHEMAS = frozenset({"information_schema", "public"})
_METADATA_CACHE_TTL_SECONDS = 60.0
_TABLES_METADATA_CACHE: tuple[float, list[dict[str, Any]]] | None = None

# 显式整表排除；表名命中敏感词时也会被 _is_table_queryable 一并排除。
_DENIED_TABLES = frozenset(
    {
        ("integration", "credentials"),
        ("integration", "tiktok_app_credentials"),
        ("security", "api_keys"),
        ("security", "user_sessions"),
        ("security", "users"),
    }
)

_SENSITIVE_NAME_PARTS = (
    "password",
    "token",
    "api_key",
    "secret",
    "credential",
    "cipher",
    "encrypted",
    "cookie",
)


def _is_sensitive_name(name: str) -> bool:
    lowered = name.lower()
    return any(part in lowered for part in _SENSITIVE_NAME_PARTS)


def _is_table_queryable(schema: str, table: str) -> bool:
    if schema in _EXCLUDED_SCHEMAS or schema.startswith("pg_"):
        return False
    if (schema.lower(), table.lower()) in _DENIED_TABLES:
        return False
    return not _is_sensitive_name(table)


def _allowed_schemas(inspector: Inspector) -> list[str]:
    return sorted(
        name
        for name in inspector.get_schema_names()
        if name not in _EXCLUDED_SCHEMAS and not name.startswith("pg_")
    )


def _mapping_value(mapping: Mapping[Any, Any], schema: str, table: str) -> Any:
    key = (schema, table)
    if key in mapping:
        return mapping[key]
    if table in mapping:
        return mapping[table]
    if (None, table) in mapping:
        return mapping[(None, table)]
    return None


def _visible_columns(
    columns: list[dict[str, Any]], pk_columns: set[str]
) -> list[dict[str, Any]]:
    visible: list[dict[str, Any]] = []
    for column in columns:
        name = column["name"]
        if _is_sensitive_name(name):
            continue
        visible.append(
            {
                "name": name,
                "type": str(column["type"]),
                "nullable": bool(column.get("nullable", True)),
                "primary_key": bool(column.get("primary_key")) or name in pk_columns,
            }
        )
    return visible


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return str(value)
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(UTC)
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return str(value)


def _parse_datetime(raw: str) -> datetime:
    value = raw.strip()
    if value.endswith(("Z", "z")):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value)


def _coerce_filter_value(column: Any, raw: str) -> Any:
    col_type = column.type
    try:
        if isinstance(col_type, Boolean):
            lowered = raw.strip().lower()
            if lowered in {"true", "t", "1", "yes"}:
                return True
            if lowered in {"false", "f", "0", "no"}:
                return False
            raise ValueError("invalid boolean")
        if isinstance(col_type, Integer):
            return int(raw)
        if isinstance(col_type, Float):
            return float(raw)
        if isinstance(col_type, Numeric):
            value = Decimal(raw)
            if not value.is_finite():
                raise ValueError("non-finite numeric")
            return value
        if isinstance(col_type, DateTime):
            return _parse_datetime(raw)
        if isinstance(col_type, Date):
            return date.fromisoformat(raw)
        if isinstance(col_type, Time):
            return time.fromisoformat(raw)
        if isinstance(col_type, JSON):
            return json.loads(raw)
        if isinstance(col_type, Uuid):
            return uuid.UUID(raw)
    except (ValueError, TypeError, InvalidOperation, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=422,
            detail=f"invalid filter value for column: {column.name}",
        ) from exc
    return raw


def _is_base_table(session: Any, schema: str, table: str) -> bool:
    relkind = session.execute(
        text(
            "SELECT c.relkind FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :table"
        ),
        {"schema": schema, "table": table},
    ).scalar_one_or_none()
    return relkind in ("r", "p")


def _cursor_type_supported(column: Any) -> bool:
    return isinstance(
        column.type,
        (Boolean, Integer, Float, Numeric, DateTime, Date, Time, Uuid, String),
    )


def _filter_fingerprint(filter_items: list[tuple[str, str]]) -> str:
    serialized = json.dumps(
        sorted(filter_items), ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _encode_cursor(
    *,
    schema: str,
    table: str,
    filter_items: list[tuple[str, str]],
    order_by: str,
    order: str,
    sort_value: Any,
    pk_value: Any,
) -> str:
    payload = {
        "v": 1,
        "schema": schema,
        "table": table,
        "filters": _filter_fingerprint(filter_items),
        "order_by": order_by,
        "order": order,
        "values": [_json_safe(sort_value), _json_safe(pk_value)],
    }
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    return encoded.decode("ascii").rstrip("=")


def _decode_cursor(
    cursor: str,
    *,
    schema: str,
    table: str,
    filter_items: list[tuple[str, str]],
    order_by: str,
    order: str,
    sort_column: Any,
    pk_column: Any,
) -> tuple[Any, Any]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if not isinstance(payload, dict) or any(
            payload.get(key) != value
            for key, value in {
                "v": 1,
                "schema": schema,
                "table": table,
                "filters": _filter_fingerprint(filter_items),
                "order_by": order_by,
                "order": order,
            }.items()
        ):
            raise ValueError("cursor context mismatch")
        values = payload["values"]
        if (
            not isinstance(values, list)
            or len(values) != 2
            or values[1] is None
            or (values[0] is None and not sort_column.nullable)
        ):
            raise ValueError("invalid cursor values")
        sort_value = (
            None
            if values[0] is None
            else _coerce_filter_value(sort_column, str(values[0]))
        )
        pk_value = _coerce_filter_value(pk_column, str(values[1]))
        return sort_value, pk_value
    except HTTPException:
        raise
    except (binascii.Error, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="invalid cursor") from exc


def _keyset_clause(
    sort_column: Any,
    pk_column: Any,
    *,
    sort_value: Any,
    pk_value: Any,
    order: str,
) -> Any:
    pk_comparison = pk_column < pk_value if order == "desc" else pk_column > pk_value
    if sort_column is pk_column:
        return pk_comparison
    if not sort_column.nullable:
        values = tuple_(sort_value, pk_value)
        columns = tuple_(sort_column, pk_column)
        return columns < values if order == "desc" else columns > values
    if sort_value is None:
        return and_(sort_column.is_(None), pk_comparison)
    sort_comparison = (
        sort_column < sort_value if order == "desc" else sort_column > sort_value
    )
    return or_(
        sort_comparison,
        and_(sort_column == sort_value, pk_comparison),
        sort_column.is_(None),
    )


def _table_catalog(session: SessionDep) -> list[dict[str, Any]]:
    """缓存与身份无关的反射数据，绝不缓存授权结果或分页结果。"""
    global _TABLES_METADATA_CACHE
    now = monotonic()
    if (
        _TABLES_METADATA_CACHE is not None
        and now - _TABLES_METADATA_CACHE[0] < _METADATA_CACHE_TTL_SECONDS
    ):
        return _TABLES_METADATA_CACHE[1]

    inspector = inspect(session.connection())
    items: list[dict[str, Any]] = []
    for schema in _allowed_schemas(inspector):
        table_names = inspector.get_table_names(schema=schema)
        columns_map = inspector.get_multi_columns(schema=schema)
        pk_map = inspector.get_multi_pk_constraint(schema=schema)
        for table in sorted(table_names):
            if not _is_table_queryable(schema, table):
                continue
            columns = _mapping_value(columns_map, schema, table)
            if columns is None:
                continue
            pk_info = _mapping_value(pk_map, schema, table) or {}
            pk_columns = set(pk_info.get("constrained_columns") or [])
            metadata = _visible_columns(columns, pk_columns)
            if not metadata:
                continue
            items.append({"schema": schema, "table": table, "columns": metadata})
    _TABLES_METADATA_CACHE = (now, items)
    return items


def _permitted_columns(
    grant: AccessGrant, schema: str, table: str, columns: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    if is_table_admin(grant):
        return columns
    allowed = TABLE_RULES[schema, table].columns
    return [column for column in columns if column["name"] in allowed]


def _page(total: int, limit: int, offset: int) -> dict[str, int | None]:
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_offset": offset + limit if offset + limit < total else None,
    }


@router.get("/tables")
def list_database_tables(
    request: Request,
    response: Response,
    session: SessionDep,
    schema: Annotated[str | None, Query(max_length=63)] = None,
    q: Annotated[str | None, Query(max_length=127)] = None,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    offset: Annotated[int | None, Query(ge=0)] = None,
) -> dict[str, Any]:
    """按 schema 精确匹配、q 搜索表名或全名。裸 GET 保留旧版含列的完整响应。"""
    response.headers["Cache-Control"] = "private, no-store"
    grant = request.scope["access_grant"]
    legacy = schema is None and q is None and limit is None and offset is None
    namespace = (schema or "").strip().casefold()
    needle = (q or "").strip().casefold()
    items: list[dict[str, Any]] = []
    for item in _table_catalog(session):
        ns, name = item["schema"], item["table"]
        if not can_read_table(grant, ns, name):
            continue
        if namespace and namespace != ns.casefold():
            continue
        if needle and needle not in f"{ns}.{name}".casefold():
            continue
        columns = _permitted_columns(grant, ns, name, item["columns"])
        if not columns:
            continue
        if legacy:
            items.append({"schema": ns, "table": name, "columns": columns})
        else:
            items.append({"schema": ns, "table": name, "column_count": len(columns)})
    if legacy:
        return {"items": items, "total": len(items)}
    size, start = limit or 50, offset or 0
    return {"items": items[start : start + size], **_page(len(items), size, start)}


def _readable_table(
    grant: AccessGrant, session: SessionDep, schema: str, table: str
) -> tuple[Table, list[dict[str, Any]]]:
    # 在反射和参数校验前拒绝，避免通过错误差异泄露无权限表或字段。
    if (
        not _is_table_queryable(schema, table)
        or not can_read_table(grant, schema, table)
        or not _is_base_table(session, schema, table)
    ):
        raise HTTPException(status_code=404, detail="table not found")
    try:
        obj = Table(
            table, MetaData(), schema=schema, autoload_with=session.connection()
        )
    except NoSuchTableError as exc:
        raise HTTPException(status_code=404, detail="table not found") from exc
    columns = [
        {
            "name": column.name,
            "type": column.type,
            "nullable": column.nullable,
            "primary_key": column.primary_key,
        }
        for column in obj.columns
    ]
    visible = _permitted_columns(grant, schema, table, _visible_columns(columns, set()))
    if not visible:
        raise HTTPException(status_code=404, detail="table not found")
    return obj, visible


@router.get("/tables/{schema}/{table}")
def describe_database_table(
    schema: str,
    table: str,
    request: Request,
    response: Response,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """分页查看单表可读字段、类型、可空性和主键标记。"""
    response.headers["Cache-Control"] = "private, no-store"
    _, columns = _readable_table(request.scope["access_grant"], session, schema, table)
    return {
        "schema": schema,
        "table": table,
        "columns": columns[offset : offset + limit],
        **_page(len(columns), limit, offset),
    }


@router.get("/query/{schema}/{table}")
def query_database_table(
    schema: str,
    table: str,
    request: Request,
    response: Response,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    order_by: Annotated[str | None, Query()] = None,
    order: Annotated[Literal["asc", "desc"], Query()] = "asc",
    cursor: Annotated[str | None, Query()] = None,
    include_total: Annotated[bool, Query()] = True,
) -> dict[str, Any]:
    """读取单表的白名单列，支持精确等值过滤、排序与分页。"""
    response.headers["Cache-Control"] = "private, no-store"
    grant = request.scope["access_grant"]
    table_obj, metadata = _readable_table(grant, session, schema, table)
    if cursor is not None and offset:
        raise HTTPException(
            status_code=422, detail="cursor cannot be combined with offset"
        )
    pk_columns = [column.name for column in table_obj.primary_key.columns]
    visible_names = {column["name"] for column in metadata}
    visible_order = [column["name"] for column in metadata]

    filter_items: list[tuple[str, str]] = []
    clauses: list[Any] = []
    predicate = row_filter(grant, schema, table)
    if predicate:
        # 只取 table_access 中的常量条件，过滤参数单独绑定。
        clauses.append(text(predicate))
    for key, value in request.query_params.multi_items():
        if key in _RESERVED_QUERY_PARAMS:
            continue
        if key not in visible_names or key not in table_obj.c:
            raise HTTPException(status_code=422, detail=f"unknown filter column: {key}")
        filter_items.append((key, value))
        clauses.append(
            table_obj.c[key] == _coerce_filter_value(table_obj.c[key], value)
        )

    if order_by is not None and (
        order_by not in visible_names or order_by not in table_obj.c
    ):
        raise HTTPException(
            status_code=422, detail=f"unknown order_by column: {order_by}"
        )
    if cursor is not None and len(pk_columns) != 1:
        raise HTTPException(
            status_code=422, detail="cursor requires a single-column primary key"
        )

    total = (
        int(
            session.execute(
                select(func.count()).select_from(table_obj).where(*clauses)
            ).scalar_one()
        )
        if include_total
        else None
    )

    effective_order_by = order_by or (pk_columns[0] if len(pk_columns) == 1 else None)
    effective_order = order if order_by is not None else "asc"
    statement = select(*[table_obj.c[name] for name in visible_order]).where(*clauses)
    sort_column = None
    pk_column = None
    cursor_supported = False
    if effective_order_by is not None:
        sort_column = table_obj.c[effective_order_by]
        pk_column = table_obj.c[pk_columns[0]] if len(pk_columns) == 1 else None
        cursor_supported = bool(
            pk_column is not None
            and pk_column.name in visible_names
            and _cursor_type_supported(sort_column)
            and _cursor_type_supported(pk_column)
        )
        if cursor is not None and not cursor_supported:
            raise HTTPException(
                status_code=422, detail="cursor is unsupported for this ordering"
            )
        sort_expression = (
            sort_column.desc() if effective_order == "desc" else sort_column.asc()
        )
        if sort_column.nullable:
            sort_expression = sort_expression.nulls_last()
        statement = statement.order_by(sort_expression)
        if pk_column is not None and sort_column is not pk_column:
            pk_expression = (
                pk_column.desc() if effective_order == "desc" else pk_column.asc()
            )
            statement = statement.order_by(pk_expression)
        elif pk_column is None:
            statement = statement.order_by(
                *[
                    table_obj.c[name]
                    for name in pk_columns
                    if name != effective_order_by
                ]
            )
        if cursor is not None:
            sort_value, pk_value = _decode_cursor(
                cursor,
                schema=schema,
                table=table,
                filter_items=filter_items,
                order_by=effective_order_by,
                order=effective_order,
                sort_column=sort_column,
                pk_column=pk_column,
            )
            statement = statement.where(
                _keyset_clause(
                    sort_column,
                    pk_column,
                    sort_value=sort_value,
                    pk_value=pk_value,
                    order=effective_order,
                )
            )
    else:
        statement = statement.order_by(
            *[table_obj.c[name] for name in visible_order if name in pk_columns]
        )

    rows = list(
        session.execute(statement.limit(limit + 1).offset(0 if cursor else offset))
        .mappings()
        .all()
    )
    page_rows = rows[:limit]
    items = [
        {key: _json_safe(value) for key, value in row.items()} for row in page_rows
    ]
    next_cursor = None
    if len(rows) > limit and cursor_supported:
        assert sort_column is not None and pk_column is not None
        assert effective_order_by is not None
        last_row = page_rows[-1]
        next_cursor = _encode_cursor(
            schema=schema,
            table=table,
            filter_items=filter_items,
            order_by=effective_order_by,
            order=effective_order,
            sort_value=last_row[effective_order_by],
            pk_value=last_row[pk_columns[0]],
        )
    return {
        "schema": schema,
        "table": table,
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_cursor": next_cursor,
    }


__all__ = ["router"]
