from __future__ import annotations

from datetime import datetime
from time import perf_counter

import pytest
from sqlalchemy import delete, event
from sqlalchemy.orm import Session

from tts_erp_v2.accounts.route_pages import required_pages
from tts_erp_v2.api.v2 import alibaba_refunds as api
from tts_erp_v2.db.models.plugin import AlibabaRefund as R
from tts_erp_v2.db.models.plugin import PluginLog
from tts_erp_v2.middleware.session_auth import SESSION_COOKIE_NAME
from tts_erp_v2.plugin.alibaba.refund_queries import link, number, pickup

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
BASE = "/v2/alibaba/refunds"
PAGE = "/v2/pages/alibaba-refunds"
ROWS = [
    {
        "account_id": "TEST_A",
        "captured_at": "2026-12-15T14:59:16+08:00",
        "created_at": "2026-12-14T11:00:00+08:00",
        "order_id": "TEST_P1",
        "raw_payload": {
            "options": {
                "date": "2026-12-15",
                "gmtAcceptEnd": "19:00",
                "gmtAcceptStart": "17:00",
                "type": "pickup",
            },
            "refundGoodsDetail": {
                "auctionTitle": "TEST_商品",
                "items": "2",
                "kinds": "1",
                "sellerName": "TEST_商家",
            },
        },
        "refund_id": "TEST_R1",
        "title_type": "待寄回退货",
        "updated_at": "2026-12-15T14:59:17+08:00",
    },
    {
        "account_id": "TEST_A",
        "captured_at": "2026-12-14T13:00:00+08:00",
        "created_at": "2026-12-13T09:00:00+08:00",
        "order_id": "TEST_P1",
        "raw_payload": {
            "options": {"type": "timeout"},
            "refundGoodsDetail": {
                "auctionTitle": "TEST_商品",
                "items": "2",
                "kinds": "1",
                "sellerName": "TEST_商家",
            },
        },
        "refund_id": "TEST_R2",
        "title_type": "商家拒绝退款待修改",
        "updated_at": "2026-12-14T13:00:01+08:00",
    },
]
EXPECTED = {
    "accounts": ["TEST_A"],
    "asOf": "2026-12-15T15:00:00+08:00",
    "limit": 20,
    "offset": 0,
    "orderTotal": 1,
    "records": [
        {
            "accountId": "TEST_A",
            "capturedAt": "2026-12-15T14:59:16+08:00",
            "createdAt": "2026-12-14T11:00:00+08:00",
            "imageUrl": None,
            "itemCount": 2,
            "kindCount": 1,
            "orderId": "TEST_P1",
            "pickup": {"date": "2026-12-15", "end": "19:00", "start": "17:00"},
            "productTitle": "TEST_商品",
            "refundId": "TEST_R1",
            "sameOrderCount": 2,
            "sellerName": "TEST_商家",
            "titleType": "待寄回退货",
            "updatedAt": "2026-12-15T14:59:17+08:00",
        }
    ],
    "statusOptions": ["待寄回退货", "商家拒绝退款待修改"],
    "summary": {
        "all": 2,
        "lastCapturedAt": "2026-12-15T14:59:16+08:00",
        "lastCreatedAt": "2026-12-14T11:00:00+08:00",
        "older": 1,
        "today": 1,
        "unknown": 0,
    },
    "total": 1,
}

NOW = datetime.fromisoformat(EXPECTED["asOf"])


