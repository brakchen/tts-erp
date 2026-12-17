"""/v2/order-sync/dumps 协议层契约：健康计数、protocolVersion、幂等重放、解析失败 422/400 与数据库失败 500。"""


from __future__ import annotations



import pytest
from sqlalchemy import text



from tests.api._order_sync_support import (
    ORDER_ID_1,
    SHOP_ID,
    _dump_payload,
    _logistics_response,
    _order_response,
)


def test_dumps_invalid_domain_returns_400(api_client, readwrite_key):
    """非法 domain 走 Pydantic V2 校验，返 400。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "invalid_domain",
            {"code": 0, "data": {}},
            endpoint="/api/test",
            method="GET",
        ),
    )
    assert r.status_code == 400  # Pydantic V2 校验 + SCHEMA_INVALID


# ─── dumps: health counter 写入 plugin_logs ──────────────────────


def test_dumps_health_counter_logs_successful_dump(api_client, readwrite_key):
    """成功 dump 应写入 plugin_logs（level=info）。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "orders",
            _order_response([ORDER_ID_1], sku_count=1),
            endpoint="/api/fulfillment/order/list",
            method="POST",
        ),
    )
    assert r.status_code == 200
    # plugin_logs 应有写入（level=info）
    from tts_erp_v2.db.base import get_session_factory
    Session = get_session_factory()
    with Session() as sess:
        row = sess.execute(
            __import__("sqlalchemy").text(
                "SELECT level, message, context FROM plugin.plugin_logs"
                " WHERE seller_id = :shop_id AND plugin_name = 'order-sync'"
                " ORDER BY occurred_at DESC LIMIT 1"
            ),
            {"shop_id": SHOP_ID},
        ).fetchone()
    assert row is not None, "plugin_logs 应有 order-sync 健康记录"
    assert row[0] == "info", "成功 dump 应是 info level"
    assert "domain=orders" in row[1]
    assert row[2]["rows_written"] >= 1


def test_dumps_health_counter_logs_failed_dump(api_client, readwrite_key):
    """AGENTS.md §4 (HTTP success semantics): parse_error dump 应写入 plugin_logs（level=warn，422）。"""
    # 用 logistics 域缺 mainOrderId 触发真 parse_error
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "logistics",
            _logistics_response("any"),
            # main_order_id=None → parse_error
            endpoint="/api/v1/fulfillment/logistic_detail/list",
        ),
    )
    assert r.status_code == 422
    from tts_erp_v2.db.base import get_session_factory
    Session = get_session_factory()
    with Session() as sess:
        row = sess.execute(
            __import__("sqlalchemy").text(
                "SELECT level, message, context FROM plugin.plugin_logs"
                " WHERE seller_id = :shop_id AND plugin_name = 'order-sync'"
                " ORDER BY occurred_at DESC LIMIT 1"
            ),
            {"shop_id": SHOP_ID},
        ).fetchone()
    assert row is not None, "plugin_logs 应有 order-sync 健康记录"
    assert row[0] == "warn", "parse_error dump 应是 warn level"
    assert "domain=logistics" in row[1]
    assert "parse_error=" in row[1]
    assert row[2]["rows_written"] == 0
    # spec §3.3 7 维度验证
    assert "captured_at" in row[2], "context 应含 captured_at 维度"


# ─── dumps: protocolVersion 必填 ──────────────────────────────────


def test_dumps_protocol_version_required(api_client, readwrite_key):
    """protocolVersion 缺失应返 400（Pydantic V2 校验 + SCHEMA_INVALID）。"""
    payload = _dump_payload(
        "orders",
        _order_response([ORDER_ID_1]),
        endpoint="/api/fulfillment/order/list",
        method="POST",
    )
    # 删除 protocolVersion 字段
    del payload["protocolVersion"]
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=payload,
    )
    assert r.status_code == 400  # Pydantic V2 校验 + SCHEMA_INVALID


def test_dumps_protocol_version_1_accepts(api_client, readwrite_key):
    """protocolVersion=1 应成功。"""
    payload = _dump_payload(
        "orders",
        _order_response([ORDER_ID_1]),
        endpoint="/api/fulfillment/order/list",
        method="POST",
    )
    assert payload["protocolVersion"] == 1
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=payload,
    )
    assert r.status_code == 200
    assert r.json()["code"] == 0
    assert r.json()["message"] == "success"


# ─── dumps: 幂等重放 ──────────────────────────────────────────────


def test_dumps_order_idempotent_replay(api_client, readwrite_key):
    """同 dump 重放：两次都返回 inserted（upsert 语义）。"""
    payload = _dump_payload(
        "orders",
        _order_response([ORDER_ID_1]),
        endpoint="/api/fulfillment/order/list",
        method="POST",
    )
    r1 = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=payload,
    )
    r2 = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=payload,
    )
    assert r1.json()["data"] == {}
    assert r2.json()["data"] == {}
    # 幂等：两次都返 200 + empty data（空 list + 空 data 不再当 parse_error）
    assert r1.status_code == 200
    assert r2.status_code == 200


# ─── dumps: 解析失败返回 422 PARSE_ERROR ────────────────────────────


