"""订单同步契约测试的共享常量、清理 fixture 与响应构造 helper（由 test_order_sync_contract.py 无损拆分）。"""


from __future__ import annotations


import uuid

import pytest
from sqlalchemy import text



pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


SHOP_ID = "TEST_shop-001"


ORDER_ID_1 = "TEST_order-001"


ORDER_ID_2 = "TEST_order-002"


LOGISTICS_ORDER_ID = "TEST_logistics-order-001"


STATEMENT_ID_1 = "TEST_stmt-001"


STATEMENT_ID_2 = "TEST_stmt-002"


# FK 删除顺序：child → parent
_CLEANUP_SQLS = [
    "DELETE FROM plugin.tracking_events WHERE shop_id = :s",
    "DELETE FROM plugin.order_lines WHERE shop_id = :s",
    "DELETE FROM plugin.settlement_details WHERE shop_id = :s",
    "DELETE FROM plugin.settlements WHERE shop_id = :s",
    "DELETE FROM plugin.shipments WHERE shop_id = :s",
    "DELETE FROM plugin.orders WHERE shop_id = :s",
]


@pytest.fixture(autouse=True)
def _cleanup_plugin_order_rows(db_engine):
    """Setup + teardown 都清一遍。"""
    params = {"s": SHOP_ID}
    with db_engine.begin() as conn:  # noqa: python-sql-injection — 字面量 SQL
        for stmt in _CLEANUP_SQLS:
            conn.execute(text(stmt), params)
    yield
    with db_engine.begin() as conn:  # noqa: python-sql-injection — 字面量 SQL
        for stmt in _CLEANUP_SQLS:
            # pi-lens-ignore: python-sql-injection
            conn.execute(text(stmt), params)


# ─── Helpers ────────────────────────────────────────────────────────


def _dump_payload(
    domain: str,
    response_body: dict | None,
    *,
    main_order_id: str | None = None,
    endpoint: str = "/api/test",
    method: str = "GET",
) -> dict:
    """构建标准 dump 请求体。"""
    return {
        "protocolVersion": 1,
        "requestId": str(uuid.uuid4()),
        "scope": {"sellerId": SHOP_ID, "shopId": SHOP_ID},
        "dump": {
            "domain": domain,
            "endpoint": endpoint,
            "method": method,
            **({"mainOrderId": main_order_id} if main_order_id else {}),
            "request": {"params": {}, "body": None},
            "response": {"status": 200, "body": response_body},
            "createdAt": "2026-09-08T10:00:00.000Z",
        },
    }


def _order_response(order_ids: list[str], sku_count: int = 1) -> dict:
    """构造 order/list 响应体。"""
    orders = []
    for oid in order_ids:
        skus = [
            {
                "sku_id": f"{oid}_sku_{i}",
                "product_id": f"{oid}_prod_{i}",
                "product_name": f"Product {i}",
                "sku_name": f"Variant {i}",
                "quantity": 2,
                "sale_price": {"amount": "100000", "currency": "VND"},
                "sku_order_status": "DELIVERED",
            }
            for i in range(sku_count)
        ]
        orders.append(
            {
                "main_order_id": oid,
                "order_status_module": {"order_status": "DELIVERED"},
                "price_module": {
                    "payment": {"amount": "200000", "currency": "VND"},
                    "total_amount": {"amount": "200000", "currency": "VND"},
                },
                "sku_module": skus,
            }
        )
    return {"code": 0, "message": "success", "data": {"main_orders": orders}}


def _order_response_with_main_status(order_id: str, status: int) -> dict:
    response = _order_response([order_id])
    response["data"]["main_orders"][0]["order_status_module"] = [
        {"main_order_status": status, "sku_display_status": 140}
    ]
    return response


