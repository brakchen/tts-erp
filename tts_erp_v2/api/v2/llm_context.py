"""Authenticated ERP data dictionary built from mounted routes and safe catalog metadata."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated, Any, TypedDict

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.access import (
    AccessEffect,
    AccessGrant,
    AccessRequest,
    Role,
    authorize_grant,
)
from tts_erp_v2.accounts.table_access import can_read_table, is_table_admin
from tts_erp_v2.analytics.spu_profitability import REPORTING_TIMEZONE
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2.db_query import _is_table_queryable
from tts_erp_v2.reporting.purchase_cost import DEFAULT_PURCHASE_UNIT_COST_CNY

router = APIRouter(prefix="/v2/llm-context", tags=["llm-context"])

_SCHEMA_VERSION = "v2-1"
_LLM_SCHEMA_CACHE_TTL_SECONDS = 60.0
_TableMetadata = tuple[tuple[str, str, int | None], ...]
_LLM_SCHEMA_CACHE: tuple[float, _TableMetadata] | None = None
_CACHE_CONTROL = "private, no-store, no-cache"


# Static business domains do not advertise specific tables or row counts.
_SCHEMAS = [
    ("integration", "Integration and synchronization"),
    ("commerce", "TikTok sales and products"),
    ("procurement", "Purchase prices and transaction history"),
    ("fulfillment", "Logistics"),
    ("after_sales", "Returns and cancellations"),
    ("finance", "Statements and payouts"),
    ("reporting", "Shop fees and focused products"),
    ("fx", "Cached exchange rates"),
    ("security", "Access control"),
    ("media", "Media assets and shared video packs"),
]


def _introspect_schemas(session: Session) -> _TableMetadata:
    """Read ordinary and partitioned tables in one catalog query."""
    rows = session.execute(
        text(
            "SELECT n.nspname, c.relname, s.n_live_tup "
            "FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_catalog.pg_stat_user_tables s ON s.relid = c.oid "
            "WHERE c.relkind IN ('r', 'p') "
            "AND pg_catalog.has_table_privilege(c.oid, 'SELECT') "
            "ORDER BY n.nspname, c.relname"
        )
    )
    return tuple((schema, table, count) for schema, table, count in rows)


def _cached_introspect_schemas(session: Session) -> _TableMetadata:
    """Cache only immutable metadata. A failed lookup never replaces the cache."""
    global _LLM_SCHEMA_CACHE
    now = monotonic()
    cached = _LLM_SCHEMA_CACHE
    if cached is not None and now - cached[0] < _LLM_SCHEMA_CACHE_TTL_SECONDS:
        return cached[1]
    rows = tuple(
        (schema, table, count)
        for schema, table, count in _introspect_schemas(session)
        if _is_table_queryable(schema, table)
    )
    _LLM_SCHEMA_CACHE = (now, rows)
    return rows


def _visible_tables(session: Session, grant: AccessGrant) -> tuple[str, bool]:
    """Apply the current grant on every request, including cache hits."""
    try:
        rows = _cached_introspect_schemas(session)
    except Exception:  # noqa: BLE001 — preserve the guide without database diagnostics
        return "_Table catalog temporarily unavailable._", False

    show_counts = is_table_admin(grant)
    lines: list[str] = []
    previous_schema = None
    for schema, table, count in rows:
        if not can_read_table(grant, schema, table):
            continue
        if schema != previous_schema:
            if previous_schema is not None:
                lines.append("")
            previous_schema = schema
            lines.extend([f"### {schema}", ""])
            if show_counts:
                lines.extend(["| table | ~rows |", "| --- | ---: |"])
        if show_counts:
            estimate = f"{count:,}" if count is not None else "—"
            lines.append(f"| `{schema}.{table}` | {estimate} |")
        else:
            lines.append(f"- `{schema}.{table}`")
    if previous_schema is None:
        lines.append("_No tables are visible to this caller._")
    return "\n".join(lines), previous_schema is not None


# Select the workflows shown to clients, without maintaining another URL/role matrix.
_OPERATIONS = {
    "list_shops",
    "get_channel_account",
    "list_products_spu",
    "get_channel_product",
    "list_sales_orders",
    "get_sales_order",
    "list_sales_order_lines",
    "list_spu_roi",
    "coverage_report",
    "list_missing_cost_products",
    "manual_costs_page",
    "list_purchase_prices",
    "submit_purchase_price",
    "trigger_sync_job",
    "healthz",
    "endpoints_index",
    "get_llm_context",
    "list_database_tables",
}


def _introspect_endpoints(
    request: Request, grant: AccessGrant, *, has_tables: bool
) -> str:
    # Import after app construction, just as /endpoints walks lazy included routers.
    from tts_erp_v2.app import _walk_v2_routes

    selected = _OPERATIONS
    if has_tables:
        selected = selected | {"describe_database_table", "query_database_table"}
    lines = [
        (
            "Selected routes for this caller. Query parameters, shop scope and table grants "
            "can further restrict access. Use GET for analysis."
        ),
        "",
        "| Method | Path | Minimum role |",
        "| --- | --- | --- |",
    ]
    operations = sorted(
        (route["path"], method)
        for route in _walk_v2_routes(request.app.routes)
        if route["name"] in selected
        for method in route["methods"]
    )
    for path, method in operations:
        decision = authorize_grant(
            AccessRequest(
                method=method, route_path=path, accepts_html=False, client_ip=""
            ),
            grant,
        )
        if decision.effect is not AccessEffect.ALLOW:
            continue
        role = decision.required_role
        lines.append(f"| {method} | `{path}` | {role.value if role else 'exempt'} |")
    return "\n".join(lines)


class _Section(TypedDict):
    id: str
    title: str
    body: str


def _sections(request: Request, session: Session) -> list[_Section]:
    grant: AccessGrant = request.scope["access_grant"]
    tables, has_tables = _visible_tables(session, grant)
    roles = " < ".join(role.value for role in sorted(Role, key=lambda role: role.level))
    return [
        {
            "id": "overview",
            "title": "System overview",
            "body": (
                "tts-erp v2 combines TikTok Shop and Miaoshou data in PostgreSQL. "
                "FastAPI serves the API. A separate APScheduler sync-worker refreshes data.\n\n"
                "Use an ERP session or, where supported, `Authorization: Bearer <key>` or "
                f"`X-API-Key`. Route roles rank `{roles}`. A handler can also require a "
                "site session or page permission. Non-admin keys have no table grants."
            ),
        },
        {
            "id": "schemas_overview",
            "title": "Business domains",
            "body": "\n".join(
                f"- `{schema}` — {domain}" for schema, domain in _SCHEMAS
            ),
        },
        {
            "id": "cost_profit",
            "title": "Cost & profit semantics",
            "body": (
                "Profit calculations use one effective **purchase price** per SPU. "
                "In `tts_erp_v2.reporting.purchase_cost`, the current manual entry "
                "is the only price source. "
                f"Missing prices use a {DEFAULT_PURCHASE_UNIT_COST_CNY} CNY per-unit estimate "
                "for SPU profitability. Historical Miaoshou prices and 1688 listing prices "
                "are references and never purchase prices."
            ),
        },
        {
            "id": "query_patterns",
            "title": "Right JOINs (template queries)",
            "body": (
                "Resolve platform IDs to internal `shop_pk` and `spu_pk` before filtering. "
                "Join order lines by `order_pk` and products by `spu_pk`. "
                "For current SPU ROI use `profit_basis=model` with either `shop_pk` for one "
                "shop or `scope=all` across shops."
            ),
        },
        {
            "id": "pitfalls",
            "title": "Known pitfalls",
            "body": (
                "An unsupported filter such as `shop_id` on the sales order list can silently "
                "leave the list unfiltered. Check the returned scope. A retained table can be "
                "historical. Use the profitability API for current results."
            ),
        },
        {
            "id": "versioning",
            "title": "Versioning",
            "body": "v2 launched at `1d8ed0d`. Legacy v1 routes and `public.*` business tables are retired.",
        },
        {
            "id": "tables_live",
            "title": "Visible tables",
            "body": tables,
        },
        {
            "id": "endpoints",
            "title": "v2 API surface",
            "body": _introspect_endpoints(request, grant, has_tables=has_tables),
        },
        {
            "id": "business_rules",
            "title": "Business rules",
            "body": (
                f"SPU profitability uses the `{REPORTING_TIMEZONE}` calendar across shops. "
                "Distinguish epoch seconds from milliseconds. Check each row's currency "
                "before aggregating and preserve decimal precision. Use the endpoint's pagination "
                "contract. For cursor pagination, reuse `next_cursor` with unchanged filters."
            ),
        },
        {
            "id": "secrets_hygiene",
            "title": "What you must NEVER include",
            "body": (
                "Keep API keys, session cookies, app secrets, encryption keys, access tokens, "
                "shop ciphers and credential rows out of answers and logs."
            ),
        },
    ]


def _markdown(sections: list[_Section]) -> str:
    lines = ["# tts-erp LLM Context — Table of Contents", ""]
    for position, section in enumerate(sections, 1):
        lines.append(f"{position}. [{section['title']}](#{section['id']})")
    for section in sections:
        lines.extend(
            [
                "",
                f'<a id="{section["id"]}"></a>',
                f"## {section['title']}",
                "",
                section["body"],
            ]
        )
    return "\n".join(lines) + "\n"


@router.get("", summary="Self-describing system + data dictionary for LLM agents")
def get_llm_context(
    request: Request,
    format: str = Query(
        default="md",
        description="Output format. `md` (default, text/markdown) or `json` "
        "(structured envelope around the same content).",
        pattern="^(md|markdown|json)$",
    ),
    *,
    session: Annotated[Session, Depends(get_session)],
) -> Any:
    """Return the business guide and a table directory for the current caller."""
    sections = _sections(request, session)
    markdown = _markdown(sections)

    if format in ("md", "markdown"):
        return PlainTextResponse(
            content=markdown,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Cache-Control": _CACHE_CONTROL,
                "X-LLM-Context-Schema-Version": _SCHEMA_VERSION,
            },
        )

    # JSON envelope
    return JSONResponse(
        {
            "schema_version": _SCHEMA_VERSION,
            "generated_at": datetime.now(UTC).isoformat(),
            "host": os.environ.get(
                "TTS_ERP_HOST", "0.0.0.0"
            ),  # pi-lens-ignore: no-server-bind-wildcard — JSON debug field reporting the bind host, NOT a socket bind (uvicorn binds via systemd --host ${TTS_ERP_HOST})
            "sections": sections,
            "markdown": markdown,
        },
        headers={"Cache-Control": _CACHE_CONTROL},
    )


__all__ = ["router"]
