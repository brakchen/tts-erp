"""按采购账号和订单检查三种采集快照的只读核对接口。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from tests.api.test_alibaba_sync_api import _dump_payload, _post_dumps
from tts_erp_v2.accounts.route_pages import required_pages
from tts_erp_v2.api.v2 import alibaba_refunds as api
from tts_erp_v2.db.models.plugin import (
    AlibabaOrder,
    AlibabaOrderDetail,
    AlibabaRefund,
    PluginLog,
)
from tts_erp_v2.middleware.session_auth import SESSION_COOKIE_NAME

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
URL = "/v2/alibaba/refunds/reconciliation"
A, B = "TEST_reconcile_A", "TEST_reconcile_B"
ORDER = "TEST_shared_order"
LINE = "9087654321098765432"
EARLY = datetime.fromisoformat("2026-12-17T23:45:00Z")
ORDER_TIME = EARLY + timedelta(minutes=5)
LATE = EARLY + timedelta(minutes=10)
NOW = EARLY + timedelta(minutes=20)


def test_requires_authorized_page_session(
    api_client,
    admin_key,
    readwrite_key,
    ua_user_factory,
    ua_session_factory,
    ua_role_factory,
):
    assert required_pages("GET", URL) == ("page:alibaba-refunds",)
    assert api_client.get(URL, follow_redirects=False).status_code == 401
    for key in (admin_key, readwrite_key):
        assert (
            api_client.get(URL, headers={"Authorization": f"Bearer {key}"}).status_code
            == 403
        )
    role = ua_role_factory(
        "test_ua_reconcile", api_tier="readonly", permissions=("page:alibaba-refunds",)
    )
    for name, expected in (("operator", 403), (role, 200)):
        user = ua_user_factory("test_ua_" + name, roles=(name,))
        api_client.cookies.set(SESSION_COOKIE_NAME, ua_session_factory(user.user_id))
        assert api_client.get(URL).status_code == expected


def _quantity(count: int) -> dict:
    return {
        "calAmount": str(count),
        "realAmount": float(count),
        "realAmountStr": str(count),
        "amountFactor": 1.0,
    }


def _order(
    account: str,
    order_id: str,
    refund_id: str,
    *,
    mixed: bool = False,
    status: str = "refundsuccess",
) -> AlibabaOrder:
    entries = [
        {
            "entryId": LINE,
            "quantity": _quantity(2),
            "entryExtension": {"refundId": refund_id, "refundStatus": status},
        }
    ]
    if mixed:
        entries.append({"entryId": "TEST_second", "quantity": _quantity(1)})
    return AlibabaOrder(
        account_id=account,
        order_id=order_id,
        captured_at=ORDER_TIME,
        order_entries=entries,
        raw_payload={"buyerInfo": "TEST_private"},
    )


def _detail(
    account: str,
    order_id: str,
    at: datetime | None,
    *entries: tuple[str | int, int, int],
) -> AlibabaOrderDetail:
    return AlibabaOrderDetail(
        account_id=account,
        order_id=order_id,
        captured_at=at,
        raw_payload={
            "orderEntries": [
                {
                    "id": key,
                    "quantity": f"{quantity}.0",
                    "refundCount": str(refunded),
                }
                for key, quantity, refunded in entries
            ],
            "buyerLoginId": "TEST_private",
        },
    )


def _card(
    account: str, order_id: str | None, refund_id: str, at: datetime
) -> AlibabaRefund:
    return AlibabaRefund(
        account_id=account,
        order_id=order_id,
        refund_id=refund_id,
        captured_at=at,
        title_type="待寄回退货",
        raw_payload={"details": "TEST_private"},
    )


@pytest.fixture
def wire(api_client, db_engine, ua_user_factory, ua_session_factory, monkeypatch):
    monkeypatch.setattr(api, "clock", lambda: NOW)
    user = ua_user_factory("test_ua_reconcile_admin", roles=("admin",))
    yield api_client, ua_session_factory(user.user_id)
    with db_engine.begin() as conn:
        for model in (AlibabaRefund, AlibabaOrderDetail, AlibabaOrder):
            conn.execute(delete(model).where(model.account_id.in_((A, B))))
        conn.execute(
            delete(PluginLog).where(
                PluginLog.plugin_name == "alibaba-sync", PluginLog.seller_id.in_((A, B))
            )
        )


@pytest.fixture
def client(wire, db_engine):
    api_client, token = wire
    api_client.cookies.set(SESSION_COOKIE_NAME, token)
    with Session(db_engine) as session:
        session.add_all(
            [
                # 同单号、同退款号、同商品行号。A 无卡片，明细顺序与列表相反。
                _order(A, ORDER, "TEST_R1", mixed=True),
                _detail(A, ORDER, LATE, ("TEST_second", 1, 0), (int(LINE), 2, 2)),
                _order(B, ORDER, "TEST_R1"),
                _detail(B, ORDER, ORDER_TIME, (LINE, 2, 0)),
                _card(B, ORDER, "TEST_R1", LATE),
                _order(B, "TEST_pending", "TEST_R2", status="waitselleragree"),
                _detail(B, "TEST_pending", LATE, (LINE, 2, 0)),
                _order(A, "TEST_stale", "TEST_R2"),
                _detail(A, "TEST_stale", ORDER_TIME, (LINE, 2, 2)),
                _card(A, "TEST_stale", "TEST_R2", EARLY),
                _card(A, "TEST_cards_only", "TEST_R3", EARLY),
                _card(A, "TEST_cards_only", "TEST_R4", LATE),
                _card(A, None, "TEST_null", LATE),
                _card(A, "  ", "TEST_blank", LATE),
                _detail(A, "TEST_detail_only", None, (LINE, 2, 1)),
                _order(A, "TEST_order_only", "TEST_R5"),
            ]
        )
        session.commit()
    return api_client


def _data(client, **params):
    response = client.get(URL, params=params)
    assert response.status_code == 200
    assert "TEST_private" not in response.text
    body = response.json()
    assert body["code"] == 0 and body["requestId"]
    assert body["data"]["asOf"] == "2026-12-18T08:05:00+08:00"
    return body["data"]


def test_match_by_account_order_and_entry_without_card(client):
    data = _data(client, orderId=ORDER)
    assert data["total"] == 2
    a, b = data["records"]
    assert (a["accountId"], a["orderId"], a["status"]) == (A, ORDER, "partial_refund")
    assert a["orderCapturedAt"] == "2026-12-18T07:50:00+08:00"
    assert a["detailCapturedAt"] == "2026-12-18T07:55:00+08:00"
    assert a["cards"] == []
    entries = {row["entryId"]: row for row in a["entries"]}
    first = entries[LINE]
    assert (first["quantity"], first["refundCount"], first["status"]) == (
        2,
        2,
        "full_refund",
    )
    assert (first["refundId"], first["refundStatus"]) == ("TEST_R1", "refundsuccess")
    assert entries["TEST_second"]["refundCount"] == 0
    assert entries["TEST_second"]["status"] == "no_refund"
    assert (b["accountId"], b["orderId"], b["status"]) == (B, ORDER, "conflict")
    assert b["reasons"] and b["entries"][0]["refundCount"] == 0
    assert b["cards"] == [
        {
            "refundId": "TEST_R1",
            "titleType": "待寄回退货",
            "capturedAt": "2026-12-18T07:55:00+08:00",
        }
    ]
    assert _data(client, accountId=B, orderId=ORDER)["records"] == [b]
    assert _data(client, accountId=A, orderId="TEST_shared")["total"] == 0


def test_old_card_is_visible_without_reversing_confirmed_success(client):
    (row,) = _data(client, accountId=A, orderId="TEST_stale")["records"]
    assert row["status"] == "full_refund"
    assert "stale_card" in row["reasons"]
    assert row["cards"][0]["capturedAt"] == "2026-12-18T07:45:00+08:00"
    assert row["cards"][0]["titleType"] == "待寄回退货"


def test_waiting_for_seller_is_processing_even_without_card(client):
    (row,) = _data(client, accountId=B, orderId="TEST_pending")["records"]
    assert row["status"] == "processing"
    assert row["entries"][0]["refundStatus"] == "waitselleragree"
    assert row["entries"][0]["refundCount"] == 0
    assert row["cards"] == []


def test_union_paginates_orders_by_latest_source_with_stable_ties(client):
    pages = [_data(client, accountId=A, limit=2, offset=n) for n in (0, 2, 4, 6)]
    for i, page in enumerate(pages):
        assert (page["total"], page["limit"], page["offset"]) == (5, 2, 2 * i)
    assert pages[-1]["records"] == []
    rows = [r for page in pages for r in page["records"]]
    assert [r["orderId"] for r in rows] == [
        "TEST_cards_only",
        ORDER,
        "TEST_order_only",
        "TEST_stale",
        "TEST_detail_only",
    ]
    assert {card["refundId"] for card in rows[0]["cards"]} == {"TEST_R3", "TEST_R4"}
    assert rows[0]["orderCapturedAt"] is None and rows[2]["detailCapturedAt"] is None
    assert all(rows[i]["status"] == "incomplete" for i in (0, 2, 4))


def test_filter_bounds(client):
    for params in ({"limit": 101}, {"offset": -1}, {"accountId": ""}, {"orderId": " "}):
        assert client.get(URL, params=params).status_code == 422


@pytest.mark.parametrize(
    ("card_order", "status", "reason"),
    [
        (None, "incomplete", "missing_card_order_id"),
        ("TEST_other", "conflict", "card_order_conflict"),
    ],
)
def test_same_refund_id_with_wrong_or_unknown_order(
    wire, db_engine, card_order, status, reason
):
    client, token = wire
    client.cookies.set(SESSION_COOKIE_NAME, token)
    with Session(db_engine) as session:
        session.add_all(
            [
                _order(A, ORDER, "TEST_same"),
                _detail(A, ORDER, LATE, (LINE, 2, 2)),
                _card(A, card_order, "TEST_same", LATE),
            ]
        )
        session.commit()
    (row,) = _data(client, accountId=A, orderId=ORDER)["records"]
    assert row["cards"] == []
    assert row["status"] == row["entries"][0]["status"] == status
    assert row["reasons"] == row["entries"][0]["reasons"] == [reason]


def test_delayed_dumps_cannot_reverse_reconciliation(wire, readwrite_key):
    client, token = wire
    refund = "TEST_wire_refund"

    def send(domain, data, at):
        payload = _dump_payload(
            domain,
            {"data": data},
            created_at=at.isoformat(),
            main_order_id=ORDER if domain == "order_detail" else None,
        )
        payload["scope"]["accountId"] = A
        response = _post_dumps(client, readwrite_key, payload)
        assert response.status_code == 200 and response.json()["data"] == {}

    for delay, status, count, title in [
        (timedelta(), "refundsuccess", 2, "待寄回退货"),
        (timedelta(hours=1), "waitselleragree", 0, "商家拒绝退款待修改"),
    ]:
        entries = _order(A, ORDER, refund, status=status).order_entries
        order = {"idStr": ORDER, "status": "success", "orderEntries": entries}
        result = json.dumps({"data": {"data": [order]}})
        detail = _detail(A, ORDER, LATE, (LINE, 2, count)).raw_payload
        card = {"orderId": ORDER, "refundId": refund, "titleType": title}
        send("order_list", {"data": {"result": result}}, ORDER_TIME - delay)
        send("order_detail", {"model": {"id": ORDER, **(detail or {})}}, LATE - delay)
        send("refund_list", {"data": {"cardBlocks": [card]}}, EARLY - delay)

    client.cookies.set(SESSION_COOKIE_NAME, token)
    (row,) = _data(client, accountId=A, orderId=ORDER)["records"]
    assert row["status"] == "full_refund" and "stale_card" in row["reasons"]
    assert row["orderCapturedAt"] == "2026-12-18T07:50:00+08:00"
    assert row["detailCapturedAt"] == "2026-12-18T07:55:00+08:00"
    (entry,) = row["entries"]
    assert (entry["entryId"], entry["refundStatus"], entry["refundCount"]) == (
        LINE,
        "refundsuccess",
        2,
    )
    assert row["cards"] == [
        {
            "refundId": refund,
            "titleType": "待寄回退货",
            "capturedAt": "2026-12-18T07:45:00+08:00",
        }
    ]


def test_after_sale_cards_match_by_account_and_both_ids(wire, db_engine):
    client, token = wire
    client.cookies.set(SESSION_COOKIE_NAME, token)
    order = _order(A, ORDER, "TEST_standard")
    order.order_entries[0]["entryExtension"].update(
        refundIdForAs="TEST_after_sale", refundStatusForAs="waitselleragree"
    )
    with Session(db_engine) as session:
        session.add_all(
            [
                order,
                _detail(A, ORDER, LATE, (LINE, 2, 1)),
                _card(A, "TEST_wrong_order", "TEST_after_sale", LATE),
                _card(B, ORDER, "TEST_after_sale", LATE),
            ]
        )
        session.commit()
    (record,) = _data(client, accountId=A, orderId=ORDER)["records"]
    assert not record["cards"]
    (entry,) = record["entries"]
    assert entry["refundId"] == "TEST_standard"
    assert entry["refundIdForAs"] == "TEST_after_sale"
    assert record["status"] == entry["status"] == "conflict"
    assert "card_order_conflict" in record["reasons"]
