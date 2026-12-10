"""Resolve reporting product identity for order lines within one shop."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.sql.elements import TextClause

# A line may arrive before its product is synced. Resolve the stored SKU or
# product snapshot on read, with the owning shop as part of each product match.
SHOP_PRODUCT_JOINS = """
LEFT JOIN commerce.products_sku sku ON sku.id = l.sku_pk
LEFT JOIN commerce.products_spu product ON product.shop_pk = :resolved_shop_pk
    AND product.id = coalesce(sku.spu_pk, l.spu_pk)
LEFT JOIN commerce.products_spu snapshot ON snapshot.shop_pk = :resolved_shop_pk
    AND snapshot.spu_id = l.external_product_id_snapshot
    AND sku.spu_pk IS NULL AND l.spu_pk IS NULL
"""
SHOP_PRODUCT_PK = "coalesce(product.id, snapshot.id)"


def with_resolved_shop_lines(statement: TextClause) -> TextClause:
    """Apply the cockpit's line identity to existing SPU fact queries."""
    sql = statement.text.strip().replace("commerce.sales_order_lines", "resolved_lines")
    following = ", " + sql.removeprefix("WITH ") if sql.startswith("WITH ") else sql
    return text(f"""
        WITH resolved_lines AS NOT MATERIALIZED (
            SELECT l.id, l.order_pk, l.quantity, l.unit_price, {SHOP_PRODUCT_PK} AS spu_pk
            FROM commerce.sales_orders shop_order
            JOIN commerce.sales_order_lines l ON l.order_pk = shop_order.id
            {SHOP_PRODUCT_JOINS}
            WHERE shop_order.shop_pk = :resolved_shop_pk
        )
        {following}
    """)
