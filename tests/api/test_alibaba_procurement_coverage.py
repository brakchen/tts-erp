from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from tts_erp_v2.accounts.route_pages import required_pages
from tts_erp_v2.api.v2 import alibaba_refunds as api
from tts_erp_v2.db.models.commerce import ChannelAccount, SalesOrder
from tts_erp_v2.db.models.miaoshou import (
    MiaoshouPurchaseOrderRawRecord,
    MiaoshouTiktokPurchaseOrderLink,
)
from tts_erp_v2.db.models.plugin import AlibabaOrder
from tts_erp_v2.middleware.session_auth import SESSION_COOKIE_NAME

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

URL = "/v2/alibaba/refunds/procurement-coverage"
NOW = datetime.fromisoformat("2026-12-30T16:00:00+00:00")
SHOP_ID = "TEST_coverage_shop"
ACCOUNT_ID = "TEST_coverage_account"
PURCHASE_PREFIX = "TEST_coverage_purchase_"
ORDER_PREFIX = "TEST_coverage_order_"
CATEGORIES = (
    "LINKED_1688",
    "MISSING_ALIBABA_HEADER",
    "NON_1688_PURCHASE",
    "UNKNOWN_PURCHASE_PLATFORM",
    "MISSING_PURCHASE_LINK_SHIPPED",
    "NO_PURCHASE_EVIDENCE_UNSHIPPED",
)


def _scenario(name, purchase_id, platform, *, shipped=True, header=False, structured=False):
    return {
        "name": name,
        "purchase_id": purchase_id,
        "platform": platform,
        "shipped": shipped,
        "header": header,
        "structured": structured,
    }


SCENARIOS = [
    _scenario("linked", PURCHASE_PREFIX + "linked", "1688", header=True, structured=True),
    _scenario("linked_miaoshou", PURCHASE_PREFIX + "linked_miaoshou", "1688妙手", header=True, structured=True),
    _scenario("missing_header", PURCHASE_PREFIX + "missing_header", "1688"),
    _scenario("pdd", PURCHASE_PREFIX + "pdd", "拼多多"),
    _scenario("unknown", "TEST_383cc734e3c149fe0a8080fb5c2acf1d", None),
    _scenario("shipped", None, None),
    _scenario("unshipped", None, None, shipped=False),
    _scenario("legacy", "5127000000000000000", None, header=True),
]


def _seed(db_engine):
    with Session(db_engine) as session:
        shop = ChannelAccount(platform="tiktok", shop_id=SHOP_ID)
        session.add(shop)
        session.flush()
        for scenario in SCENARIOS:
            name = scenario["name"]
            order = SalesOrder(
                shop_pk=shop.id,
                order_id=ORDER_PREFIX + name,
                status="CANCELLED",
                shipped_at=NOW if scenario["shipped"] else None,
            )
            session.add(order)
            session.flush()
            if scenario["purchase_id"] is None:
                continue
            raw = MiaoshouPurchaseOrderRawRecord(
                external_purchase_order_id=scenario["purchase_id"],
                endpoint="TEST_coverage_endpoint",
                payload_hash="TEST_coverage_hash_" + name,
                captured_at=NOW,
                payload={
                    "purchasePlatformName": scenario["platform"],
                    "opOrderPackageList": [{"platformOrderSn": order.order_id}],
                },
            )
            session.add(raw)
            if scenario["header"]:
                session.add(
                    AlibabaOrder(
                        account_id=ACCOUNT_ID,
                        order_id=scenario["purchase_id"],
                        captured_at=NOW,
                    )
                )
            if scenario["structured"]:
                session.flush()
                session.add(
                    MiaoshouTiktokPurchaseOrderLink(
                        raw_record_id=raw.id,
                        purchase_order_sn=scenario["purchase_id"],
                        platform_order_sn=order.order_id,
                        order_pk=order.id,
                        shop_pk=shop.id,
                        purchase_platform="1688",
                        active=True,
                    )
                )
        session.commit()


def _cleanup(db_engine):
    with db_engine.begin() as conn:
        conn.execute(
            delete(MiaoshouTiktokPurchaseOrderLink).where(
                MiaoshouTiktokPurchaseOrderLink.purchase_order_sn.like(PURCHASE_PREFIX + "%")
                | MiaoshouTiktokPurchaseOrderLink.platform_order_sn.like(ORDER_PREFIX + "%")
            )
        )
        conn.execute(
            delete(MiaoshouPurchaseOrderRawRecord).where(
                MiaoshouPurchaseOrderRawRecord.external_purchase_order_id.like(
                    PURCHASE_PREFIX + "%"
                )
                | MiaoshouPurchaseOrderRawRecord.external_purchase_order_id.in_(
                    ["TEST_383cc734e3c149fe0a8080fb5c2acf1d", "5127000000000000000"]
                )
            )
        )
        conn.execute(delete(AlibabaOrder).where(AlibabaOrder.account_id == ACCOUNT_ID))
        conn.execute(delete(SalesOrder).where(SalesOrder.order_id.like(ORDER_PREFIX + "%")))
        conn.execute(delete(ChannelAccount).where(ChannelAccount.shop_id == SHOP_ID))


@pytest.fixture
def client(api_client, db_engine, ua_user_factory, ua_session_factory, monkeypatch):
    monkeypatch.setattr(api, "clock", lambda: NOW)
    _seed(db_engine)
    user = ua_user_factory("test_ua_coverage_admin", roles=("admin",))
    api_client.cookies.set(SESSION_COOKIE_NAME, ua_session_factory(user.user_id))
    yield api_client
    _cleanup(db_engine)


def test_requires_authorized_page_session(
    api_client, admin_key, readwrite_key, ua_user_factory, ua_session_factory, ua_role_factory
):
    assert required_pages("GET", URL) == ("page:alibaba-refunds",)
    assert api_client.get(URL, follow_redirects=False).status_code == 401
    for key in (admin_key, readwrite_key):
        assert api_client.get(URL, headers={"Authorization": f"Bearer {key}"}).status_code == 403
    role = ua_role_factory(
        "test_ua_coverage", api_tier="readonly", permissions=("page:alibaba-refunds",)
    )
    user = ua_user_factory("test_ua_coverage_reader", roles=(role,))
    api_client.cookies.set(SESSION_COOKIE_NAME, ua_session_factory(user.user_id))
    assert api_client.get(URL).status_code == 200


@pytest.mark.parametrize("category", CATEGORIES)
def test_procurement_categories(client, category):
    response = client.get(URL, params={"category": category})
    assert response.status_code == 200
    data = response.json()["data"]
    expected_count = 3 if category == "LINKED_1688" else 1
    assert data["summary"][category] == expected_count
    assert data["total"] == expected_count
    assert len(data["records"]) == expected_count
    assert {row["category"] for row in data["records"]} == {category}


def test_procurement_legacy_numeric_alibaba_order_is_linked(client):
    response = client.get(URL, params={"category": "LINKED_1688"})
    data = response.json()["data"]
    assert data["summary"]["LINKED_1688"] == 3
    assert data["total"] == 3
    assert {row["orderId"] for row in data["records"]} == {
        ORDER_PREFIX + "linked",
        ORDER_PREFIX + "linked_miaoshou",
        ORDER_PREFIX + "legacy",
    }


def test_procurement_rejects_unknown_category(client):
    response = client.get(URL, params={"category": "NOT_A_CATEGORY"})
    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_CATEGORY"
