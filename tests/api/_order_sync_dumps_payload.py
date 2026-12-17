"""/v2/order-sync/dumps 各域（order / logistics / statements / after_sales）落库与响应结构缺失 422 契约。"""


from __future__ import annotations






from tests.api._order_sync_support import (
    LOGISTICS_ORDER_ID,
    ORDER_ID_1,
    STATEMENT_ID_1,
    STATEMENT_ID_2,
    _after_sales_response,
    _dump_payload,
    _logistics_response,
    _order_response,
    _statement_list_response,
    _statement_transaction_response,
)


# ─── dumps: order inserted ─────────────────────────────────────────


def test_dumps_order_inserted(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "orders",
            _order_response([ORDER_ID_1], sku_count=2),
            endpoint="/api/fulfillment/order/list",
            method="POST",
        ),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["message"] == "success"
    # AGENTS.md §4 (HTTP success semantics): 4 字段 envelope（data 可为空 dict）
    assert body["data"] == {}


def test_dumps_order_with_no_parsed_rows_is_not_reported_as_inserted(
    api_client, readwrite_key
):
    # AGENTS.md §4 (HTTP success semantics): 解析成功但 0 行 → 200 + empty data
    # （原 rowsWritten=0 hack 删除，HTTP code 不再作为 parse-error 信号）
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "orders",
            {"code": 0, "data": {"main_orders": []}},
            endpoint="/api/fulfillment/order/list",
            method="POST",
        ),
    )
    assert r.status_code == 200
    assert r.json()["code"] == 0
    assert r.json()["data"] == {}


def test_dumps_empty_response_returns_422(api_client, readwrite_key):
    """AGENTS.md §4 (HTTP success semantics): response.body=null → 422 EMPTY_RESPONSE_BODY（PERMANENT）。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "orders",
            None,
            endpoint="/api/fulfillment/order/list",
            method="POST",
        ),
    )
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "EMPTY_RESPONSE_BODY"
    assert "plugin must not advance progress" in body["message"]


def test_dumps_order_missing_main_orders_returns_422(api_client, readwrite_key):
    """code=0 但缺少结构字段不能被当成成功空页。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "orders",
            {"code": 0, "data": {}},
            endpoint="/api/fulfillment/order/list",
            method="POST",
        ),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"


def test_dumps_order_with_malformed_main_order_returns_422(api_client, readwrite_key):
    """非空订单数组含缺少主键的记录时，不能静默跳过并推进游标。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "orders",
            {"code": 0, "data": {"main_orders": [{}]}},
            endpoint="/api/fulfillment/order/list",
            method="POST",
        ),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"


# ─── dumps: logistics inserted ─────────────────────────────────────


def test_dumps_logistics_inserted(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "logistics",
            _logistics_response(LOGISTICS_ORDER_ID, package_count=1),
            main_order_id=LOGISTICS_ORDER_ID,
            endpoint="/api/v1/fulfillment/logistic_detail/list",
        ),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["message"] == "success"


def test_dumps_logistics_missing_package_list_returns_422(api_client, readwrite_key):
    """code=0 但缺少 package_list 不能推进物流游标。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "logistics",
            {"code": 0, "data": {}},
            main_order_id=LOGISTICS_ORDER_ID,
            endpoint="/api/v1/fulfillment/logistic_detail/list",
        ),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"


def test_dumps_logistics_with_malformed_package_returns_422(api_client, readwrite_key):
    """非空物流包裹数组含缺少 package_id 的记录时必须报解析错误。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "logistics",
            {"code": 0, "data": {"package_list": [{}]}},
            main_order_id=LOGISTICS_ORDER_ID,
            endpoint="/api/v1/fulfillment/logistic_detail/list",
        ),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"


# ─── dumps: statement list inserted ─────────────────────────────────


def test_dumps_statement_list_inserted(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "statements",
            _statement_list_response([STATEMENT_ID_1, STATEMENT_ID_2]),
            endpoint="/api/v1/pay/statement/list/detail",
        ),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["message"] == "success"


def test_dumps_single_statement_object_inserted(api_client, readwrite_key):
    """插件逐 statement 上传的单对象 response.body 也必须写入结算表。"""
    record = _statement_list_response([STATEMENT_ID_1])["data"]["statement_records"][0]
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "statements",
            record,
            endpoint="/api/v1/pay/statement/list/detail",
        ),
    )
    assert r.status_code == 200
    assert r.json()["code"] == 0
    assert r.json()["message"] == "success"


def test_dumps_statement_missing_records_returns_422(api_client, readwrite_key):
    """code=0 但缺少 statement_records 不能被当成成功空页。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "statements",
            {"code": 0, "data": {}},
            endpoint="/api/v1/pay/statement/list/detail",
        ),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"


def test_dumps_statement_with_malformed_record_returns_422(api_client, readwrite_key):
    """非空结算数组含缺少 statement_id 的记录时必须报解析错误。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "statements",
            {"code": 0, "data": {"statement_records": [{}]}},
            endpoint="/api/v1/pay/statement/list/detail",
        ),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"


# ─── dumps: statement transaction detail inserted ───────────────────


def test_dumps_statement_transaction_inserted(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "statements",
            _statement_transaction_response("TEST_ssd-001"),
            endpoint="/api/v1/pay/statement/transaction/detail",
        ),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["message"] == "success"


# ─── dumps: after_sales inserted ────────────────────────────────────


def test_dumps_after_sales_inserted(api_client, readwrite_key):
    """after_sales 域接入：VALID_DOMAINS + 路由分支。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "after_sales",
            _after_sales_response(),
            endpoint="/return_refund/202309/cancellations/search",
            method="POST",
        ),
    )
    assert r.status_code == 200


def test_dumps_after_sales_missing_cancellations_returns_422(api_client, readwrite_key):
    """code=0 但缺少 cancellations 不能被当成成功空页。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "after_sales",
            {"code": 0, "data": {}},
            endpoint="/return_refund/202309/cancellations/search",
            method="POST",
        ),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"


def test_dumps_after_sales_with_malformed_cancellation_returns_422(api_client, readwrite_key):
    """非空售后数组含缺少 cancel_id 的记录时必须报解析错误。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "after_sales",
            {"code": 0, "data": {"cancellations": [{}]}},
            endpoint="/return_refund/202309/cancellations/search",
            method="POST",
        ),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"
