"""commerce 契约测试：channel-products 全 SPU 目录的排序、状态过滤 / 排序、总数字段、缺人工成本过滤与 has_orders 过滤 — 由 test_commerce.py 无损拆分而来。"""


from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop

# ---------------------------------------------------------------------------
# GET /v2/commerce/channel-products — sort / order (2026-09-06 all-SPU tab)
# ---------------------------------------------------------------------------


@pytest.fixture()
def seed_spus_with_times(db_engine):
    """Three TEST_ SPUs under one shop with distinct source times + costs.

    The all-SPU catalogue needs clickable sorting on created / updated
    / unit_cost; this fixture pins deterministic values so the response
    order is assertable without touching other shops' rows.
    """
    ext_acct = "TEST_MCSORT_acct"
    with db_engine.begin() as sess:
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "INSERT INTO commerce.shops "
                "(platform, shop_id, account_name, status) "
                "VALUES ('tiktok', :ext, 'TEST acct', 'active')"
            ),
            {"ext": ext_acct},
        )
        acct_id = sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("SELECT id FROM commerce.shops WHERE shop_id = :ext"),
            {"ext": ext_acct},
        ).scalar()
        with Session(bind=sess, join_transaction_mode="create_savepoint") as authorization:
            authorize_test_shop(authorization, acct_id, ext_acct)
            authorization.commit()
        spu_ids = {}
        # spu_a: oldest created, mid updated, highest cost
        # spu_b: mid created, newest updated, lowest cost
        # spu_c: newest created, oldest updated, mid cost (no manual cost row)
        for ext, title, created, updated in (
            (
                "TEST_MCSORT_a",
                "A title",
                "2026-01-01T00:00:00+00:00",
                "2026-06-01T00:00:00+00:00",
            ),
            (
                "TEST_MCSORT_b",
                "B title",
                "2026-02-01T00:00:00+00:00",
                "2026-09-01T00:00:00+00:00",
            ),
            (
                "TEST_MCSORT_c",
                "C title",
                "2026-03-01T00:00:00+00:00",
                "2026-03-01T00:00:00+00:00",
            ),
        ):
            sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
                text(
                    "INSERT INTO commerce.products_spu "
                    "(shop_pk, spu_id, title, status, "
                    " source_created_at, source_updated_at) "
                    "VALUES (:acct, :ext, :title, 'active', :created, :updated)"
                ),
                {
                    "acct": acct_id,
                    "ext": ext,
                    "title": title,
                    "created": created,
                    "updated": updated,
                },
            )
            pk = sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
                text("SELECT id FROM commerce.products_spu WHERE spu_id = :ext"),
                {"ext": ext},
            ).scalar()
            spu_ids[ext] = pk
        # Costs: A=30 (highest), B=10 (lowest), C none.
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "INSERT INTO procurement.manual_product_costs "
                "(spu_pk, unit_cost, currency, valid_from, valid_to) "
                "VALUES (:a, 30.0, 'CNY', now(), NULL), "
                "       (:b, 10.0, 'CNY', now(), NULL)"
            ),
            {"a": spu_ids["TEST_MCSORT_a"], "b": spu_ids["TEST_MCSORT_b"]},
        )

    yield {"acct_id": acct_id, "spu_ids": spu_ids}

    with db_engine.begin() as sess:
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "DELETE FROM procurement.manual_product_costs "
                "WHERE spu_pk IN ("
                "  SELECT id FROM commerce.products_spu "
                "  WHERE shop_pk = :acct)"
            ),
            {"acct": acct_id},
        )
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("DELETE FROM commerce.products_spu WHERE shop_pk = :acct"),
            {"acct": acct_id},
        )
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("DELETE FROM commerce.shops WHERE id = :acct"),
            {"acct": acct_id},
        )


def _sort_products(api_client, readonly_key, acct_id, **query):
    qs = "&".join(f"{k}={v}" for k, v in query.items())
    url = f"/v2/commerce/channel-products?limit=50&shop_pk={acct_id}"
    if qs:
        url += "&" + qs
    r = api_client.get(url, headers={"Authorization": f"Bearer {readonly_key}"})
    assert r.status_code == 200, r.text
    return [row["spu_id"] for row in r.json()]


