"""/v2/order-sync 鉴权（anonymous 401 / readonly 403）与 has-data 覆盖状态契约。"""


from __future__ import annotations






from tests.api._order_sync_support import (
    LOGISTICS_ORDER_ID,
    ORDER_ID_1,
    ORDER_ID_2,
    SHOP_ID,
    STATEMENT_ID_1,
    STATEMENT_ID_2,
    _dump_payload,
    _logistics_response,
    _order_response,
    _statement_list_response,
)


# ─── Auth: anonymous 401 ───────────────────────────────────────────


def test_has_data_anonymous_is_401(api_client):
    r = api_client.post(
        "/v2/order-sync/has-data",
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "orders",
            "ids": [ORDER_ID_1],
        },
    )
    assert r.status_code == 401


def test_dumps_anonymous_is_401(api_client):
    r = api_client.post(
        "/v2/order-sync/dumps",
        json=_dump_payload("orders", _order_response([ORDER_ID_1])),
    )
    assert r.status_code == 401


def test_reconcile_anonymous_is_401(api_client):
    r = api_client.post(
        "/v2/order-sync/reconcile",
        json={
            "protocolVersion": 1,
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domains": ["orders"],
            "orders": {"anchorPositions": [0]},
        },
    )
    assert r.status_code == 401


# ─── Auth: readonly 403 ────────────────────────────────────────────


def test_has_data_readonly_is_403(api_client, readonly_key):
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readonly_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "orders",
            "ids": [ORDER_ID_1],
        },
    )
    assert r.status_code == 403


def test_dumps_readonly_is_403(api_client, readonly_key):
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readonly_key}"},
        json=_dump_payload("orders", _order_response([ORDER_ID_1])),
    )
    assert r.status_code == 403


def test_reconcile_readonly_is_403(api_client, readonly_key):
    r = api_client.post(
        "/v2/order-sync/reconcile",
        headers={"Authorization": f"Bearer {readonly_key}"},
        json={
            "protocolVersion": 1,
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domains": ["orders"],
            "orders": {"anchorPositions": [0]},
        },
    )
    assert r.status_code == 403


# ─── has-data: 空库查 covered=false ────────────────────────────────


def test_has_data_orders_empty_db_returns_all_false(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "orders",
            "ids": [ORDER_ID_1, ORDER_ID_2],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["data"]["domain"] == "orders"
    assert body["data"]["covered"] == {ORDER_ID_1: False, ORDER_ID_2: False}


def test_has_data_logistics_empty_db_returns_all_false(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "logistics",
            "ids": [LOGISTICS_ORDER_ID],
        },
    )
    assert r.status_code == 200
    assert r.json()["data"]["covered"] == {LOGISTICS_ORDER_ID: False}


def test_has_data_statements_empty_db_returns_all_false(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "statements",
            "ids": [STATEMENT_ID_1],
        },
    )
    assert r.status_code == 200
    assert r.json()["data"]["covered"] == {STATEMENT_ID_1: False}


# ─── has-data: 插入后查 covered=true ───────────────────────────────


def test_has_data_orders_returns_true_after_dump(api_client, readwrite_key):
    # 先写入订单
    api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "orders",
            _order_response([ORDER_ID_1]),
            endpoint="/api/fulfillment/order/list",
            method="POST",
        ),
    )
    # 查 has-data
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "orders",
            "ids": [ORDER_ID_1, ORDER_ID_2],
        },
    )
    body = r.json()
    assert body["data"]["covered"] == {ORDER_ID_1: True, ORDER_ID_2: False}


def test_has_data_logistics_returns_true_after_dump(api_client, readwrite_key):
    # 先写入物流
    api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "logistics",
            _logistics_response(LOGISTICS_ORDER_ID),
            main_order_id=LOGISTICS_ORDER_ID,
            endpoint="/api/v1/fulfillment/logistic_detail/list",
        ),
    )
    # 查 has-data
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "logistics",
            "ids": [LOGISTICS_ORDER_ID],
        },
    )
    assert r.json()["data"]["covered"] == {LOGISTICS_ORDER_ID: True}


def test_has_data_statements_returns_true_after_dump(api_client, readwrite_key):
    # 先写入结算单
    api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "statements",
            _statement_list_response([STATEMENT_ID_1]),
            endpoint="/api/v1/pay/statement/list/detail",
        ),
    )
    # 查 has-data
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "statements",
            "ids": [STATEMENT_ID_1, STATEMENT_ID_2],
        },
    )
    assert r.json()["data"]["covered"] == {STATEMENT_ID_1: True, STATEMENT_ID_2: False}


def test_has_data_statements_matches_requested_version(api_client, readwrite_key):
    # 先写入 statement_version=0。
    api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "statements",
            _statement_list_response([STATEMENT_ID_1]),
            endpoint="/api/v1/pay/statement/list/detail",
        ),
    )

    # 同一个 statement_id 的新版本不能被旧版本误报为已覆盖。
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "statements",
            "ids": [STATEMENT_ID_1],
            "versions": {STATEMENT_ID_1: 1},
        },
    )
    assert r.status_code == 200
    assert r.json()["data"]["covered"] == {STATEMENT_ID_1: False}

    # 未携带版本号的旧客户端仍保留按 statement_id 的兼容语义。
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "statements",
            "ids": [STATEMENT_ID_1],
        },
    )
    assert r.json()["data"]["covered"] == {STATEMENT_ID_1: True}

    # 同一 statement 的多个版本必须全部存在才算 covered。
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "statements",
            "ids": [STATEMENT_ID_1],
            "versions": {STATEMENT_ID_1: [0, 1]},
        },
    )
    assert r.status_code == 200
    assert r.json()["data"]["covered"] == {STATEMENT_ID_1: False}


# ─── has-data: 400 invalid domain ──────────────────────────────────


def test_has_data_400_on_invalid_domain(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/has-data",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domain": "invalid",
            "ids": ["x"],
        },
    )
    assert r.status_code == 400
    assert r.json()["code"] == "SCHEMA_INVALID"