def test_gate(
    api_client,
    release,
    ua_role_factory,
    ua_user_factory,
    ua_session_factory,
    admin_key,
    readwrite_key,
):
    assert required_pages("GET", BASE + "/") == ("page:alibaba-refunds",)
    assert not required_pages("GET", BASE + "-extra")
    paths = [PAGE, BASE, BASE + "/logs", BASE + "/detail?accountId=A&refundId=B"]
    for path in paths:
        assert api_client.get(path, follow_redirects=False).status_code in (
            401,
            302,
            303,
            307,
        )
        for key in (admin_key, readwrite_key):
            assert (
                api_client.get(
                    path, headers={"Authorization": "Bearer " + key}
                ).status_code
                == 403
            )
    new = ua_role_factory(
        "test_ua_new", api_tier="readonly", permissions=("page:alibaba-refunds",)
    )
    supplier = ua_role_factory(
        "test_ua_supplier",
        api_tier="readwrite",
        permissions=("page:buy-assistant-suppliers",),
    )
    denied = ua_role_factory("test_ua_denied", api_tier="readwrite", permissions=())
    for role in ("viewer", "operator", new, "admin", supplier, denied):
        user = ua_user_factory("test_ua_" + role, roles=(role,))
        api_client.cookies.set(SESSION_COOKIE_NAME, ua_session_factory(user.user_id))
        for path in paths:
            expected = 404 if "/detail" in path else 200
            assert api_client.get(path).status_code == (
                expected if role in (new, "admin") else 403
            )

        assert api_client.get(
            "/v2/buy-assistant/suppliers?names=TEST_shop"
        ).status_code == (200 if role in ("admin", "operator", supplier) else 403)


def test_retired_ledger(api_client, admin_key, db_session):
    from sqlalchemy import text

    assert (
        db_session.scalar(text("select to_regclass('plugin.buy_assistant_refunds')"))
        is None
    )
    assert (
        db_session.scalar(
            text(
                "select count(*) from security.permissions where code='page:buy-assistant-refunds'"
            )
        )
        == 0
    )
    headers = {"Authorization": "Bearer " + admin_key}
    for path in ("/v2/pages/buy-assistant-refunds", "/v2/buy-assistant/refunds"):
        assert api_client.get(path, headers=headers).status_code == 404
    assert not any(
        "/buy-assistant/refunds" in path for path in api_client.app.openapi()["paths"]
    )


@pytest.fixture
def client(api_client, ua_user_factory, ua_session_factory, db_engine, monkeypatch):
    monkeypatch.setattr(api, "clock", lambda: NOW)
    user = ua_user_factory("test_ua_refunds", roles=("admin",))
    api_client.cookies.set(SESSION_COOKIE_NAME, ua_session_factory(user.user_id))
    with Session(db_engine) as s:
        for row in ROWS:
            s.add(
                R(
                    **{
                        k: datetime.fromisoformat(v) if k.endswith("_at") else v
                        for k, v in row.items()
                    }
                )
            )
        s.commit()
    try:
        yield api_client
    finally:
        with db_engine.begin() as conn:
            conn.execute(delete(R).where(R.account_id.in_(["TEST_A", "TEST_B"])))


def test_contract(client, db_engine):
    body = client.get(BASE).json()
    assert body["code"] == 0 and body["requestId"] and body["message"] == "success"
    data = body["data"]
    assert sorted(data.pop("statusOptions")) == sorted(EXPECTED["statusOptions"])
    assert data == {k: v for k, v in EXPECTED.items() if k != "statusOptions"}
    assert (
        client.get(BASE + "?scope=older").json()["data"]["records"][0]["refundId"]
        == "TEST_R2"
    )
    with Session(db_engine) as s:
        s.add(
            R(
                account_id="TEST_B",
                order_id="TEST_P1",
                refund_id="TEST_R1",
                captured_at=NOW,
            )
        )
        s.commit()
    all_rows = client.get(BASE + "?scope=all").json()["data"]
    assert (all_rows["total"], all_rows["orderTotal"]) == (3, 2)
    assert all_rows["records"][0]["refundId"] == "TEST_R2"
    assert all_rows["records"][1]["sameOrderCount"] == 1
    assert (
        client.get(BASE + "?scope=all&multipleOnly=true").json()["data"]["total"] == 2
    )
    detail = client.get(BASE + "/detail?accountId=TEST_A&refundId=TEST_R1").json()[
        "data"
    ]
    assert detail["order"] is None and [r["refundId"] for r in detail["related"]] == [
        "TEST_R2"
    ]
    assert "raw" not in str(detail)
    for q in ["%", "_", chr(92), "商品", "", "test_r1"]:
        assert client.get(BASE, params={"q": q, "accountId": "TEST_A"}).json()["data"][
            "total"
        ] == int(q not in ["%", chr(92)])
    for query in [
        "limit=101",
        "offset=-1",
        "accountId=",
        "pickupDate=2026-02-30",
        "q=" + "a" * 101,
    ]:
        assert client.get(BASE + "?" + query).status_code == 422
    for query in ["accountId=TEST_C", "titleType=未知", "pickupDate=2026-12-16"]:
        assert client.get(BASE + "?" + query).json()["data"]["total"] == 0
    assert client.get(BASE + "?pickupDate=2026-12-15").json()["data"]["total"] == 1
    assert client.get(BASE + "?offset=30").json()["data"]["total"] == 2