def test_channel_products_sort_created_at_desc(
    api_client, readonly_key, seed_spus_with_times
):
    """sort=created_at&order=desc → newest source_created_at first (c,b,a)."""
    acct = seed_spus_with_times["acct_id"]
    assert _sort_products(
        api_client, readonly_key, acct, sort="created_at", order="desc"
    ) == ["TEST_MCSORT_c", "TEST_MCSORT_b", "TEST_MCSORT_a"]


def test_channel_products_sort_created_at_asc(
    api_client, readonly_key, seed_spus_with_times
):
    acct = seed_spus_with_times["acct_id"]
    assert _sort_products(
        api_client, readonly_key, acct, sort="created_at", order="asc"
    ) == ["TEST_MCSORT_a", "TEST_MCSORT_b", "TEST_MCSORT_c"]


def test_channel_products_sort_updated_at_desc(
    api_client, readonly_key, seed_spus_with_times
):
    """sort=updated_at&order=desc → newest source_updated_at first (b,a,c)."""
    acct = seed_spus_with_times["acct_id"]
    assert _sort_products(
        api_client, readonly_key, acct, sort="updated_at", order="desc"
    ) == ["TEST_MCSORT_b", "TEST_MCSORT_a", "TEST_MCSORT_c"]


def test_channel_products_sort_unit_cost_desc(
    api_client, readonly_key, seed_spus_with_times
):
    """sort=unit_cost&order=desc → highest cost first; cost-less SPU last.

    NULL manual costs sort to the tail on both directions.
    """
    acct = seed_spus_with_times["acct_id"]
    assert _sort_products(
        api_client, readonly_key, acct, sort="unit_cost", order="desc"
    ) == ["TEST_MCSORT_a", "TEST_MCSORT_b", "TEST_MCSORT_c"]


def test_channel_products_sort_unit_cost_asc(
    api_client, readonly_key, seed_spus_with_times
):
    acct = seed_spus_with_times["acct_id"]
    assert _sort_products(
        api_client, readonly_key, acct, sort="unit_cost", order="asc"
    ) == ["TEST_MCSORT_b", "TEST_MCSORT_a", "TEST_MCSORT_c"]


def test_channel_products_sort_rejects_unknown_field(
    api_client, readonly_key, seed_spus_with_times
):
    """Unknown sort keys must 422 (FastAPI Literal validation), not pass through."""
    acct = seed_spus_with_times["acct_id"]
    qs = "sort=banana&order=desc"
    r = api_client.get(
        f"/v2/commerce/channel-products?limit=50&shop_pk={acct}&{qs}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 422, r.text


# ---------------------------------------------------------------------------
# Status: Chinese labels / filter / sort (2026-09-06 all-SPU catalogue)
# ---------------------------------------------------------------------------

_STATUS_SPUS = {
    "TEST_MCST_activate": ("商家产品", "ACTIVATE"),
    "TEST_MCST_deleted": ("删除产品", "DELETED"),
    "TEST_MCST_seller": ("停售产品", "SELLER_DEACTIVATED"),
}


@pytest.fixture()
def seed_spus_statuses(db_engine):
    """Three TEST_ SPUs under one shop, one per upstream status value."""
    ext_acct = "TEST_MCST_acct"
    with db_engine.begin() as sess:
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "INSERT INTO commerce.shops "
                "(platform, shop_id, account_name, status) "
                "VALUES ('tiktok', :ext, 'TEST acct', 'active')"
            ),
            {"ext": ext_acct},
        )
        acct_id = sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("SELECT id FROM commerce.shops WHERE shop_id = :ext"),
            {"ext": ext_acct},
        ).scalar()
        with Session(bind=sess, join_transaction_mode="create_savepoint") as authorization:
            authorize_test_shop(authorization, acct_id, ext_acct)
            authorization.commit()
        spu_ids = {}
        for ext, (title, status) in _STATUS_SPUS.items():
            sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
                text(
                    "INSERT INTO commerce.products_spu "
                    "(shop_pk, spu_id, title, status, "
                    " source_created_at, source_updated_at) "
                    "VALUES (:acct, :ext, :title, :status, now(), now())"
                ),
                {"acct": acct_id, "ext": ext, "title": title, "status": status},
            )
            pk = sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
                text("SELECT id FROM commerce.products_spu WHERE spu_id = :ext"),
                {"ext": ext},
            ).scalar()
            spu_ids[ext] = pk

    yield {"acct_id": acct_id, "spu_ids": spu_ids}

    with db_engine.begin() as sess:
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("DELETE FROM commerce.products_spu WHERE shop_pk = :acct"),
            {"acct": acct_id},
        )
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("DELETE FROM commerce.shops WHERE id = :acct"),
            {"acct": acct_id},
        )


