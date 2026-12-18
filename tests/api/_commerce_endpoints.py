"""commerce 契约测试：店铺、渠道账号、订单统计、SPU / SKU、渠道商品、销售订单与订单行只读端点及鉴权 — 由 test_commerce.py 无损拆分而来。"""


from __future__ import annotations

from decimal import Decimal

from sqlalchemy import text

from tests.api._commerce_harness import _seed_spu
from tts_erp_v2.commerce.shop_access import authorized_shop_clause

# ---------------------------------------------------------------------------
# GET /v2/commerce/channel-accounts
# ---------------------------------------------------------------------------


def test_list_shops_with_data(api_client, readonly_key, seed_commerce_rows):
    """Lines 114 / 127: the response body is built by _row_to_channel_account."""
    r = api_client.get(
        "/v2/commerce/channel-accounts?limit=200",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    rows = r.json()
    by_id = {row["id"]: row for row in rows}
    seeded = seed_commerce_rows
    assert seeded["account_id"] in by_id, (
        f"seeded account {seeded['account_id']} missing from response: {by_id!r}"
    )
    row = by_id[seeded["account_id"]]
    assert row["platform"] == "tiktok"
    assert row["shop_id"] == seeded["ext_acct"]
    assert row["status"] == "active"


def test_list_shops_shop_id_is_silently_ignored(
    api_client, readonly_key, seed_commerce_rows
):
    """AGENTS.md §8: ``?shop_id=`` MUST NOT filter — it's a v1 leftover.

    The seeded TEST_ account must still appear when an arbitrary shop_id
    is supplied (otherwise the operator would have to learn which prefix
    works).
    """
    r = api_client.get(
        "/v2/commerce/channel-accounts?shop_id=9999999",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    seeded = seed_commerce_rows
    ids = {row["id"] for row in r.json()}
    assert seeded["account_id"] in ids, (
        "?shop_id= silently filtered — AGENTS §2.4 contract broken"
    )


def test_list_shops_filter_by_platform(api_client, readonly_key, seed_commerce_rows):
    """Happy path of the platform= filter (does match the seeded row)."""
    r = api_client.get(
        "/v2/commerce/channel-accounts?platform=tiktok",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    ids = {row["id"] for row in r.json()}
    assert seed_commerce_rows["account_id"] in ids


def test_list_shops_reports_backend_total(
    api_client, readonly_key, seed_commerce_rows, db_engine
):
    """The dashboard count comes from X-Total-Count, not the current page length."""
    r = api_client.get(
        "/v2/commerce/channel-accounts?platform=tiktok&limit=1",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    with db_engine.connect() as conn:
        expected = conn.execute(
            text(
                "SELECT COUNT(*) FROM commerce.shops WHERE platform = 'tiktok' AND "
                + authorized_shop_clause()
            )
        ).scalar_one()
    assert int(r.headers["X-Total-Count"]) == expected
    assert len(r.json()) == min(expected, 1)


def test_get_channel_account_404(api_client, readonly_key):
    """Line 163: 404 for an unknown id (the .first() returns None branch)."""
    r = api_client.get(
        "/v2/commerce/channel-accounts/999999999",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 404, r.text
    assert "channel account not found" in r.text


def test_get_channel_account_200_with_row(api_client, readonly_key, seed_commerce_rows):
    """Lines 173-176: get by id returns the seeded row."""
    r = api_client.get(
        f"/v2/commerce/channel-accounts/{seed_commerce_rows['account_id']}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == seed_commerce_rows["account_id"]
    assert body["shop_id"] == seed_commerce_rows["ext_acct"]


def test_channel_account_order_stats_unknown_shop_is_404(api_client, readonly_key):
    """An unknown shop cannot expose business statistics."""
    r = api_client.get(
        "/v2/commerce/channel-accounts/999999998/order-stats",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "Shop is not authorized"


def test_channel_account_order_stats_empty(api_client, readonly_key, db_engine):
    """An authorized shop with no orders retains the zero-statistics contract."""
    product_id = _seed_spu(db_engine, "TEST_commerce_empty_stats")
    with db_engine.connect() as conn:
        shop_pk = conn.execute(
            text("SELECT shop_pk FROM commerce.products_spu WHERE id = :id"),
            {"id": product_id},
        ).scalar_one()
    r = api_client.get(
        f"/v2/commerce/channel-accounts/{shop_pk}/order-stats",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shop_pk"] == shop_pk
    assert body["distinct_orders"] == 0
    # SUM of empty set → COALESCE → 0.0, serialized as Decimal str.
    assert body["total_payment_amount"] in ("0", "0.0000", "0.0")


def test_channel_account_order_stats_with_data(
    api_client, readonly_key, seed_commerce_rows
):
    """Lines 299-300: account with 1 order → {1, sum of payment_amount}.

    Regression guard for the COALESCE(SUM(...), 0) — when orders exist
    the value must be the numeric SUM, not 0 or NULL.
    """
    r = api_client.get(
        f"/v2/commerce/channel-accounts/{seed_commerce_rows['account_id']}/order-stats",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["distinct_orders"] == 1
    # payment_amount was inserted as 12.34 → numeric(20,4) → "12.3400".
    assert float(body["total_payment_amount"]) == 12.34


# ---------------------------------------------------------------------------
# GET /v2/commerce/channel-products
# ---------------------------------------------------------------------------


def test_list_products_spu_with_data(api_client, readonly_key, seed_commerce_rows):
    """Lines 187-197: response body built by _row_to_channel_product."""
    r = api_client.get(
        f"/v2/commerce/channel-products?shop_pk={seed_commerce_rows['account_id']}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    by_id = {row["id"]: row for row in r.json()}
    seeded = seed_commerce_rows
    assert seeded["product_id"] in by_id
    row = by_id[seeded["product_id"]]
    assert row["shop_pk"] == seeded["account_id"]
    assert row["spu_id"] == seeded["ext_prod"]
    assert row["title"] == "TEST title"
    assert row["status"] == "active"


def test_list_products_spu_search_is_backend_scoped(
    api_client, readonly_key, seed_commerce_rows
):
    """q filters the full result set before total counting and pagination."""
    base = (
        "/v2/commerce/channel-products"
        f"?shop_pk={seed_commerce_rows['account_id']}&limit=1"
    )
    headers = {"Authorization": f"Bearer {readonly_key}"}

    by_title = api_client.get(f"{base}&q=title", headers=headers)
    assert by_title.status_code == 200, by_title.text
    assert int(by_title.headers["X-Total-Count"]) == 1
    assert [row["spu_id"] for row in by_title.json()] == [
        seed_commerce_rows["ext_prod"]
    ]

    missing = api_client.get(f"{base}&q=TEST_no_such_product", headers=headers)
    assert missing.status_code == 200, missing.text
    assert missing.headers["X-Total-Count"] == "0"
    assert missing.json() == []


def test_list_products_spu_filter_by_account(
    api_client, readonly_key, seed_commerce_rows
):
    """shop_pk= filter must scope to the seeded account."""
    r = api_client.get(
        f"/v2/commerce/channel-products?shop_pk={seed_commerce_rows['account_id']}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    rows = r.json()
    assert all(row["shop_pk"] == seed_commerce_rows["account_id"] for row in rows)
    assert seed_commerce_rows["product_id"] in [row["id"] for row in rows]


def test_list_products_spu_shop_id_is_silently_ignored(
    api_client, readonly_key, seed_commerce_rows
):
    """AGENTS.md §8: ``?shop_id=`` MUST NOT filter on /channel-products either.

    We pass an unscoped shop_id and verify the seeded product_id still
    appears in the response — proving shop_id is silently dropped. The
    unfiltered list may include production rows; the assertion is on
    membership, not exhaustiveness.
    """
    r = api_client.get(
        f"/v2/commerce/channel-products"
        f"?shop_pk={seed_commerce_rows['account_id']}&shop_id=9999999",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    # shop_pk filter still applied (shop_id silently dropped).
    rows = r.json()
    assert all(row["shop_pk"] == seed_commerce_rows["account_id"] for row in rows)
    assert seed_commerce_rows["product_id"] in [row["id"] for row in rows]


def test_get_channel_product_404(api_client, readonly_key):
    """Line 207: 404 path when .first() returns None."""
    r = api_client.get(
        "/v2/commerce/channel-products/999999999",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 404, r.text
    assert "channel product not found" in r.text


def test_get_channel_product_200(api_client, readonly_key, seed_commerce_rows):
    """Lines 205-208: get by id returns the seeded row."""
    r = api_client.get(
        f"/v2/commerce/channel-products/{seed_commerce_rows['product_id']}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == seed_commerce_rows["product_id"]
    assert body["spu_id"] == seed_commerce_rows["ext_prod"]


def test_list_products_sku_with_data(api_client, readonly_key, seed_commerce_rows):
    """Lines 219-220: variants endpoint body."""
    r = api_client.get(
        f"/v2/commerce/channel-products/{seed_commerce_rows['product_id']}/variants",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    rows = r.json()
    assert len(rows) >= 1
    row = rows[0]
    assert row["spu_pk"] == seed_commerce_rows["product_id"]
    assert row["sku_id"] == "TEST_commerce_var"
    assert row["seller_sku"] == "TEST_SKU"
    assert row["variant_name"] == "TEST variant"


def test_list_products_sku_empty(api_client, readonly_key):
    """Empty result for an unused product id (lines 219-220 with [] list)."""
    r = api_client.get(
        "/v2/commerce/channel-products/999999999/variants",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    assert r.json() == []


# ---------------------------------------------------------------------------
# GET /v2/commerce/sales-orders
# ---------------------------------------------------------------------------


def test_list_sales_orders_with_data(api_client, readonly_key, seed_commerce_rows):
    """Lines 258-261: response body built by _row_to_sales_order.

    Scoped by shop_pk so the seeded TEST_ row is the only
    match — production rows outnumber the default limit and would push
    a NULL-order_modify_time seed below the cut.
    """
    r = api_client.get(
        f"/v2/commerce/sales-orders?shop_pk={seed_commerce_rows['account_id']}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    by_id = {row["id"]: row for row in r.json()}
    seeded = seed_commerce_rows
    assert seeded["order_id"] in by_id
    row = by_id[seeded["order_id"]]
    assert row["shop_pk"] == seeded["account_id"]
    assert row["order_id"] == seeded["ext_order"]
    assert row["status"] == "PAID"
    assert row["currency"] == "USD"
    # Decimal serialization keeps the column scale.
    assert float(row["payment_amount"]) == 12.34
    assert float(row["total_amount"]) == 15.00


def test_list_sales_orders_filter_by_status(
    api_client, readonly_key, seed_commerce_rows
):
    """status= filter scopes correctly to the seeded PAID row.

    The seed is the only row for the test account, so any filter
    narrower than that returns either the row or [] — both demonstrate
    that the WHERE clause plumbed through. We scope by shop_pk
    first to make the membership check deterministic.
    """
    r = api_client.get(
        f"/v2/commerce/sales-orders"
        f"?shop_pk={seed_commerce_rows['account_id']}&status=PAID",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    ids = {row["id"] for row in r.json()}
    assert seed_commerce_rows["order_id"] in ids


def test_list_sales_orders_shop_id_is_silently_ignored(
    api_client, readonly_key, seed_commerce_rows
):
    """AGENTS.md §8: ``?shop_id=`` MUST NOT filter on /sales-orders either.

    Pass shop_pk so the membership assertion is deterministic,
    then add a bogus shop_id and confirm it does NOT narrow the scope.
    """
    r = api_client.get(
        f"/v2/commerce/sales-orders"
        f"?shop_pk={seed_commerce_rows['account_id']}&shop_id=9999999",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    rows = r.json()
    # shop_pk filter still applied.
    assert all(row["shop_pk"] == seed_commerce_rows["account_id"] for row in rows)
    assert seed_commerce_rows["order_id"] in [row["id"] for row in rows]


def test_get_sales_order_404(api_client, readonly_key):
    """Line 261: 404 path."""
    r = api_client.get(
        "/v2/commerce/sales-orders/999999999",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 404, r.text
    assert "sales order not found" in r.text


def test_get_sales_order_200(api_client, readonly_key, seed_commerce_rows):
    """Lines 258-261: get by id returns the seeded row."""
    r = api_client.get(
        f"/v2/commerce/sales-orders/{seed_commerce_rows['order_id']}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == seed_commerce_rows["order_id"]
    assert body["order_id"] == seed_commerce_rows["ext_order"]
    assert float(body["payment_amount"]) == 12.34


def test_list_sales_order_lines_with_data(api_client, readonly_key, seed_commerce_rows):
    """Lines 272-273: response body built by SalesOrderLineOut."""
    r = api_client.get(
        f"/v2/commerce/sales-orders/{seed_commerce_rows['order_id']}/lines",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    rows = r.json()
    assert len(rows) >= 1
    row = rows[0]
    assert row["order_pk"] == seed_commerce_rows["order_id"]
    assert row["external_line_id"] == "TEST_line_1"
    assert row["spu_pk"] == seed_commerce_rows["product_id"]
    assert float(row["quantity"]) == 2
    assert float(row["unit_price"]) == 6.17


def test_list_sales_order_lines_empty(api_client, readonly_key):
    """Empty result for an unused order id (lines 272-273 with [] list)."""
    r = api_client.get(
        "/v2/commerce/sales-orders/999999999/lines",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    assert r.json() == []


# ---------------------------------------------------------------------------
# Auth gating (smoke)
# ---------------------------------------------------------------------------


def test_shops_anonymous_is_401(api_client):
    """Smoke: any /v2/commerce/* requires readonly+."""
    r = api_client.get("/v2/commerce/channel-accounts")
    assert r.status_code == 401


# 2026-09-06 all-SPU tab: channel-products carries current cost + mirror
# ---------------------------------------------------------------------------


def test_list_products_spu_includes_cost_and_image_fields(
    api_client, readonly_key, db_engine
):
    """List and detail expose the same effective purchase price + mirror URL.

    The 全部 SPU tab needs per-SPU status / current cost / currency and a
    renderable image. Back-compat: the legacy fields stay; the new ones
    are null when absent.
    """
    cp_id = _seed_spu(db_engine, "TEST_commerce_costfield")
    # Seed an effective manual cost for that SPU.
    with db_engine.begin() as sess:
        sess.execute(
            text(
                "INSERT INTO procurement.manual_product_costs "
                "(spu_pk, unit_cost, currency, valid_from, valid_to) "
                "VALUES (:cp, '12.50', 'CNY', now(), NULL)"
            ),
            {"cp": cp_id},
        )

    r = api_client.get(
        "/v2/commerce/channel-products?limit=500",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    row = next((x for x in r.json() if x["id"] == cp_id), None)
    assert row is not None, f"seeded SPU missing: {r.text[:300]}"
    assert Decimal(row["unit_cost"]) == Decimal("12.50")
    assert row["currency"] == "CNY"
    assert row["cost_method"] == "PURCHASE_PRICE"
    assert "image_url" in row and "main_image_url" in row

    detail = api_client.get(
        f"/v2/commerce/channel-products/{cp_id}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert detail.status_code == 200, detail.text
    for field in ("unit_cost", "currency", "cost_method"):
        assert detail.json()[field] == row[field]
