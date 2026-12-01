"""alibaba parser 单元测试：三种 mtop 响应形态的解析。

样本结构来自真实抓包（docs/1688-order-api.md），数据已脱敏（TEST_ 前缀）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from tts_erp_v2.plugin.alibaba.parser import (
    parse_order_detail_payload,
    parse_order_list_payload,
    parse_refund_list_payload,
)

pytestmark = [pytest.mark.domain_plugin, pytest.mark.layer_unit]


def _order_list_body(orders: list[dict]) -> dict:
    inner = {"data": {"data": orders, "total": len(orders), "pages": 1, "pageSize": 20}, "success": True}
    return {"data": {"data": {"result": json.dumps(inner, ensure_ascii=False)}}}


TEST_ORDER = {
    "idStr": "TEST_ORDER_001",
    "status": "waitbuyerreceive",
    "statusLabel": "待收货",
    "gmtCreate": "2026-11-30 13:37:06",
    "gmtPayment": 1796017117000,
    "sumPayment": "12345",
    "sumProductPayment": "11845",
    "carriage": "500",
    "sellerInfo": {"companyName": "TEST_SELLER", "loginId": "test_seller"},
    "buyerInfo": {"companyName": "TEST_BUYER", "loginId": "test_buyer"},
    "orderEntries": [{"productName": "TEST_SKU", "quantity": 2, "price": "5922"}],
}


def test_parse_order_list_happy() -> None:
    parsed = parse_order_list_payload(_order_list_body([TEST_ORDER]))
    assert len(parsed) == 1
    order = parsed[0]
    assert order.order_id == "TEST_ORDER_001"
    assert order.status == "waitbuyerreceive"
    assert order.status_label == "待收货"
    assert order.sum_payment_cents == 12345
    assert order.sum_product_payment_cents == 11845
    assert order.carriage_cents == 500
    assert order.seller_info == {"companyName": "TEST_SELLER", "loginId": "test_seller"}
    assert order.order_entries == [{"productName": "TEST_SKU", "quantity": 2, "price": "5922"}]
    # gmtCreate 北京时间 → UTC
    assert order.gmt_create == datetime(2026, 11, 30, 5, 37, 6, tzinfo=UTC)
    # gmtPayment 毫秒 epoch → UTC
    assert order.gmt_payment == datetime.fromtimestamp(1796017117000 / 1000, tz=UTC)


def test_parse_order_list_missing_result_raises() -> None:
    with pytest.raises(ValueError, match="result"):
        parse_order_list_payload({"data": {"data": {}}})


def test_parse_order_list_skips_orders_without_id() -> None:
    body = _order_list_body([{"status": "cancel"}, TEST_ORDER])
    parsed = parse_order_list_payload(body)
    assert [o.order_id for o in parsed] == ["TEST_ORDER_001"]


def test_parse_order_detail_happy() -> None:
    body = {
        "data": {
            "model": {
                "id": "TEST_ORDER_001",
                "gmtCreate": "2026-11-30 13:37:06",
                "gmtPayment": "2026-11-30 13:37:16",
                "gmtGoodsSend": "2026-12-01 10:00:00",
                "carriage": "500",
                "toArea": "广东省广州市天河区 TEST 路 1 号",
                "logistics": {"billNo": "TEST_TRACK_01", "logisticsCompanyName": "顺丰速运"},
                "extensionInfo": {"outTradeValue": "TEST_ALIPAY_001"},
                "buyerLoginId": "test_buyer",
                "sellerInfo": {"companyName": "TEST_SELLER"},
            }
        }
    }
    detail = parse_order_detail_payload(body)
    assert detail.order_id == "TEST_ORDER_001"
    assert detail.carriage_cents == 500
    assert detail.to_area == "广东省广州市天河区 TEST 路 1 号"
    assert detail.logistics_bill_no == "TEST_TRACK_01"
    assert detail.logistics_company == "顺丰速运"
    assert detail.out_trade_value == "TEST_ALIPAY_001"
    assert detail.buyer_login_id == "test_buyer"
    assert detail.gmt_create == datetime(2026, 11, 30, 5, 37, 6, tzinfo=UTC)
    assert detail.gmt_payment == datetime(2026, 11, 30, 5, 37, 16, tzinfo=UTC)
    assert detail.gmt_goods_send == datetime(2026, 12, 1, 2, 0, 0, tzinfo=UTC)


def test_parse_order_detail_missing_model_raises() -> None:
    with pytest.raises(ValueError, match="data.model"):
        parse_order_detail_payload({"data": {}})


def test_parse_refund_list_cardblocks() -> None:
    body = {
        "data": {
            "data": {
                "cardBlocks": [
                    {
                        "refundId": "TEST_REFUND_001",
                        "orderId": "TEST_ORDER_001",
                        "disputeType": "refund",
                        "titleType": "待买家退货",
                        "detailUrl": "https://air.1688.com/TEST",
                    }
                ]
            }
        }
    }
    refunds = parse_refund_list_payload(body)
    assert len(refunds) == 1
    refund = refunds[0]
    assert refund.refund_id == "TEST_REFUND_001"
    assert refund.order_id == "TEST_ORDER_001"
    assert refund.dispute_type == "refund"
    assert refund.title_type == "待买家退货"


def test_parse_refund_list_empty_cardblocks() -> None:
    refunds = parse_refund_list_payload({"data": {"data": {"cardBlocks": []}}})
    assert refunds == []
