"""/v2/db/* — 通用只读数据库表查询 HTTP API（供 MCP 服务器调用）。

固定契约
--------
* ``GET /v2/db/tables``：列出白名单内的用户 schema BASE TABLE 及可见列元数据。
* ``GET /v2/db/query/{schema}/{table}``：按列等值过滤、排序、分页读取单表。

安全边界
--------
* 只暴露 ``readonly`` 角色（见 ``tts_erp_v2/access/_policy.py``）。
* 标识符一律先经 SQLAlchemy Inspector 反射结果校验，再用 Core ``Table`` /
  ``select()`` 绑定参数查询；不接受 raw SQL、写操作或任意函数。
* 凭证 / 密钥 / 会话相关表整表排除，名称含敏感词的列隐藏；隐藏列也不能作为
  过滤或排序列（422）。
* ``pg_*`` / ``information_schema`` 与 ``public`` 不暴露（v2 业务表不在
  public，也不恢复 v1 public 业务表）。
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    Integer,
    MetaData,
    Numeric,
    Table,
    Time,
    Uuid,
    func,
    inspect,
    select,
)
from sqlalchemy.engine import Inspector

from tts_erp_v2.api.deps import SessionDep

router = APIRouter(prefix="/v2/db", tags=["db"])

_RESERVED_QUERY_PARAMS = frozenset({"limit", "offset", "order_by", "order"})

_EXCLUDED_SCHEMAS = frozenset({"information_schema", "public"})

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


@router.get("/tables")
def list_database_tables(session: SessionDep) -> dict[str, Any]:
    """列出可查询的用户 schema BASE TABLE 与可见列元数据。"""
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
    return {"items": items, "total": len(items)}


@router.get("/query/{schema}/{table}")
def query_database_table(
    schema: str,
    table: str,
    request: Request,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    order_by: Annotated[str | None, Query()] = None,
    order: Annotated[Literal["asc", "desc"], Query()] = "asc",
) -> dict[str, Any]:
    """读取单表的白名单列，支持精确等值过滤、排序与分页。"""
    if not _is_table_queryable(schema, table):
        raise HTTPException(status_code=404, detail="table not found")

    connection = session.connection()
    inspector = inspect(connection)
    if schema not in _allowed_schemas(inspector):
        raise HTTPException(status_code=404, detail="table not found")
    if table not in inspector.get_table_names(schema=schema):
        raise HTTPException(status_code=404, detail="table not found")

    columns = inspector.get_columns(table, schema=schema)
    pk_info = inspector.get_pk_constraint(table, schema=schema) or {}
    pk_columns = set(pk_info.get("constrained_columns") or [])
    metadata = _visible_columns(columns, pk_columns)
    if not metadata:
        raise HTTPException(status_code=404, detail="table not found")
    visible_names = {column["name"] for column in metadata}
    visible_order = [column["name"] for column in metadata]

    table_obj = Table(table, MetaData(), schema=schema, autoload_with=connection)

    clauses = []
    for key, value in request.query_params.multi_items():
        if key in _RESERVED_QUERY_PARAMS:
            continue
        if key not in visible_names or key not in table_obj.c:
            raise HTTPException(status_code=422, detail=f"unknown filter column: {key}")
        clauses.append(
            table_obj.c[key] == _coerce_filter_value(table_obj.c[key], value)
        )

    if order_by is not None and (
        order_by not in visible_names or order_by not in table_obj.c
    ):
        raise HTTPException(
            status_code=422, detail=f"unknown order_by column: {order_by}"
        )

    total = int(
        session.execute(
            select(func.count()).select_from(table_obj).where(*clauses)
        ).scalar_one()
    )

    selected_columns = [table_obj.c[name] for name in visible_order]
    statement = select(*selected_columns).where(*clauses)

    if order_by is not None:
        order_column = table_obj.c[order_by]
        statement = statement.order_by(
            order_column.desc() if order == "desc" else order_column.asc()
        )
        tiebreakers = [
            table_obj.c[name]
            for name in visible_order
            if name in pk_columns and name != order_by
        ]
        if tiebreakers:
            statement = statement.order_by(*tiebreakers)
    else:
        pk_order = [table_obj.c[name] for name in visible_order if name in pk_columns]
        if pk_order:
            statement = statement.order_by(*pk_order)

    statement = statement.limit(limit).offset(offset)
    rows = session.execute(statement).mappings().all()
    items = [{key: _json_safe(value) for key, value in row.items()} for row in rows]
    return {
        "schema": schema,
        "table": table,
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


__all__ = ["router"]