def _logistics_response(order_id: str, package_count: int = 1) -> dict:
    """构造 logistic_detail/list 响应体。"""
    packages = []
    for i in range(package_count):
        packages.append(
            {
                "main_order_id": order_id,
                "package_id": f"{order_id}_pkg_{i}",
                "tracking_no": f"TRACK_{order_id}_{i}",
                "logistic_supplier": "VNPost",
                "logistic_detail": {
                    "track_list": [
                        {"time": "2026-09-01T10:00:00Z", "track_status": "Picked up"},
                        {"time": "2026-09-02T15:00:00Z", "track_status": "Delivered"},
                    ]
                },
            }
        )
    return {"code": 0, "message": "success", "data": {"package_list": packages}}


def _statement_list_response(statement_ids: list[str]) -> dict:
    """构造 statement/list/detail 响应体。"""
    records = []
    for sid in statement_ids:
        records.append(
            {
                "statement_id": sid,
                "statement_version": 0,
                "bill_period": "2026-09-01~2026-09-07",
                "settlement_time": "2026-09-08T00:00:00Z",
                "settlement_id": f"settle_{sid}",
                "payment_id": f"pay_{sid}",
                "payment_status": 2,
                "statement_type": 1,
                "settle_amount": {"amount": "1000000", "currency": "VND"},
                "earning_amount": {"amount": "900000", "currency": "VND"},
                "fee_amount": {"amount": "100000", "currency": "VND"},
                "adjust_amount": {"amount": "0", "currency": "VND"},
                "payable_amount": {"amount": "900000", "currency": "VND"},
                "shipping_amount": {"amount": "50000", "currency": "VND"},
                "total_reserve_amount": {"amount": "0", "currency": "VND"},
            }
        )
    return {
        "code": 0,
        "message": "success",
        "data": {"statement_records": records},
    }


def _statement_transaction_response(sku_detail_id: str) -> dict:
    """构造 statement/transaction/detail 响应体。"""
    return {
        "code": 0,
        "message": "success",
        "data": {
            "sku_record": {
                "statement_sku_detail_id": sku_detail_id,
                "statement_id": STATEMENT_ID_1,
                "statement_version": 0,
                "trade_order_id": "TO-001",
                "sku_id": "SKU-001",
                "product_name": "Widget",
                "sku_name": "Blue",
                "quantity": 2,
                "settlement_status": 1,
                "placed_time": "2026-09-01T08:00:00Z",
                "settlement_amount": {"amount": "100000", "currency": "VND"},
                "earning_amount": {"amount": "90000", "currency": "VND"},
                "fees": {"amount": "10000", "currency": "VND"},
                "in_come": {
                    "amount": {"amount": "100000", "currency": "VND"},
                    "fee_list": [
                        {"type": "GROSS_SALES", "amount": {"amount": "100000", "currency": "VND"}},
                    ],
                },
                "out_come": {
                    "amount": {"amount": "10000", "currency": "VND"},
                    "fee_list": [
                        {
                            "type": "PLATFORM_COMMISSION",
                            "amount": {"amount": "8000", "currency": "VND"},
                            "sub_fees": [
                                {"type": "COMMISSION_TAX", "amount": {"amount": "2000", "currency": "VND"}},
                            ],
                        },
                    ],
                },
            }
        },
        "seller_web_cut_flow": True,
        "seller_app_cut_flow": False,
    }


def _after_sales_response(cancel_id: str = "TEST_cancel-001") -> dict:
    """构造 /return_refund/202309/cancellations/search 响应体。"""
    return {
        "code": 0,
        "message": "success",
        "data": {
            "cancellations": [
                {
                    "cancel_id": cancel_id,
                    "cancel_type": "BUYER_CANCEL",
                    "cancel_status": "CANCELLATION_REQUEST_COMPLETE",
                    "order_id": "TEST_order-001",
                    "reason": "Changed mind",
                    "request_time": "2026-09-15T10:00:00Z",
                    "complete_time": "2026-09-15T12:00:00Z",
                    "cancel_line_items": [
                        {
                            "id": "line_item_1",
                            "order_line_item_id": "SKU-001",
                            "sku_id": "SKU-001",
                            "product_id": "PROD-001",
                            "quantity": 1,
                            "refund_amount": {"amount": "100000", "currency": "VND"},
                        }
                    ],
                }
            ]
        },
    }