def _products_for_status(api_client, readonly_key, acct_id, **query):
    qs = "&".join(f"{k}={v}" for k, v in query.items())
    url = f"/v2/commerce/channel-products?limit=50&shop_pk={acct_id}"
    if qs:
        url += "&" + qs
    r = api_client.get(url, headers={"Authorization": f"Bearer {readonly_key}"})
    assert r.status_code == 200, r.text
    return [row["spu_id"] for row in r.json()]


def test_channel_products_filter_by_status(
    api_client, readonly_key, seed_spus_statuses
):
    """?status=DELETED returns only DELETED rows (raw upstream code filter)."""
    acct = seed_spus_statuses["acct_id"]
    got = _products_for_status(api_client, readonly_key, acct, status="DELETED")
    assert got == ["TEST_MCST_deleted"], f"expected only DELETED row, got {got}"


def test_channel_products_filter_by_status_all_statuses_present(
    api_client, readonly_key, seed_spus_statuses
):
    """Without ?status= all three statuses come back."""
    acct = seed_spus_statuses["acct_id"]
    got = _products_for_status(api_client, readonly_key, acct)
    assert set(got) == set(_STATUS_SPUS.keys())


def test_channel_products_sort_status_asc(api_client, readonly_key, seed_spus_statuses):
    """sort=status&order=asc → 商家(ACTIVATE) first, then 下架(DELETED),
    then 停售(SELLER_DEACTIVATED) — the fixed weight order."""
    acct = seed_spus_statuses["acct_id"]
    got = _products_for_status(
        api_client, readonly_key, acct, sort="status", order="asc"
    )
    assert got == ["TEST_MCST_activate", "TEST_MCST_deleted", "TEST_MCST_seller"], got


def test_channel_products_sort_status_desc(
    api_client, readonly_key, seed_spus_statuses
):
    acct = seed_spus_statuses["acct_id"]
    got = _products_for_status(
        api_client, readonly_key, acct, sort="status", order="desc"
    )
    assert got == ["TEST_MCST_seller", "TEST_MCST_deleted", "TEST_MCST_activate"], got