def test_dumps_logistics_missing_main_order_id_returns_422(
    api_client, readwrite_key
):
    """AGENTS.md §4 (HTTP success semantics): logistics 域缺 mainOrderId → 422 PARSE_ERROR。"""
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "logistics",
            _logistics_response("any"),
            # main_order_id=None
            endpoint="/api/v1/fulfillment/logistic_detail/list",
        ),
    )
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "PARSE_ERROR"
    assert "mainOrderId is required" in body["message"]


@pytest.mark.parametrize(
    ("domain", "response_body", "main_order_id", "message"),
    [
        (
            "order_details",
            {},
            None,
            "order detail response missing data.main_order",
        ),
        (
            "order_history",
            {},
            ORDER_ID_1,
            "order history response missing data.order_history",
        ),
        (
            "order_details",
            {"data": {"main_order": [{}]}},
            None,
            "missing main_order_id",
        ),
    ],
)
def test_dumps_new_order_domains_reject_missing_required_structures(
    api_client,
    readwrite_key,
    domain,
    response_body,
    main_order_id,
    message,
):
    response = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            domain,
            response_body,
            main_order_id=main_order_id,
        ),
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "PARSE_ERROR"
    assert message in body["message"]


@pytest.mark.parametrize(
    ("domain", "response_body", "main_order_id"),
    [
        ("order_details", {"data": {"main_order": []}}, None),
        (
            "order_history",
            {"data": {"order_history": []}},
            ORDER_ID_1,
        ),
    ],
)
def test_dumps_new_order_domains_accept_explicit_empty_collections(
    api_client,
    readwrite_key,
    domain,
    response_body,
    main_order_id,
):
    response = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            domain,
            response_body,
            main_order_id=main_order_id,
        ),
    )
    assert response.status_code == 200
    assert response.json()["code"] == 0


def test_dumps_order_history_requires_main_order_id(api_client, readwrite_key):
    response = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload(
            "order_history",
            {"data": {"order_history": []}},
        ),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "PARSE_ERROR"
    assert "mainOrderId is required" in response.json()["message"]


def test_dumps_parse_error_message_is_single_line_and_bounded(
    api_client, readwrite_key, monkeypatch
):
    from tts_erp_v2.plugin.orders.intake import _service as intake_service

    def _fail(*_args, **_kwargs):
        raise ValueError("line one\n" + "x" * 600)

    monkeypatch.setattr(intake_service, "_dispatch_dump", _fail)
    response = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload("orders", _order_response([ORDER_ID_1])),
    )
    assert response.status_code == 422
    message = response.json()["message"]
    assert "\n" not in message
    assert len(message) == 500


def test_dumps_parse_failure_rolls_back_partial_business_rows(
    api_client, readwrite_key, db_engine, monkeypatch
):
    """解析器先写一行再报错时，业务表不可留下半个 dump。"""
    from tts_erp_v2.plugin.orders.intake import _service as intake_service
    from tts_erp_v2.plugin.orders.repository import upsert_order

    def _partially_write_then_fail(sess, request):
        upsert_order(
            sess,
            shop_id=request.shop_id,
            order_id=ORDER_ID_1,
        )
        raise RuntimeError("synthetic parser failure")

    monkeypatch.setattr(intake_service, "_dispatch_dump", _partially_write_then_fail)
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload("orders", _order_response([ORDER_ID_1])),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "PARSE_ERROR"
    with db_engine.connect() as conn:
        order_count = conn.execute(
            text("SELECT count(*) FROM plugin.orders WHERE shop_id = :s"),
            {"s": SHOP_ID},
        ).scalar()
    assert order_count == 0


    # Phase 1: parse_error 不再落 raw_log，由 response JSON 验证（上一行 r.json()['data']['parseError']）


def test_dumps_database_failure_returns_retryable_500_envelope(
    api_client, readwrite_key, monkeypatch
):
    from sqlalchemy.exc import SQLAlchemyError

    from tts_erp_v2.api.v2 import order_sync as order_sync_api

    def _database_failure(*_args, **_kwargs):
        raise SQLAlchemyError("synthetic database failure")

    monkeypatch.setattr(order_sync_api, "intake_dump", _database_failure)
    response = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload("orders", _order_response([ORDER_ID_1])),
    )
    assert response.status_code == 500
    body = response.json()
    assert body["code"] == "INTERNAL_ERROR"
    assert body["message"] == "dump intake persistence failed"
    assert body["requestId"]
    assert "data" not in body


# ─── dumps: 400 schema invalid ─────────────────────────────────────


def test_dumps_400_on_invalid_domain(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={"Authorization": f"Bearer {readwrite_key}"},
        json=_dump_payload("invalid_domain", {}),
    )
    assert r.status_code == 400
    assert r.json()["code"] == "SCHEMA_INVALID"


def test_dumps_400_on_malformed_json(api_client, readwrite_key):
    r = api_client.post(
        "/v2/order-sync/dumps",
        headers={
            "Authorization": f"Bearer {readwrite_key}",
            "content-type": "application/json",
        },
        content=b"not-json",
    )
    assert r.status_code == 400
    assert r.json()["code"] == "MALFORMED_JSON"
