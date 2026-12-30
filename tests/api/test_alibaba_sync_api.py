"""/v2/alibaba-sync/* 端点契约测试 — alibaba-collector 插件（1688 买家订单采集）。

端点契约：
1. POST /v2/alibaba-sync/has-data — 批量查业务表存在性（orders/order_details/refunds）
2. POST /v2/alibaba-sync/dumps — 接收 dump → 解析 → 幂等 upsert + plugin_logs 健康记录

auth 分类 = readwrite：匿名 401、readonly 403、readwrite 通过。
数据隔离：TEST_ 哨兵 accountId，autouse fixture 经 db_engine 直连清理。
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

BASE = "/v2/alibaba-sync"
ACCOUNT_ID = "TEST_alibaba-account-001"
ORDER_ID_1 = "TEST_1688-order-001"
ORDER_ID_2 = "TEST_1688-order-002"
REFUND_ID_1 = "TEST_1688-refund-001"
REFUND_ID_2 = "TEST_1688-refund-002"

_CLEANUP_SQLS = [
    "DELETE FROM plugin.alibaba_order_details WHERE account_id = :s",
    "DELETE FROM plugin.alibaba_refunds WHERE account_id = :s",
    "DELETE FROM plugin.alibaba_orders WHERE account_id = :s",
    "DELETE FROM plugin.plugin_logs WHERE seller_id = :s AND plugin_name = 'alibaba-sync'",
]


@pytest.fixture(autouse=True)
def _cleanup_alibaba_rows(db_engine):
    params = {"s": ACCOUNT_ID}
    with db_engine.begin() as conn:  # 只执行上面固定的 SQL
        for stmt in _CLEANUP_SQLS:
            conn.execute(text(stmt), params)
    yield
    with db_engine.begin() as conn:  # 只执行上面固定的 SQL
        for stmt in _CLEANUP_SQLS:
            # pi-lens-ignore: python-sql-injection
            conn.execute(text(stmt), params)


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


# ─── Payload builders ────────────────────────────────────────────────


def _dump_payload(
    domain: str,
    response_body: dict | None,
    *,
    main_order_id: str | None = None,
    trade_status: str | None = None,
    endpoint: str = "/h5/test/1.0/",
    method: str = "GET",
    created_at: str = "2026-11-30T10:00:00Z",
) -> dict:
    """构建标准 dump 请求体。"""
    return {
        "protocolVersion": 1,
        "requestId": str(uuid.uuid4()),
        "scope": {"accountId": ACCOUNT_ID},
        "dump": {
            "domain": domain,
            "endpoint": endpoint,
            "method": method,
            **({"mainOrderId": main_order_id} if main_order_id else {}),
            "request": {
                "params": ({"tradeStatus": trade_status} if trade_status else {}),
                "body": None,
            },
            "response": {"status": 200, "body": response_body},
            "createdAt": created_at,
        },
    }


def _order_list_response(order_ids: list[str]) -> dict:
    """构造 buyerOrderList 响应体：data.data.result 是二次序列化 JSON 字符串。"""
    orders = [
        {
            "idStr": oid,
            "status": "waitbuyerreceive",
            "statusLabel": "待收货",
            "gmtCreate": "2026-11-30 10:00:00",
            "gmtPayment": 1769000000000,
            "sumPayment": "12300",
            "sumProductPayment": "12000",
            "carriage": "300",
            "sellerInfo": {"companyName": "TEST_供应商"},
            "buyerInfo": {"loginId": "TEST_buyer"},
            "orderEntries": [{"title": "TEST_商品", "quantity": 1}],
        }
        for oid in order_ids
    ]
    inner = json.dumps({"data": {"data": orders}}, ensure_ascii=False)
    return {"ret": ["SUCCESS"], "data": {"data": {"result": inner}}}


def _order_detail_response(order_id: str) -> dict:
    """构造 queryorder 详情响应体：data.model 直接是订单对象。"""
    return {
        "ret": ["SUCCESS"],
        "data": {
            "model": {
                "id": order_id,
                "gmtCreate": "2026-11-30 10:00:00",
                "gmtPayment": 1769000000000,
                "gmtGoodsSend": "2026-12-01 09:00:00",
                "carriage": "300",
                "toArea": "广东省广州市",
                "logistics": {
                    "billNo": "TEST_SF123456",
                    "logisticsCompanyName": "顺丰速运",
                },
                "extensionInfo": {"outTradeValue": "TEST_out-001"},
                "buyerLoginId": "TEST_buyer",
                "sellerInfo": {"companyName": "TEST_供应商"},
            }
        },
    }


def _refund_list_response(refund_ids: list[str]) -> dict:
    """构造 refundList 响应体：data.data.cardBlocks 为退款卡片数组。"""
    blocks = [
        {
            "refundId": rid,
            "orderId": ORDER_ID_1,
            "disputeType": "refund",
            "titleType": "仅退款",
            "detailUrl": "https://test.example/refund/detail",
        }
        for rid in refund_ids
    ]
    return {"ret": ["SUCCESS"], "data": {"data": {"cardBlocks": blocks}}}


def _post_dumps(api_client, key: str, payload: dict):
    return api_client.post(f"{BASE}/dumps", headers=_headers(key), json=payload)


def _post_has_data(api_client, key: str, domain: str, ids: list[str]):
    return api_client.post(
        f"{BASE}/has-data",
        headers=_headers(key),
        json={"scope": {"accountId": ACCOUNT_ID}, "domain": domain, "ids": ids},
    )


# ─── Auth: 匿名 401 / readonly 403 ───────────────────────────────────


def test_has_data_anonymous_is_401(api_client):
    r = api_client.post(
        f"{BASE}/has-data",
        json={
            "scope": {"accountId": ACCOUNT_ID},
            "domain": "orders",
            "ids": [ORDER_ID_1],
        },
    )
    assert r.status_code == 401


def test_dumps_anonymous_is_401(api_client):
    r = api_client.post(
        f"{BASE}/dumps",
        json=_dump_payload("order_list", _order_list_response([ORDER_ID_1])),
    )
    assert r.status_code == 401


def test_has_data_readonly_is_403(api_client, readonly_key):
    r = _post_has_data(api_client, readonly_key, "orders", [ORDER_ID_1])
    assert r.status_code == 403


def test_dumps_readonly_is_403(api_client, readonly_key):
    r = _post_dumps(
        api_client,
        readonly_key,
        _dump_payload("order_list", _order_list_response([ORDER_ID_1])),
    )
    assert r.status_code == 403


# ─── has-data ────────────────────────────────────────────────────────


@pytest.mark.parametrize("domain", ["orders", "order_details", "refunds"])
def test_has_data_empty_db_returns_all_false(api_client, readwrite_key, domain):
    r = _post_has_data(api_client, readwrite_key, domain, ["TEST_x-1", "TEST_x-2"])
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["data"]["domain"] == domain
    assert body["data"]["covered"] == {"TEST_x-1": False, "TEST_x-2": False}


def test_has_data_orders_covered_after_order_list_dump(api_client, readwrite_key):
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload(
            "order_list",
            _order_list_response([ORDER_ID_1]),
            trade_status="waitbuyerreceive",
        ),
    )
    assert r.status_code == 200

    covered = _post_has_data(
        api_client, readwrite_key, "orders", [ORDER_ID_1, ORDER_ID_2]
    ).json()["data"]["covered"]
    assert covered == {ORDER_ID_1: True, ORDER_ID_2: False}


def test_has_data_order_details_covered_after_detail_dump(api_client, readwrite_key):
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload(
            "order_detail",
            _order_detail_response(ORDER_ID_1),
            main_order_id=ORDER_ID_1,
        ),
    )
    assert r.status_code == 200

    covered = _post_has_data(
        api_client, readwrite_key, "order_details", [ORDER_ID_1, ORDER_ID_2]
    ).json()["data"]["covered"]
    assert covered == {ORDER_ID_1: True, ORDER_ID_2: False}


def test_has_data_refunds_covered_after_refund_list_dump(api_client, readwrite_key):
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload("refund_list", _refund_list_response([REFUND_ID_1])),
    )
    assert r.status_code == 200

    covered = _post_has_data(
        api_client, readwrite_key, "refunds", [REFUND_ID_1, REFUND_ID_2]
    ).json()["data"]["covered"]
    assert covered == {REFUND_ID_1: True, REFUND_ID_2: False}


def test_has_data_400_on_invalid_domain(api_client, readwrite_key):
    r = _post_has_data(api_client, readwrite_key, "invalid", ["x"])
    assert r.status_code == 400
    assert r.json()["code"] == "SCHEMA_INVALID"


# ─── dumps: order_list ───────────────────────────────────────────────


def test_dumps_order_list_inserted(api_client, readwrite_key):
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload(
            "order_list",
            _order_list_response([ORDER_ID_1, ORDER_ID_2]),
            trade_status="waitbuyerreceive",
        ),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["message"] == "success"
    assert body["data"] == {}


def test_dumps_order_list_trade_status_persisted(api_client, readwrite_key, db_engine):
    """request.params.tradeStatus 必须透传到 alibaba_orders.trade_status。"""
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload(
            "order_list",
            _order_list_response([ORDER_ID_1]),
            trade_status="waitbuyerreceive",
        ),
    )
    assert r.status_code == 200
    with db_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT trade_status, status_label, sum_payment_cents"
                " FROM plugin.alibaba_orders"
                " WHERE account_id = :s AND order_id = :o"
            ),
            {"s": ACCOUNT_ID, "o": ORDER_ID_1},
        ).fetchone()
    assert row is not None
    assert row[0] == "waitbuyerreceive"
    assert row[1] == "待收货"
    assert row[2] == 12300


def test_dumps_order_list_idempotent_replay(api_client, readwrite_key, db_engine):
    payload = _dump_payload(
        "order_list",
        _order_list_response([ORDER_ID_1]),
        trade_status="waitbuyerreceive",
    )
    r1 = _post_dumps(api_client, readwrite_key, payload)
    r2 = _post_dumps(api_client, readwrite_key, payload)
    assert r1.status_code == 200
    assert r2.status_code == 200
    with db_engine.connect() as conn:
        count = conn.execute(
            text(
                "SELECT count(*) FROM plugin.alibaba_orders"
                " WHERE account_id = :s AND order_id = :o"
            ),
            {"s": ACCOUNT_ID, "o": ORDER_ID_1},
        ).scalar()
    assert count == 1


def test_dumps_order_list_missing_result_returns_422(api_client, readwrite_key):
    """data.data.result 缺失不能当成成功空页。"""
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload("order_list", {"ret": ["SUCCESS"], "data": {"data": {}}}),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"


def test_dumps_order_list_empty_page_is_accepted(api_client, readwrite_key):
    """解析成功但 0 行（空页）→ 200，不视为解析失败。"""
    empty = json.dumps({"data": {"data": []}}, ensure_ascii=False)
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload(
            "order_list", {"ret": ["SUCCESS"], "data": {"data": {"result": empty}}}
        ),
    )
    assert r.status_code == 200
    assert r.json()["code"] == 0


# ─── dumps: order_detail ─────────────────────────────────────────────


def test_dumps_order_detail_inserted(api_client, readwrite_key, db_engine):
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload(
            "order_detail",
            _order_detail_response(ORDER_ID_1),
            main_order_id=ORDER_ID_1,
        ),
    )
    assert r.status_code == 200
    assert r.json()["code"] == 0
    with db_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT logistics_bill_no, logistics_company, to_area"
                " FROM plugin.alibaba_order_details"
                " WHERE account_id = :s AND order_id = :o"
            ),
            {"s": ACCOUNT_ID, "o": ORDER_ID_1},
        ).fetchone()
    assert row == ("TEST_SF123456", "顺丰速运", "广东省广州市")


def test_detail_not_written_is_reported_to_the_collector(api_client, readwrite_key):
    def send(at, entries):
        body = _order_detail_response(ORDER_ID_1)
        body["data"]["model"]["orderEntries"] = entries
        payload = _dump_payload(
            "order_detail", body, main_order_id=ORDER_ID_1, created_at=at
        )
        payload["includeWriteResult"] = True
        r = _post_dumps(api_client, readwrite_key, payload)
        assert r.status_code == 200
        return r.json()["data"]

    valid = [{"id": "L", "refundCount": "1", "quantity": 1}]
    assert send("2026-12-02T10:00:00Z", valid) == {"detailWritten": True}
    assert send("2026-12-01T10:00:00Z", valid) == {"detailWritten": False}
    assert send("2026-12-03T10:00:00Z", []) == {"detailWritten": False}
    assert send("2026-12-03T11:00:00Z", valid) == {"detailWritten": True}


def test_dumps_order_detail_main_order_id_mismatch_returns_422(
    api_client, readwrite_key
):
    """详情 model.id 与 mainOrderId 不一致必须拒绝，防止错挂订单。"""
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload(
            "order_detail",
            _order_detail_response(ORDER_ID_2),
            main_order_id=ORDER_ID_1,
        ),
    )
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "PARSE_ERROR"
    assert "mainOrderId" in body["message"]


def test_dumps_order_detail_missing_model_returns_422(api_client, readwrite_key):
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload(
            "order_detail",
            {"ret": ["SUCCESS"], "data": {}},
            main_order_id=ORDER_ID_1,
        ),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"


# ─── dumps: refund_list ──────────────────────────────────────────────


def test_dumps_refund_list_inserted(api_client, readwrite_key, db_engine):
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload("refund_list", _refund_list_response([REFUND_ID_1])),
    )
    assert r.status_code == 200
    assert r.json()["code"] == 0
    with db_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT order_id, dispute_type, title_type"
                " FROM plugin.alibaba_refunds"
                " WHERE account_id = :s AND refund_id = :r"
            ),
            {"s": ACCOUNT_ID, "r": REFUND_ID_1},
        ).fetchone()
    assert row == (ORDER_ID_1, "refund", "仅退款")


def test_dumps_refund_list_missing_records_returns_422(api_client, readwrite_key):
    """data.data 下没有任何记录列表不能当成成功空页。"""
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload("refund_list", {"ret": ["SUCCESS"], "data": {"data": {}}}),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"


# ─── dumps: envelope / schema 校验 ───────────────────────────────────


def test_dumps_empty_response_body_returns_422(api_client, readwrite_key):
    """response.body=null → 422 EMPTY_RESPONSE_BODY（PERMANENT）。"""
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload("order_list", None),
    )
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "EMPTY_RESPONSE_BODY"
    assert "plugin must not advance progress" in body["message"]


def test_dumps_400_on_invalid_domain(api_client, readwrite_key):
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload("invalid_domain", {}),
    )
    assert r.status_code == 400
    assert r.json()["code"] == "SCHEMA_INVALID"


def test_dumps_400_on_naive_created_at(api_client, readwrite_key):
    """createdAt 必须带时区，naive 时间戳拒绝。"""
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload(
            "order_list",
            _order_list_response([ORDER_ID_1]),
            created_at="2026-11-30 10:00:00",
        ),
    )
    assert r.status_code == 400
    assert r.json()["code"] == "SCHEMA_INVALID"


def test_dumps_400_on_malformed_json(api_client, readwrite_key):
    r = api_client.post(
        f"{BASE}/dumps",
        headers={
            "Authorization": f"Bearer {readwrite_key}",
            "content-type": "application/json",
        },
        content=b"not-json",
    )
    assert r.status_code == 400
    assert r.json()["code"] == "MALFORMED_JSON"


def test_dumps_protocol_version_required(api_client, readwrite_key):
    payload = _dump_payload("order_list", _order_list_response([ORDER_ID_1]))
    del payload["protocolVersion"]
    r = _post_dumps(api_client, readwrite_key, payload)
    assert r.status_code == 400
    assert r.json()["code"] == "SCHEMA_INVALID"


def test_dumps_database_failure_returns_retryable_500(
    api_client, readwrite_key, monkeypatch
):
    from sqlalchemy.exc import SQLAlchemyError

    from tts_erp_v2.api.v2 import alibaba_sync as alibaba_sync_api

    def _database_failure(*_args, **_kwargs):
        raise SQLAlchemyError("synthetic database failure")

    monkeypatch.setattr(alibaba_sync_api, "intake_dump", _database_failure)
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload("order_list", _order_list_response([ORDER_ID_1])),
    )
    assert r.status_code == 500
    body = r.json()
    assert body["code"] == "INTERNAL_ERROR"
    assert body["requestId"]
    assert "data" not in body


# ─── dumps: 健康日志归因 alibaba-sync ────────────────────────────────


def test_dumps_health_log_attributed_to_alibaba_sync(
    api_client, readwrite_key, db_engine
):
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload(
            "order_list",
            _order_list_response([ORDER_ID_1]),
            trade_status="waitbuyerreceive",
        ),
    )
    assert r.status_code == 200
    with db_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT level, message, context FROM plugin.plugin_logs"
                " WHERE seller_id = :s AND plugin_name = 'alibaba-sync'"
                " ORDER BY occurred_at DESC LIMIT 1"
            ),
            {"s": ACCOUNT_ID},
        ).fetchone()
    assert row is not None, "plugin_logs 应有 alibaba-sync 健康记录"
    assert row[0] == "info"
    assert "domain=order_list" in row[1]
    context = row[2] if isinstance(row[2], dict) else json.loads(row[2])
    assert context["rows_written"] == 1
    assert "captured_at" in context


def test_dumps_health_log_warn_on_parse_error(api_client, readwrite_key, db_engine):
    r = _post_dumps(
        api_client,
        readwrite_key,
        _dump_payload("order_list", {"ret": ["SUCCESS"], "data": {"data": {}}}),
    )
    assert r.status_code == 422
    with db_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT level, message FROM plugin.plugin_logs"
                " WHERE seller_id = :s AND plugin_name = 'alibaba-sync'"
                " ORDER BY occurred_at DESC LIMIT 1"
            ),
            {"s": ACCOUNT_ID},
        ).fetchone()
    assert row is not None
    assert row[0] == "warn"
    assert "parse_error=" in row[1]


def test_order_list_rechecks_only_submitted_incomplete_orders(
    api_client, readwrite_key, db_engine
):
    def send(rows, at):
        result = json.dumps({"data": {"data": rows}})
        body = {"data": {"data": {"result": result}}}
        response = _post_dumps(
            api_client, readwrite_key, _dump_payload("order_list", body, created_at=at)
        )
        assert response.status_code == 200
        return response.json()["data"]

    line = {"entryId": "TEST_line", "quantity": 1}
    pending = {
        **line,
        "entryExtension": {"refundId": REFUND_ID_1, "refundStatus": "waitselleragree"},
    }
    order = {
        "idStr": ORDER_ID_1,
        "status": "waitbuyerreceive",
        "orderEntries": [pending],
    }
    other = {**order, "idStr": ORDER_ID_2}
    assert (
        send(
            [order, other, {**order, "idStr": "TEST_unrelated"}], "2026-12-01T10:00:00Z"
        )
        == {}
    )
    fresh = {**order, "status": "success", "orderEntries": [line]}
    incomplete = {**other, "orderEntries": []}
    new_order = {**order, "idStr": "TEST_new"}
    data = send([fresh, incomplete, new_order, new_order, {}], "2026-12-02T10:00:00Z")
    assert data == {"recheckOrderIds": [ORDER_ID_1, ORDER_ID_2]}
    with db_engine.connect() as conn:
        ctx = conn.execute(
            text(
                "SELECT context FROM plugin.plugin_logs WHERE seller_id=:s "
                "AND plugin_name='alibaba-sync' AND occurred_at='2026-12-02T10:00:00Z'"
            ),
            {"s": ACCOUNT_ID},
        ).scalar_one()
    assert ctx["orders_received"] == 5
    assert ctx["orders_parsed"] == 4
    assert (
        ctx["orders_duplicate"]
        == ctx["orders_incomplete"]
        == ctx["orders_carried"]
        == 1
    )
    assert ctx["rows_written"] == ctx["orders_recheck"] == 2
    assert ORDER_ID_1 not in json.dumps(ctx)
    assert send([order], "2026-12-01T10:00:00Z") == {}
    assert send([incomplete, other], "2026-12-03T10:00:00Z") == {}


def test_dumps_records_collector_identity(api_client, readwrite_key, db_engine):
    device_id = str(uuid.uuid4())
    instance_id = str(uuid.uuid4())
    payload = _dump_payload("order_list", _order_list_response([ORDER_ID_1]))
    response = api_client.post(
        f"{BASE}/dumps",
        headers={
            **_headers(readwrite_key),
            "X-Device-Id": device_id,
            "X-Plugin-Instance-Id": instance_id,
            "X-Plugin-Version": "0.7.7",
        },
        json=payload,
    )
    assert response.status_code == 200
    with db_engine.connect() as conn:
        context = conn.execute(
            text(
                "SELECT context FROM plugin.plugin_logs WHERE seller_id=:s "
                "AND plugin_name='alibaba-sync' ORDER BY occurred_at DESC LIMIT 1"
            ),
            {"s": ACCOUNT_ID},
        ).scalar_one()
    collector = context["collector"]
    assert collector == {
        "deviceId": device_id,
        "instanceId": instance_id,
        "pluginVersion": "0.7.7",
    }