def test_channel_products_exposes_total_count_header(
    api_client, readonly_key, seed_spus_with_times
):
    """channel-products returns X-Total-Count matching the filtered set.

    2026-09-06 pager: the bare-array body is a stable external contract,
    so the matching row count travels in a header instead. With a status
    filter applied the header reflects the FILTERED total, not the whole
    table.
    """
    acct = seed_spus_with_times["acct_id"]
    r = api_client.get(
        f"/v2/commerce/channel-products?limit=2&shop_pk={acct}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    assert "X-Total-Count" in r.headers, "X-Total-Count header missing"
    # The fixture seeds 3 TEST_ SPUs under this shop.
    assert r.headers["X-Total-Count"] == "3", r.headers["X-Total-Count"]
    # limit=2 paged the body but the header still counts all 3.
    assert len(r.json()) == 2

    # Offset paging: skipping 2 leaves 1 row.
    r2 = api_client.get(
        f"/v2/commerce/channel-products?limit=2&offset=2&shop_pk={acct}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r2.status_code == 200
    assert len(r2.json()) == 1
    assert r2.headers["X-Total-Count"] == "3"


def test_channel_products_filter_missing_manual_cost_on_server(
    api_client, readonly_key, seed_spus_with_times
):
    """missing_manual_cost=true is applied before count and pagination.

    The fixture has current manual-cost rows for A/B and no row for C. The
    response therefore proves the workbench filter is database-backed rather
    than a client-side pass over one page of results.
    """
    acct = seed_spus_with_times["acct_id"]
    r = api_client.get(
        f"/v2/commerce/channel-products?limit=1&shop_pk={acct}"
        "&missing_manual_cost=true",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert r.status_code == 200, r.text
    assert [row["spu_id"] for row in r.json()] == ["TEST_MCSORT_c"]
    assert r.headers["X-Total-Count"] == "1"


# ---------------------------------------------------------------------------
# has_orders filter (2026-09-06 "仅看有单" catalogue toggle)
# ---------------------------------------------------------------------------


@pytest.fixture()
def seed_spu_one_ordered(db_engine):
    """Two TEST_ SPUs under one shop; only ONE appears on an order line."""
    ext_acct = "TEST_MCHO_acct"
    ext_sold = "TEST_MCHO_sold"
    ext_never = "TEST_MCHO_never"
    with db_engine.begin() as sess:
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "INSERT INTO commerce.shops "
                "(platform, shop_id, account_name, status) "
                "VALUES ('tiktok', :ext, 'TEST acct', 'active')"
            ),
            {"ext": ext_acct},
        )
        acct_id = sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("SELECT id FROM commerce.shops WHERE shop_id = :ext"),
            {"ext": ext_acct},
        ).scalar()
        with Session(bind=sess, join_transaction_mode="create_savepoint") as authorization:
            authorize_test_shop(authorization, acct_id, ext_acct)
            authorization.commit()
        for ext in (ext_sold, ext_never):
            sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
                text(
                    "INSERT INTO commerce.products_spu "
                    "(shop_pk, spu_id, title, status) "
                    "VALUES (:acct, :ext, 'T', 'ACTIVATE')"
                ),
                {"acct": acct_id, "ext": ext},
            )
        sold_pk = sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("SELECT id FROM commerce.products_spu WHERE spu_id = :ext"),
            {"ext": ext_sold},
        ).scalar()
        order_id = sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "INSERT INTO commerce.sales_orders "
                "(shop_pk, order_id, status, currency, payment_amount) "
                "VALUES (:acct, :ext, 'PAID', 'USD', 5.00) RETURNING id"
            ),
            {"acct": acct_id, "ext": "TEST_MCHO_order"},
        ).scalar()
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "INSERT INTO commerce.sales_order_lines "
                "(order_pk, external_line_id, spu_pk, quantity) "
                "VALUES (:o, 'L1', :spu, 1)"
            ),
            {"o": order_id, "spu": sold_pk},
        )

    yield {"acct_id": acct_id, "sold": ext_sold, "never": ext_never}

    with db_engine.begin() as sess:
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "DELETE FROM commerce.sales_order_lines WHERE order_pk IN "
                "(SELECT id FROM commerce.sales_orders WHERE order_id = 'TEST_MCHO_order')"
            )
        )
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("DELETE FROM commerce.sales_orders WHERE order_id = 'TEST_MCHO_order'")
        )
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("DELETE FROM commerce.products_spu WHERE shop_pk = :acct"),
            {"acct": acct_id},
        )
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("DELETE FROM commerce.shops WHERE id = :acct"),
            {"acct": acct_id},
        )


def test_channel_products_has_orders_true_only_sold(
    api_client, readonly_key, seed_spu_one_ordered
):
    acct = seed_spu_one_ordered["acct_id"]
    got = _sort_products(api_client, readonly_key, acct, has_orders="true")
    assert got == [seed_spu_one_ordered["sold"]], got


def test_channel_products_has_orders_default_returns_all(
    api_client, readonly_key, seed_spu_one_ordered
):
    acct = seed_spu_one_ordered["acct_id"]
    got = _sort_products(api_client, readonly_key, acct)
    assert set(got) == {
        seed_spu_one_ordered["sold"],
        seed_spu_one_ordered["never"],
    }
