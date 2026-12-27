"""GET /v2/db/* 只读表查询契约测试。

覆盖元数据列表、commerce.shops 查询+过滤+分页、Decimal/时间/JSON
序列化、非法表/列 404/422、非管理 Key 无页面、无 key 401、敏感表
不出现且不可查。数据一律 TEST_ 前缀，经 db_engine 真实提交后用
fixture 清理。
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import event, inspect, text
from sqlalchemy.engine import Inspector

from tts_erp_v2.access import Role, UserCredential, _access
from tts_erp_v2.accounts.route_pages import required_pages
from tts_erp_v2.accounts.table_access import TABLE_RULES

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

_SHOP_PREFIX = "TEST_DBQ_%"
_ORDER_PREFIX = "TEST_DBQ_%"


def _wipe_orders(db_engine) -> None:
    with db_engine.begin() as conn:
        # pi-lens-ignore: python-sql-injection — literal SQL, LIKE prefix is constant
        conn.execute(
            text("DELETE FROM commerce.sales_orders WHERE order_id LIKE 'TEST_DBQ_%'")
        )


def _wipe_shops(db_engine) -> None:
    _wipe_orders(db_engine)
    with db_engine.begin() as conn:
        # pi-lens-ignore: python-sql-injection — literal SQL, LIKE prefix is constant
        conn.execute(text("DELETE FROM commerce.shops WHERE shop_id LIKE 'TEST_DBQ_%'"))


@pytest.fixture()
def seeded_shops(db_engine) -> Iterator[dict[str, object]]:
    """Seed three TEST_ shops and one TEST_ order for query assertions."""
    _wipe_shops(db_engine)
    with db_engine.begin() as conn:
        for shop_id, platform, account_name, status in (
            ("TEST_DBQ_a", "tiktok", "TEST_dbq_group", "active"),
            ("TEST_DBQ_b", "tiktok", "TEST_dbq_group", "active"),
            ("TEST_DBQ_c", "miaoshou", "TEST_dbq_other", "suspended"),
        ):
            # pi-lens-ignore: python-sql-injection — literal SQL, bound params only
            conn.execute(
                text(
                    "INSERT INTO commerce.shops "
                    "(platform, shop_id, account_name, status, plugin_metadata) "
                    "VALUES (:platform, :shop_id, :account_name, :status, "
                    '\'{"tag": "TEST_dbq"}\'::jsonb)'
                ),
                {
                    "platform": platform,
                    "shop_id": shop_id,
                    "account_name": account_name,
                    "status": status,
                },
            )
        shop_pk = conn.execute(
            text("SELECT id FROM commerce.shops WHERE shop_id = 'TEST_DBQ_a'")
        ).scalar_one()
        # pi-lens-ignore: python-sql-injection — literal SQL, bound params only
        conn.execute(
            text(
                "INSERT INTO commerce.sales_orders "
                "(shop_pk, order_id, status, currency, payment_amount, "
                " order_time) "
                "VALUES (:shop_pk, 'TEST_DBQ_order', 'PAID', 'USD', 12.34, "
                "'2026-01-02T03:04:05+00:00')"
            ),
            {"shop_pk": shop_pk},
        )
    yield {"shop_pk": shop_pk}
    _wipe_shops(db_engine)


@pytest.fixture()
def seeded_cursor_shops(db_engine) -> Iterator[None]:
    _wipe_shops(db_engine)
    with db_engine.begin() as conn:
        for shop_id, opened_date in (
            ("TEST_DBQ_null", None),
            ("TEST_DBQ_null_b", None),
            ("TEST_DBQ_first_a", "2026-01-01"),
            ("TEST_DBQ_first_b", "2026-01-01"),
            ("TEST_DBQ_last", "2026-02-01"),
        ):
            conn.execute(
                text(
                    "INSERT INTO commerce.shops "
                    "(platform, shop_id, account_name, opened_date, plugin_metadata) "
                    "VALUES ('tiktok', :shop_id, 'TEST_dbq_cursor', :opened_date, '{}')"
                ),
                {"shop_id": shop_id, "opened_date": opened_date},
            )
    yield
    _wipe_shops(db_engine)


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


# ---------- 认证与权限 ----------


def test_db_endpoints_require_auth(api_client) -> None:
    assert api_client.get("/v2/db/tables").status_code == 401
    assert api_client.get("/v2/db/query/commerce/shops").status_code == 401


def _session(monkeypatch, *pages: str) -> dict[str, str]:
    user = UserCredential(
        user_id=14,
        username="TEST_dbq",
        display_name="TEST_dbq",
        role=Role.READONLY,
        pages=frozenset(pages),
    )
    monkeypatch.setattr(_access, "authenticate_session_cookie", {"TEST_dbq": user}.get)
    return {"Cookie": "tts_erp_session=TEST_dbq"}


def test_non_admin_key_has_no_page_grants(api_client, readonly_key) -> None:
    headers = _auth(readonly_key)
    tables = api_client.get("/v2/db/tables", headers=headers)
    assert tables.status_code == 200, tables.text
    assert tables.json() == {"items": [], "total": 0}
    for route in ("tables", "query"):
        r = api_client.get(f"/v2/db/{route}/commerce/shops", headers=headers)
        assert r.status_code == 404 and r.json() == {"detail": "table not found"}


def test_directory_search_page_and_detail(api_client, admin_key) -> None:
    headers = _auth(admin_key)
    path = "/v2/db/tables"
    params = {"schema": " COMMERCE ", "q": "COMMERCE.Products_", "limit": 1}
    page = api_client.get(path, params=params, headers=headers).json()
    assert page["total"] >= 2
    assert page["next_offset"] == 1 and page["offset"] == 0 and page["limit"] == 1
    [first] = page["items"]
    assert first["schema"] == "commerce" and first["table"] == "products_sku"
    assert "columns" not in first
    page2 = api_client.get(path, params={**params, "offset": 1}, headers=headers).json()
    assert page2["items"][0]["table"] == "products_spu"
    assert page2["total"] == page["total"]
    empty = api_client.get(
        path, params={**params, "offset": page["total"]}, headers=headers
    )
    assert empty.json()["next_offset"] is None and empty.json()["items"] == []
    detail_path = f"{path}/commerce/products_sku"
    detail = api_client.get(detail_path, params={"limit": 1}, headers=headers).json()
    assert len(detail["columns"]) == 1 and detail["next_offset"] == 1
    assert detail["total"] == first["column_count"] > 1
    for url in (path, detail_path):
        for invalid in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
            assert (
                api_client.get(url, params=invalid, headers=headers).status_code == 422
            )


def test_rules_match_real_table_columns_and_row_conditions(api_client, monkeypatch):
    for (schema, table), rule in TABLE_RULES.items():
        pages = required_pages("GET", rule.route)
        assert pages, rule.route
        headers = _session(monkeypatch, pages[0])
        detail = api_client.get(f"/v2/db/tables/{schema}/{table}", headers=headers)
        assert detail.status_code == 200, (schema, table, detail.text)
        assert {c["name"] for c in detail.json()["columns"]} == rule.columns, table
        result = api_client.get(
            f"/v2/db/query/{schema}/{table}?limit=1", headers=headers
        )
        assert result.status_code == 200, (schema, table, result.text)
        denied = _session(monkeypatch, "page:users")
        assert (
            api_client.get(f"/v2/db/query/{schema}/{table}", headers=denied).status_code
            == 404
        )


def test_hidden_columns_and_management_rows(
    api_client, monkeypatch, seeded_shops, admin_key
):
    # A valid low-privilege cookie must win even when sent with an admin key.
    headers = {**_auth(admin_key), **_session(monkeypatch, "page:dashboard")}
    url = "/v2/db/query/commerce/shops"
    for params in ({"order_by": "plugin_metadata"}, {"plugin_metadata": "{}"}):
        assert api_client.get(url, params=params, headers=headers).status_code == 422
    rows = api_client.get(
        url, params={"account_name": "TEST_dbq_group"}, headers=headers
    )
    assert rows.json()["total"] == 0
    manager = _session(monkeypatch, "page:shops")
    scoped = api_client.get(
        url, params={"account_name": "TEST_dbq_group"}, headers=manager
    )
    assert scoped.json()["total"] == 2
    assert "plugin_metadata" not in scoped.json()["items"][0]
    assert (
        api_client.get(
            "/v2/db/tables/finance_next/payouts", headers=manager
        ).status_code
        == 404
    )


# ---------- GET /v2/db/tables ----------


def test_tables_lists_metadata_for_visible_tables(api_client, admin_key) -> None:
    r = api_client.get("/v2/db/tables", headers=_auth(admin_key))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == len(body["items"])
    by_key = {(item["schema"], item["table"]): item for item in body["items"]}

    assert ("commerce", "shops") in by_key
    shops = by_key[("commerce", "shops")]
    columns = {col["name"]: col for col in shops["columns"]}
    assert columns["id"]["primary_key"] is True
    assert columns["id"]["nullable"] is False
    assert columns["shop_id"]["primary_key"] is False
    assert columns["shop_id"]["nullable"] is False
    assert isinstance(columns["shop_id"]["type"], str)
    assert columns["account_name"]["nullable"] is True
    assert "credential_id" not in columns
    assert {"name", "type", "nullable", "primary_key"} == set(columns["shop_id"].keys())

    for schema, table in by_key:
        assert not schema.startswith("pg_")
        assert schema != "information_schema"

    listed = set(by_key)
    assert ("integration", "credentials") not in listed
    assert ("integration", "tiktok_app_credentials") not in listed
    assert ("security", "api_keys") not in listed
    assert ("security", "user_sessions") not in listed
    assert ("security", "users") not in listed
    assert ("config", "runtime_config_secrets") not in listed

    sensitive_parts = (
        "password",
        "token",
        "api_key",
        "secret",
        "credential",
        "cipher",
        "encrypted",
    )
    for item in body["items"]:
        for column in item["columns"]:
            lowered = column["name"].lower()
            assert not any(part in lowered for part in sensitive_parts), (
                f"敏感列泄漏到元数据: {item['schema']}.{item['table']}.{column['name']}"
            )


# ---------- GET /v2/db/query/{schema}/{table} ----------


def test_query_shops_filter_and_pagination(api_client, admin_key, seeded_shops) -> None:
    r = api_client.get(
        "/v2/db/query/commerce/shops",
        params={
            "account_name": "TEST_dbq_group",
            "order_by": "shop_id",
            "order": "asc",
            "limit": 1,
            "offset": 1,
        },
        headers=_auth(admin_key),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["schema"] == "commerce"
    assert body["table"] == "shops"
    assert body["total"] == 2
    assert body["limit"] == 1
    assert body["offset"] == 1
    assert len(body["items"]) == 1
    assert body["items"][0]["shop_id"] == "TEST_DBQ_b"
    assert body["items"][0]["platform"] == "tiktok"
    assert body["items"][0]["plugin_metadata"] == {"tag": "TEST_dbq"}
    assert "credential_id" not in body["items"][0]

    desc = api_client.get(
        "/v2/db/query/commerce/shops",
        params={
            "account_name": "TEST_dbq_group",
            "order_by": "shop_id",
            "order": "desc",
            "limit": 1,
            "offset": 0,
        },
        headers=_auth(admin_key),
    )
    assert desc.status_code == 200, desc.text
    assert desc.json()["items"][0]["shop_id"] == "TEST_DBQ_b"
    assert desc.json()["total"] == 2


def test_query_defaults_and_no_match(api_client, admin_key, seeded_shops) -> None:
    r = api_client.get(
        "/v2/db/query/commerce/shops",
        params={"shop_id": "TEST_DBQ_c"},
        headers=_auth(admin_key),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    assert body["limit"] == 100
    assert body["offset"] == 0
    assert body["items"][0]["platform"] == "miaoshou"

    missing = api_client.get(
        "/v2/db/query/commerce/shops",
        params={"shop_id": "TEST_DBQ_missing"},
        headers=_auth(admin_key),
    )
    assert missing.status_code == 200, missing.text
    assert missing.json()["items"] == []
    assert missing.json()["total"] == 0


def test_query_serializes_decimal_datetime_and_supports_typed_filter(
    api_client, admin_key, seeded_shops
) -> None:
    r = api_client.get(
        "/v2/db/query/commerce/sales_orders",
        params={"order_id": "TEST_DBQ_order", "payment_amount": "12.34"},
        headers=_auth(admin_key),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1, body
    row = body["items"][0]
    assert row["order_id"] == "TEST_DBQ_order"
    assert isinstance(row["payment_amount"], str)
    assert row["payment_amount"] == "12.3400"
    assert isinstance(row["order_time"], str)
    assert row["order_time"] == "2026-01-02T03:04:05+00:00"
    assert row["status"] == "PAID"
    assert isinstance(row["id"], int)


@pytest.mark.parametrize(
    ("schema", "table"),
    [
        ("commerce", "no_such_table"),
        ("no_such_schema", "shops"),
        ("information_schema", "tables"),
        ("public", "alembic_version"),
        ("integration", "credentials"),
        ("integration", "tiktok_app_credentials"),
        ("security", "api_keys"),
        ("security", "user_sessions"),
        ("security", "users"),
        ("config", "runtime_config_secrets"),
    ],
)
def test_query_unavailable_or_sensitive_table_is_404(
    api_client, admin_key, schema, table
) -> None:
    r = api_client.get(
        f"/v2/db/query/{schema}/{table}",
        headers=_auth(admin_key),
    )
    assert r.status_code == 404, r.text


def test_query_unknown_or_hidden_filter_and_order_column_is_422(
    api_client, admin_key, seeded_shops
) -> None:
    headers = _auth(admin_key)
    assert (
        api_client.get(
            "/v2/db/query/commerce/shops",
            params={"no_such_column": "x"},
            headers=headers,
        ).status_code
        == 422
    )
    assert (
        api_client.get(
            "/v2/db/query/commerce/shops",
            params={"credential_id": "1"},
            headers=headers,
        ).status_code
        == 422
    )
    assert (
        api_client.get(
            "/v2/db/query/commerce/shops",
            params={"order_by": "no_such_column"},
            headers=headers,
        ).status_code
        == 422
    )
    assert (
        api_client.get(
            "/v2/db/query/commerce/shops",
            params={"order_by": "credential_id"},
            headers=headers,
        ).status_code
        == 422
    )


def test_query_validates_pagination_order_and_filter_values(
    api_client, admin_key, seeded_shops
) -> None:
    headers = _auth(admin_key)
    base = "/v2/db/query/commerce/shops"
    for params in (
        {"limit": "0"},
        {"limit": "501"},
        {"offset": "-1"},
        {"order": "sideways"},
        {"id": "not-a-number"},
    ):
        r = api_client.get(base, params=params, headers=headers)
        assert r.status_code == 422, (params, r.text)


# ---------- 性能：可选总数、游标分页与反射 ----------


def test_query_can_skip_total_count(
    api_client, admin_key, seeded_shops, db_engine
) -> None:
    count_statements: list[str] = []

    def capture_count(_conn, _cursor, statement, _params, _context, _executemany):
        normalized = " ".join(statement.lower().split())
        if "count(" in normalized and "commerce.sales_orders" in normalized:
            count_statements.append(normalized)

    event.listen(db_engine, "before_cursor_execute", capture_count)
    try:
        r = api_client.get(
            "/v2/db/query/commerce/sales_orders",
            params={"order_id": "TEST_DBQ_order", "include_total": "false"},
            headers=_auth(admin_key),
        )
    finally:
        event.remove(db_engine, "before_cursor_execute", capture_count)

    assert r.status_code == 200, r.text
    assert r.json()["total"] is None
    assert count_statements == []


@pytest.mark.parametrize(
    ("direction", "expected"),
    [
        (
            "asc",
            [
                "TEST_DBQ_first_a",
                "TEST_DBQ_first_b",
                "TEST_DBQ_last",
                "TEST_DBQ_null",
                "TEST_DBQ_null_b",
            ],
        ),
        (
            "desc",
            [
                "TEST_DBQ_last",
                "TEST_DBQ_first_b",
                "TEST_DBQ_first_a",
                "TEST_DBQ_null_b",
                "TEST_DBQ_null",
            ],
        ),
    ],
)
def test_query_cursor_pages_duplicate_and_null_sort_values(
    api_client, admin_key, seeded_cursor_shops, direction, expected
) -> None:
    params = {
        "account_name": "TEST_dbq_cursor",
        "order_by": "opened_date",
        "order": direction,
        "limit": 2,
        "include_total": "false",
    }
    shop_ids: list[str] = []
    pages = 0
    cursor = None
    while True:
        page_params = dict(params)
        if cursor is not None:
            page_params["cursor"] = cursor
        r = api_client.get(
            "/v2/db/query/commerce/shops",
            params=page_params,
            headers=_auth(admin_key),
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["total"] is None
        shop_ids.extend(item["shop_id"] for item in body["items"])
        pages += 1
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert pages == 3
    assert shop_ids == expected
    assert len(set(shop_ids)) == 5


def test_query_cursor_rejects_offset_and_changed_filters(
    api_client, admin_key, seeded_cursor_shops
) -> None:
    first = api_client.get(
        "/v2/db/query/commerce/shops",
        params={
            "account_name": "TEST_dbq_cursor",
            "order_by": "opened_date",
            "limit": 1,
        },
        headers=_auth(admin_key),
    )
    assert first.status_code == 200, first.text
    cursor = first.json()["next_cursor"]
    assert cursor is not None

    with_offset = api_client.get(
        "/v2/db/query/commerce/shops",
        params={"cursor": cursor, "offset": 1},
        headers=_auth(admin_key),
    )
    changed_filter = api_client.get(
        "/v2/db/query/commerce/shops",
        params={
            "cursor": cursor,
            "account_name": "TEST_dbq_other",
            "order_by": "opened_date",
        },
        headers=_auth(admin_key),
    )
    changed_order = api_client.get(
        "/v2/db/query/commerce/shops",
        params={
            "cursor": cursor,
            "account_name": "TEST_dbq_cursor",
            "order_by": "opened_date",
            "order": "desc",
        },
        headers=_auth(admin_key),
    )
    changed_order_by = api_client.get(
        "/v2/db/query/commerce/shops",
        params={
            "cursor": cursor,
            "account_name": "TEST_dbq_cursor",
            "order_by": "shop_id",
        },
        headers=_auth(admin_key),
    )
    malformed = api_client.get(
        "/v2/db/query/commerce/shops",
        params={"cursor": "not-a-cursor"},
        headers=_auth(admin_key),
    )

    assert with_offset.status_code == 422
    assert changed_filter.status_code == 422
    assert changed_order.status_code == 422
    assert changed_order_by.status_code == 422
    assert malformed.status_code == 422


def test_query_composite_primary_key_keeps_offset_pagination(
    api_client, admin_key, db_engine, monkeypatch
) -> None:
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE commerce.test_dbq_composite ("
                "id_a BIGINT NOT NULL, id_b BIGINT NOT NULL, "
                "created_at TIMESTAMPTZ NOT NULL, "
                "PRIMARY KEY (id_a, id_b))"
            )
        )
        conn.execute(
            text(
                "INSERT INTO commerce.test_dbq_composite (id_a, id_b, created_at) "
                "VALUES (1, 1, '2026-01-01T00:00:00+00:00'), "
                "(1, 2, '2026-01-01T00:00:00+00:00')"
            )
        )
    try:
        from tts_erp_v2.api.v2 import db_query

        monkeypatch.setattr(db_query, "_TABLES_METADATA_CACHE", None)
        search = "/v2/db/tables?schema=commerce&q=test_dbq_composite"
        assert api_client.get(search, headers=_auth(admin_key)).json()["total"] == 1
        viewer = _session(monkeypatch, "page:dashboard", "page:shops")
        assert api_client.get(search, headers=viewer).json()["total"] == 0
        for route in ("tables", "query"):
            url = f"/v2/db/{route}/commerce/test_dbq_composite"
            assert api_client.get(url, headers=viewer).status_code == 404
        r = api_client.get(
            "/v2/db/query/commerce/test_dbq_composite",
            params={"order_by": "created_at", "limit": 1},
            headers=_auth(admin_key),
        )
        assert r.status_code == 200, r.text
        assert len(r.json()["items"]) == 1
        assert r.json()["next_cursor"] is None

        cursor_response = api_client.get(
            "/v2/db/query/commerce/test_dbq_composite",
            params={"cursor": "unsupported"},
            headers=_auth(admin_key),
        )
        assert cursor_response.status_code == 422
    finally:
        with db_engine.begin() as conn:
            conn.execute(text("DROP TABLE commerce.test_dbq_composite"))


def test_query_uses_one_reflection_for_target_table(
    api_client, admin_key, seeded_shops, monkeypatch
) -> None:
    calls: list[str] = []
    methods = (
        "get_schema_names",
        "get_table_names",
        "get_columns",
        "get_pk_constraint",
    )
    originals = {name: getattr(Inspector, name) for name in methods}

    for name, original in originals.items():

        def tracked(self, *args, _original=original, _name=name, **kwargs):
            calls.append(_name)
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(Inspector, name, tracked)

    r = api_client.get(
        "/v2/db/query/commerce/shops",
        params={"shop_id": "TEST_DBQ_a"},
        headers=_auth(admin_key),
    )

    assert r.status_code == 200, r.text
    assert len(calls) <= 2, calls


def test_nonnull_desc_order_matches_cursor_index(
    api_client, admin_key, db_engine
) -> None:
    statements: list[str] = []

    def capture_query(_conn, _cursor, statement, _params, _context, _executemany):
        if "integration.sync_jobs" in statement and "ORDER BY" in statement:
            statements.append(" ".join(statement.split()))

    event.listen(db_engine, "before_cursor_execute", capture_query)
    try:
        r = api_client.get(
            "/v2/db/query/integration/sync_jobs",
            params={
                "job_name": "TEST_DBQ_missing",
                "order_by": "started_at",
                "order": "desc",
                "include_total": "false",
            },
            headers=_auth(admin_key),
        )
    finally:
        event.remove(db_engine, "before_cursor_execute", capture_query)

    assert r.status_code == 200, r.text
    assert len(statements) == 1
    assert "started_at DESC," in statements[0]
    assert "started_at DESC NULLS LAST" not in statements[0]


def test_query_rejects_views(api_client, admin_key, db_engine) -> None:
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE VIEW reporting.test_dbq_view AS "
                "SELECT id, job_name, started_at, status "
                "FROM integration.sync_jobs"
            )
        )
    try:
        r = api_client.get(
            "/v2/db/query/reporting/test_dbq_view",
            headers=_auth(admin_key),
        )
        assert r.status_code == 404
    finally:
        with db_engine.begin() as conn:
            conn.execute(text("DROP VIEW reporting.test_dbq_view"))


def test_query_json_sort_does_not_emit_unreadable_cursor(
    api_client, admin_key, db_engine
) -> None:
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE commerce.test_dbq_json_cursor ("
                "id BIGINT PRIMARY KEY, payload JSONB NOT NULL)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO commerce.test_dbq_json_cursor (id, payload) "
                "VALUES (1, CAST(:first AS jsonb)), (2, CAST(:second AS jsonb))"
            ),
            {"first": '{"a":1}', "second": '{"a":2}'},
        )
    try:
        r = api_client.get(
            "/v2/db/query/commerce/test_dbq_json_cursor",
            params={"order_by": "payload", "limit": 1},
            headers=_auth(admin_key),
        )
        assert r.status_code == 200, r.text
        assert len(r.json()["items"]) == 1
        assert r.json()["next_cursor"] is None

        cursor_response = api_client.get(
            "/v2/db/query/commerce/test_dbq_json_cursor",
            params={"order_by": "payload", "cursor": "unsupported"},
            headers=_auth(admin_key),
        )
        assert cursor_response.status_code == 422
    finally:
        with db_engine.begin() as conn:
            conn.execute(text("DROP TABLE commerce.test_dbq_json_cursor"))


def test_keyset_uses_tuple_comparison_for_nonnull_sort() -> None:
    from datetime import UTC, datetime

    from tts_erp_v2.api.v2.db_query import _keyset_clause
    from tts_erp_v2.db.models.integration import SyncJob

    table = SyncJob.__table__
    clause = _keyset_clause(
        table.c.started_at,
        table.c.id,
        sort_value=datetime.now(UTC),
        pk_value=100,
        order="desc",
    )
    compiled = str(clause)

    assert "(integration.sync_jobs.started_at, integration.sync_jobs.id) <" in compiled
    assert "started_at IS NULL" not in compiled


def test_sync_jobs_cursor_query_uses_index_only_scan(db_engine) -> None:
    with db_engine.begin() as connection:
        connection.execute(text("SET LOCAL plan_cache_mode = force_generic_plan"))
        connection.execute(text("SET LOCAL enable_seqscan = off"))
        connection.execute(text("SET LOCAL enable_bitmapscan = off"))
        connection.execute(
            text(
                "PREPARE TEST_mcp_cursor (text, text, timestamptz, bigint) AS "
                "SELECT id FROM integration.sync_jobs "
                "WHERE job_name=$1 AND status=$2 AND (started_at, id) < ($3, $4) "
                "ORDER BY started_at DESC, id DESC LIMIT 100"
            )
        )
        try:
            plan = connection.execute(
                text(
                    "EXPLAIN (FORMAT JSON) EXECUTE TEST_mcp_cursor("
                    "'TEST_JOB', 'succeeded', now(), 0)"
                )
            ).scalar_one()[0]["Plan"]
        finally:
            connection.execute(text("DEALLOCATE TEST_mcp_cursor"))

    def nodes(node):
        yield node
        for child in node.get("Plans", []):
            yield from nodes(child)

    assert any(
        node.get("Index Name") == "ix_sync_jobs_name_status_started_id"
        and node["Node Type"] == "Index Only Scan"
        for node in nodes(plan)
    )


def test_sync_jobs_cursor_index_is_declared(db_engine) -> None:
    indexes = inspect(db_engine).get_indexes("sync_jobs", schema="integration")
    index = next(
        item
        for item in indexes
        if item["name"] == "ix_sync_jobs_name_status_started_id"
    )
    assert index["column_names"] == ["job_name", "status", "started_at", "id"]


def test_tables_metadata_cache_expires_after_ttl(
    api_client, admin_key, monkeypatch
) -> None:
    from tts_erp_v2.api.v2 import db_query

    now = [1000.0]
    monkeypatch.setattr(db_query, "monotonic", lambda: now[0], raising=False)
    monkeypatch.setattr(db_query, "_TABLES_METADATA_CACHE", None, raising=False)
    calls = 0
    original = Inspector.get_multi_columns

    def tracked(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Inspector, "get_multi_columns", tracked)
    counts = [0]
    for _ in range(2):
        r = api_client.get("/v2/db/tables", headers=_auth(admin_key))
        assert r.status_code == 200, r.text
        counts.append(calls)
    now[0] += 61
    r = api_client.get("/v2/db/tables", headers=_auth(admin_key))
    assert r.status_code == 200, r.text
    counts.append(calls)

    assert counts[1] > 0
    assert counts[2] == counts[1]
    assert counts[3] == counts[1] * 2
