"""API tests for the 售后管理 page data endpoints (/v2/after-sales/*)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import text

SHOP_ID = "TEST_AFTERSALES_SHOP_A"
ORDER_ID = "TEST_AFTERSALES_ORDER_1"


def _seed_case(db_engine) -> dict[str, int]:
    with db_engine.begin() as conn:
        shop_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO commerce.shops "
                "(platform, shop_id, account_name, status) "
                "VALUES ('tiktok', :shop_id, :shop_id, 'active') RETURNING id"
            ),
            {"shop_id": SHOP_ID},
        ).scalar_one()
        order_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO commerce.sales_orders "
                "(shop_pk, order_id, status, currency, total_amount) "
                "VALUES (:shop_pk, :order_id, 'COMPLETED', 'VND', 100000) "
                "RETURNING id"
            ),
            {"shop_pk": shop_pk, "order_id": ORDER_ID},
        ).scalar_one()
        line_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO commerce.sales_order_lines "
                "(order_pk, external_line_id, product_name_snapshot, "
                " variant_name_snapshot, quantity) "
                "VALUES (:order_pk, 'TEST_LINE_1', 'TEST Polo', '黑色 3XL', 1) "
                "RETURNING id"
            ),
            {"order_pk": order_pk},
        ).scalar_one()
        case_pk = conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO after_sales.cases "
                "(shop_pk, order_pk, external_case_id, case_type, status, "
                " reason_code, reason_text, refund_amount, currency, "
                " created_at_source) "
                "VALUES (:shop_pk, :order_pk, 'TEST_CASE_1', 'RETURN_AND_REFUND', "
                " 'AWAITING_BUYER_SHIP', 'TEST_reason_code', "
                " 'TEST Change of mind', 528687, 'VND', :created) "
                "RETURNING id"
            ),
            {
                "shop_pk": shop_pk,
                "order_pk": order_pk,
                "created": datetime(2026, 11, 13, 2, 34, tzinfo=UTC),
            },
        ).scalar_one()
        conn.execute(  # pi-lens-ignore: python-sql-injection
            text(
                "INSERT INTO after_sales.case_lines "
                "(case_id, sales_order_line_id, external_case_line_id, "
                " quantity, refund_amount, currency) "
                "VALUES (:case_pk, :line_pk, 'TEST_CL_1', 1, 528687, 'VND')"
            ),
            {"case_pk": case_pk, "line_pk": line_pk},
        )
    return {"shop_pk": int(shop_pk), "case_pk": int(case_pk)}


def test_after_sales_page_renders_bootstrap(api_client, db_engine, readonly_key):
    _seed_case(db_engine)
    response = api_client.get(
        "/v2/pages/after-sales",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "private, no-store"

    from tests.api.test_frontend_pages import _bootstrap

    bootstrap = _bootstrap(response.text)
    assert bootstrap["pageId"] == "after-sales"
    active = [item for item in bootstrap["navigation"] if item["id"] == "after-sales"]
    assert len(active) == 1
    assert active[0]["label"] == "售后管理"
    assert active[0]["group"] == "售后"


def test_after_sales_cases_list_with_lines(api_client, db_engine, readonly_key):
    seeded = _seed_case(db_engine)
    response = api_client.get(
        "/v2/after-sales/cases",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] >= 1
    match = [item for item in body["items"] if item["casePk"] == seeded["case_pk"]]
    assert len(match) == 1
    case = match[0]
    assert case["caseType"] == "RETURN_AND_REFUND"
    assert case["status"] == "AWAITING_BUYER_SHIP"
    assert case["reasonText"] == "TEST Change of mind"
    assert case["orderId"] == ORDER_ID
    assert case["refundAmount"] == "528687.0000"
    assert case["currency"] == "VND"
    assert len(case["lines"]) == 1
    assert case["lines"][0]["productName"] == "TEST Polo"
    assert case["lines"][0]["variantName"] == "黑色 3XL"
    assert case["lines"][0]["quantity"] == "1.0000"


def test_after_sales_cases_filters(api_client, db_engine, readonly_key):
    _seed_case(db_engine)
    auth = {"Authorization": f"Bearer {readonly_key}"}
    # caseType filter hit
    hit = api_client.get(
        "/v2/after-sales/cases?caseType=RETURN_AND_REFUND", headers=auth
    ).json()
    assert any(item["orderId"] == ORDER_ID for item in hit["items"])
    # caseType filter miss
    miss = api_client.get("/v2/after-sales/cases?caseType=CANCEL", headers=auth).json()
    assert not any(item["orderId"] == ORDER_ID for item in miss["items"])
    # reasonSearch filter
    reason = api_client.get(
        "/v2/after-sales/cases?reasonSearch=TEST%20Change", headers=auth
    ).json()
    assert any(item["orderId"] == ORDER_ID for item in reason["items"])
    # orderIdSearch filter
    order = api_client.get(
        "/v2/after-sales/cases?orderIdSearch=TEST_AFTERSALES", headers=auth
    ).json()
    assert any(item["orderId"] == ORDER_ID for item in order["items"])
    # pagination echo
    paged = api_client.get(
        "/v2/after-sales/cases?limit=1&offset=0", headers=auth
    ).json()
    assert paged["limit"] == 1 and paged["offset"] == 0 and len(paged["items"]) == 1


def test_after_sales_cases_rejects_unknown_case_type(api_client, readonly_key):
    response = api_client.get(
        "/v2/after-sales/cases?caseType=NOT_A_TYPE",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 422


def test_after_sales_statuses(api_client, db_engine, readonly_key):
    _seed_case(db_engine)
    response = api_client.get(
        "/v2/after-sales/statuses",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 200
    statuses = response.json()["statusesByCaseType"]
    assert "AWAITING_BUYER_SHIP" in statuses.get("RETURN_AND_REFUND", [])