def test_time_and_plan(client, db_engine):
    with Session(db_engine) as s:
        for i, at in enumerate(
            [None, "2026-12-15T07:00:01Z", "2026-12-14T15:59:59Z"]
            + ["2026-12-14T16:00:00Z"] * 21
        ):
            s.add(
                R(
                    account_id="TEST_B",
                    refund_id=str(9007199254740993 + i),
                    order_id="",
                    captured_at=datetime.fromisoformat(at) if at else None,
                    raw_payload={"refundGoodsDetail": []},
                )
            )
        s.commit()
    statements = []

    def count_sql(conn, cursor, statement, params, context, many):
        if "plugin.alibaba_refunds" in statement:
            statements.append(statement)

    event.listen(db_engine, "before_cursor_execute", count_sql)
    try:
        for limit in [1, 20]:
            statements.clear()
            start = perf_counter()
            with Session(db_engine) as s:
                data = api.queries.listing(
                    s, NOW, "TEST_B", "today", "", None, False, None, 0, limit
                )
            print(
                "refund list",
                limit,
                len(statements),
                round((perf_counter() - start) * 1000, 2),
                "ms",
            )
            assert len(statements) == 3
            assert data["total"] == 21 and data["orderTotal"] == 0
            assert data["summary"]["unknown"] == 2 and data["summary"]["older"] == 1
            assert all(r["sameOrderCount"] == 0 for r in data["records"])
    finally:
        event.remove(db_engine, "before_cursor_execute", count_sql)
    other = client.get(BASE + "?accountId=TEST_B&offset=20").json()["data"]["records"]
    assert len({r["refundId"] for r in data["records"] + other}) == 21


def test_logs(client, db_engine):
    with Session(db_engine) as s:
        for n, error, domain in [
            (None, None, "refund_list"),
            (0, None, "refund_list"),
            (7, None, "refund_list"),
            (7, "secret", "refund_list"),
            (8, None, "order_list"),
        ]:
            s.add(
                PluginLog(
                    seller_id="TEST_A",
                    advertiser_id="TEST_A",
                    plugin_version="TEST_v",
                    plugin_name="alibaba-sync",
                    level="info",
                    message="secret",
                    occurred_at=NOW,
                    context={
                        "domain": domain,
                        "rows_written": n,
                        "parse_error_class": error,
                        "server_received_at": NOW.isoformat()
                        if n is not None
                        else "bad",
                    },
                )
            )
        s.commit()
    events = client.get(BASE + "/logs?accountId=TEST_A").json()["data"]["events"]
    assert [e["result"] for e in events] == [
        "parseError",
        "processed",
        "empty",
        "unknown",
    ]
    assert events[1]["rowsWritten"] == 7 and "secret" not in str(events)
    assert not client.get(BASE + "/logs?accountId=TEST_B").json()["data"]["events"]


