"""GET /v2/db/* 只读表查询契约测试。

覆盖元数据列表、commerce.shops 查询+过滤+分页、Decimal/时间/JSON
序列化、非法表/列 404/422、readonly key 可访问、无 key 401、敏感表
不出现且不可查。数据一律 TEST_ 前缀，经 db_engine 真实提交后用
fixture 清理。
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import text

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


def _auth(readonly_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {readonly_key}"}


# ---------- 认证与权限 ----------


def test_db_endpoints_require_auth(api_client) -> None:
    assert api_client.get("/v2/db/tables").status_code == 401
    assert api_client.get("/v2/db/query/commerce/shops").status_code == 401


def test_db_endpoints_accept_readonly_key(api_client, readonly_key) -> None:
    tables = api_client.get("/v2/db/tables", headers=_auth(readonly_key))
    assert tables.status_code == 200, tables.text
    query = api_client.get(
        "/v2/db/query/commerce/shops?limit=1",
        headers=_auth(readonly_key),
    )
    assert query.status_code == 200, query.text


# ---------- GET /v2/db/tables ----------


def test_tables_lists_metadata_for_visible_tables(api_client, readonly_key) -> None:
    r = api_client.get("/v2/db/tables", headers=_auth(readonly_key))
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


def test_query_shops_filter_and_pagination(
    api_client, readonly_key, seeded_shops
) -> None:
    r = api_client.get(
        "/v2/db/query/commerce/shops",
        params={
            "account_name": "TEST_dbq_group",
            "order_by": "shop_id",
            "order": "asc",
            "limit": 1,
            "offset": 1,
        },
        headers=_auth(readonly_key),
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
        headers=_auth(readonly_key),
    )
    assert desc.status_code == 200, desc.text
    assert desc.json()["items"][0]["shop_id"] == "TEST_DBQ_b"
    assert desc.json()["total"] == 2


def test_query_defaults_and_no_match(api_client, readonly_key, seeded_shops) -> None:
    r = api_client.get(
        "/v2/db/query/commerce/shops",
        params={"shop_id": "TEST_DBQ_c"},
        headers=_auth(readonly_key),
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
        headers=_auth(readonly_key),
    )
    assert missing.status_code == 200, missing.text
    assert missing.json()["items"] == []
    assert missing.json()["total"] == 0


def test_query_serializes_decimal_datetime_and_supports_typed_filter(
    api_client, readonly_key, seeded_shops
) -> None:
    r = api_client.get(
        "/v2/db/query/commerce/sales_orders",
        params={"order_id": "TEST_DBQ_order", "payment_amount": "12.34"},
        headers=_auth(readonly_key),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1, body
    row = body["items"][0]
    assert row["order_id"] == "TEST_DBQ_order"
    assert isinstance(row["payment_amount"], str)
    assert row["payment_amount"] == "12.3400"
    assert isinstance(row["order_time"], str)
    assert row["order_time"].startswith("2026-01-02T03:04:05")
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
    api_client, readonly_key, schema, table
) -> None:
    r = api_client.get(
        f"/v2/db/query/{schema}/{table}",
        headers=_auth(readonly_key),
    )
    assert r.status_code == 404, r.text


def test_query_unknown_or_hidden_filter_and_order_column_is_422(
    api_client, readonly_key, seeded_shops
) -> None:
    headers = _auth(readonly_key)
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
    api_client, readonly_key, seeded_shops
) -> None:
    headers = _auth(readonly_key)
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
