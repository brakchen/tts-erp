"""/v2/order-sync/reconcile 订单锚点、物流终态与取消状态排除契约。"""


from __future__ import annotations




from tts_erp_v2.plugin.orders.repository import _terminal_reason


from tests.api._order_sync_support import (
    LOGISTICS_ORDER_ID,
    ORDER_ID_1,
    ORDER_ID_2,
    SHOP_ID,
    _dump_payload,
    _logistics_response,
    _order_response,
    _order_response_with_main_status,
)


def test_logistics_terminal_rule_requires_code_or_exact_status():
    assert _terminal_reason(description="Received at sorting center") is None
    assert _terminal_reason(description="Not delivered") is None
    assert _terminal_reason(description="未签收") is None
    assert _terminal_reason(action_code=50101, description="In transit") == "action_code:50101"
    assert _terminal_reason(description="Delivered") == "Delivered"


# ─── reconcile: 空库返回空状态 ─────────────────────────────────────


def test_reconcile_empty_db_returns_empty_orders_and_logistics(
    api_client, readwrite_key
):
    r = api_client.post(
        "/v2/order-sync/reconcile",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "protocolVersion": 1,
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domains": ["orders", "logistics"],
            "orders": {"anchorPositions": [0]},
            "logistics": {"limit": 10},
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["data"]["orders"]["serverTotal"] == 0
    assert body["data"]["orders"]["anchors"] == []
    assert body["data"]["logistics"]["complete"] is True
    assert body["data"]["logistics"]["items"] == []
    assert body["data"]["logistics"]["nextCursor"] is None


# ─── reconcile: 订单锚点与物流终态 ─────────────────────────────────


def test_reconcile_returns_order_anchors_and_terminal_logistics(
    api_client, readwrite_key
):
    api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "orders",
            _order_response([ORDER_ID_1, ORDER_ID_2]),
            endpoint="/api/fulfillment/order/list",
            method="POST",
        ),
    )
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

    r = api_client.post(
        "/v2/order-sync/reconcile",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "protocolVersion": 1,
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domains": ["orders", "logistics"],
            "orders": {
                "sortInfo": "6",
                "anchorPositions": [0, 1, 99],
                "hotWindowSize": 40,
            },
            "logistics": {"limit": 10},
        },
    )
    assert r.status_code == 200
    body = r.json()
    orders = body["data"]["orders"]
    assert orders["serverTotal"] == 2
    assert [anchor["position"] for anchor in orders["anchors"]] == [0, 1]
    assert {anchor["orderId"] for anchor in orders["anchors"]} == {
        ORDER_ID_1,
        ORDER_ID_2,
    }
    assert orders["offsetSafe"] is False  # fixture deliberately has no order_time

    logistics = body["data"]["logistics"]
    terminal_item = next(
        item for item in logistics["items"] if item["orderId"] == LOGISTICS_ORDER_ID
    )
    assert terminal_item["isTerminal"] is True
    assert terminal_item["packageIds"] == [f"{LOGISTICS_ORDER_ID}_pkg_0"]
    assert terminal_item["terminalReason"] == "Delivered"


def test_reconcile_excludes_cancelled_main_order_status_from_logistics(
    api_client, readwrite_key
):
    cancelled_order_id = "TEST_cancelled-order-104"
    active_order_id = "TEST_active-order-101"
    for order_id, status in ((cancelled_order_id, 104), (active_order_id, 101)):
        response = api_client.post(
            "/v2/order-sync/dumps",
            headers={"Authorization": f"Bearer {readwrite_key}"},
            json=_dump_payload(
                "orders",
                _order_response_with_main_status(order_id, status),
                endpoint="/api/fulfillment/order/list",
                method="POST",
            ),
        )
        assert response.status_code == 200

    r = api_client.post(
        "/v2/order-sync/reconcile",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "protocolVersion": 1,
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domains": ["logistics"],
            "logistics": {"limit": 10},
        },
    )
    assert r.status_code == 200
    items = r.json()["data"]["logistics"]["items"]
    item_ids = {item["orderId"] for item in items}
    assert cancelled_order_id not in item_ids
    assert active_order_id in item_ids


def test_reconcile_rejects_unknown_domain(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/reconcile",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json={
            "protocolVersion": 1,
            "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
            "domains": ["statements"],
        },
    )
    assert r.status_code == 400
    assert r.json()["code"] == "SCHEMA_INVALID"