def test_invalid_fields():
    for url in [
        "http://dispute.1688.com",
        "https://dispute.1688.com.evil",
        "https://x@dispute.1688.com",
        "https://dispute.1688.com:444",
    ]:
        assert link(url) is None
    assert link("https://dispute.1688.com:443/path")
    for value in [[], {}, -1, 1.2, "2.0", "a", True]:
        assert number(value) is None and pickup(value) is None
    for day, start in [
        ("2026-02-30", "10:00"),
        ("2026-12-15", "25:00"),
        ("2026-12-15", "14:00"),
    ]:
        assert (
            pickup(
                {
                    "type": "pickup",
                    "date": day,
                    "gmtAcceptStart": start,
                    "gmtAcceptEnd": "12:00",
                }
            )
            is None
        )


def test_existing_roles_upgrade(db_session, monkeypatch):
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path

    from sqlalchemy import text

    path = Path(__file__).parents[2] / "alembic/versions/0123_alibaba_refunds.py"
    spec = spec_from_file_location("refund_migration", path)
    assert spec and spec.loader
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    monkeypatch.setattr(
        migration.op, "execute", lambda sql: db_session.execute(text(sql))
    )

    def bindings():
        return set(
            db_session.execute(
                text("SELECT role_code, permission_code FROM security.role_permissions")
            )
        )

    before = bindings()
    migration.downgrade()
    migration.upgrade()
    migration.upgrade()
    assert bindings() == before
    assert {role for role, code in bindings() if code == "page:alibaba-refunds"} == {
        "admin"
    }


def test_replay_and_join(client, db_engine):
    from tts_erp_v2.db.models.plugin import AlibabaOrder, AlibabaOrderDetail
    from tts_erp_v2.plugin.alibaba.parser import ParsedRefund
    from tts_erp_v2.plugin.alibaba.repository import upsert_refunds

    with Session(db_engine) as session:
        for state in ("TEST_first", "TEST_second"):
            upsert_refunds(
                session,
                account_id="TEST_A",
                refunds=[ParsedRefund("TEST_R1", "TEST_P1", None, state, None, {})],
                captured_at=NOW,
            )
        session.add(
            AlibabaOrder(
                account_id="TEST_B", order_id="TEST_P1", status_label="TEST_wrong"
            )
        )
        session.add(
            AlibabaOrder(
                account_id="TEST_A",
                order_id="TEST_P1",
                status_label="TEST_right",
                gmt_create=NOW,
            )
        )
        session.add(
            R(account_id="TEST_B", refund_id="TEST_orphan", order_id="TEST_only")
        )
        session.add(AlibabaOrderDetail(account_id="TEST_B", order_id="TEST_only"))
        session.add(AlibabaOrderDetail(account_id="TEST_B", order_id="TEST_P1"))
        session.commit()
    try:
        data = client.get(BASE + "/detail?accountId=TEST_A&refundId=TEST_R1").json()[
            "data"
        ]
        assert (
            data["record"]["titleType"] == "TEST_second"
            and data["record"]["sameOrderCount"] == 2
        )
        orphan = client.get(BASE + "/detail?accountId=TEST_B&refundId=TEST_orphan")
        assert orphan.headers["X-Refund-As-Of"] == NOW.isoformat()
        assert orphan.json()["data"]["order"] == {
            "statusLabel": None,
            "orderedAt": None,
            "hasDetail": True,
        }
        assert data["order"] == {
            "statusLabel": "TEST_right",
            "orderedAt": EXPECTED["asOf"],
            "hasDetail": False,
        }
    finally:
        with db_engine.begin() as conn:
            for model in (AlibabaOrderDetail, AlibabaOrder):
                conn.execute(
                    delete(model).where(
                        model.account_id.in_(["TEST_A", "TEST_B"]),
                        model.order_id.in_(["TEST_P1", "TEST_only"]),
                    )
                )
