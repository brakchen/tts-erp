"""commerce 契约测试共享夹具与种子助手：pytestmark、TEST_ 行清理与 SPU 种子 — 由 test_commerce.py 无损拆分而来。"""


from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


# ---------------------------------------------------------------------------
# Cleanup helpers
# ---------------------------------------------------------------------------


@pytest.fixture()
def seed_commerce_rows(db_engine):
    """Seed a TEST_ channel_account + products_spu + variants + sales_orders.

    Yields the dict of new ids so tests can address them. Cleanup runs in
    teardown through ``db_engine.begin()`` so it survives the request
    handler's transactional commit.
    """
    ext_acct = "TEST_commerce_acct"
    ext_prod = "TEST_commerce_prod"
    ext_var = "TEST_commerce_var"
    ext_order = "TEST_commerce_order"

    # Wipe any prior leftovers (idempotent across re-runs).
    _wipe(db_engine)

    with db_engine.begin() as sess:
        # pi-lens-ignore: python-sql-injection — literal SQL, only :ext/:acct/:cp/:so bound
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

        # pi-lens-ignore: python-sql-injection — literal SQL, only :acct/:ext bound
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "INSERT INTO commerce.products_spu "
                "(shop_pk, spu_id, title, status) "
                "VALUES (:acct, :ext, 'TEST title', 'active')"
            ),
            {"acct": acct_id, "ext": ext_prod},
        )
        cp_id = sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("SELECT id FROM commerce.products_spu WHERE spu_id = :ext"),
            {"ext": ext_prod},
        ).scalar()

        # pi-lens-ignore: python-sql-injection — literal SQL, only :cp/:ext bound
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "INSERT INTO commerce.products_sku "
                "(spu_pk, sku_id, seller_sku, variant_name) "
                "VALUES (:cp, :ext, 'TEST_SKU', 'TEST variant')"
            ),
            {"cp": cp_id, "ext": ext_var},
        )

        # pi-lens-ignore: python-sql-injection — literal SQL, only :acct/:ext bound
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "INSERT INTO commerce.sales_orders "
                "(shop_pk, order_id, status, currency, "
                " payment_amount, total_amount) "
                "VALUES (:acct, :ext, 'PAID', 'USD', 12.34, 15.00)"
            ),
            {"acct": acct_id, "ext": ext_order},
        )
        order_id = sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text("SELECT id FROM commerce.sales_orders WHERE order_id = :ext"),
            {"ext": ext_order},
        ).scalar()

        # pi-lens-ignore: python-sql-injection — literal SQL, only :so/:cp/:cv bound
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "INSERT INTO commerce.sales_order_lines "
                "(order_pk, external_line_id, spu_pk, "
                " sku_pk, quantity, unit_price) "
                "VALUES (:so, 'TEST_line_1', :cp, :cv, 2, 6.17)"
            ),
            {"so": order_id, "cp": cp_id, "cv": None},
        )

    yield {
        "account_id": acct_id,
        "product_id": cp_id,
        "order_id": order_id,
        "ext_acct": ext_acct,
        "ext_prod": ext_prod,
        "ext_order": ext_order,
    }
    _wipe(db_engine)


def _wipe(db_engine) -> None:
    """Delete TEST_-prefixed rows in FK order (lines → orders → ... → accounts).

    The autouse ``_isolate_state`` in tests/api/conftest.py already
    wipes products_spu / shops by TEST_ external ids;
    this fixture adds the 3 tables the autouse doesn't know about.
    """
    with db_engine.begin() as sess:
        # pi-lens-ignore: python-sql-injection — literal SQL, LIKE prefix is constant
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "DELETE FROM commerce.sales_order_lines "
                "WHERE order_pk IN ("
                "  SELECT id FROM commerce.sales_orders "
                "  WHERE order_id LIKE 'TEST_commerce_%'"
                ")"
            )
        )
        # pi-lens-ignore: python-sql-injection — literal SQL, LIKE prefix is constant
        sess.execute(  # pi-lens-ignore opengrep.sqlalchemy.sql-injection: text() + :param bound-param dict
            text(
                "DELETE FROM commerce.sales_orders "
                "WHERE order_id LIKE 'TEST_commerce_%'"
            )
        )
        # pi-lens-ignore: python-sql-injection — literal SQL, LIKE prefix is constant
        sess.execute(
            text(
                "DELETE FROM commerce.products_sku WHERE sku_id LIKE 'TEST_commerce_%'"
            )
        )


def _seed_spu(db_engine, external_id: str) -> int:
    """Seed a minimal TEST_ shop + SPU; return the SPU id."""
    with db_engine.begin() as sess:
        sess.execute(
            text(
                "INSERT INTO commerce.shops "
                "(platform, shop_id, account_name, status) "
                "VALUES ('tiktok', :ext, 'TEST acct', 'active')"
            ),
            {"ext": external_id},
        )
        acct_id = sess.execute(
            text("SELECT id FROM commerce.shops WHERE shop_id = :ext"),
            {"ext": external_id},
        ).scalar()
        with Session(bind=sess, join_transaction_mode="create_savepoint") as authorization:
            authorize_test_shop(authorization, acct_id, external_id)
            authorization.commit()
        sess.execute(
            text(
                "INSERT INTO commerce.products_spu "
                "(shop_pk, spu_id, title, status) "
                "VALUES (:acct, :ext, 'TEST title', 'active')"
            ),
            {"acct": acct_id, "ext": external_id},
        )
        cp_id = sess.execute(
            text("SELECT id FROM commerce.products_spu WHERE spu_id = :ext"),
            {"ext": external_id},
        ).scalar()
    return cp_id
