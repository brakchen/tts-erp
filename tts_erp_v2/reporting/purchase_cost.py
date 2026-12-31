"""Resolve the single effective purchase price for each TikTok SPU.

``procurement.manual_product_costs`` owns the price: the open entry
(``valid_to IS NULL``) is authoritative for its SPU, and a SPU without one has
no effective purchase price. Callers fall back to
``DEFAULT_PURCHASE_UNIT_COST_CNY``. Retained ``miaoshou.purchase_prices`` rows
are history only and never read for pricing.

Two named reads are kept on purpose, and they disagree: ``open_row_prices_query``
takes the open entry whatever its currency or amount, ``cny_positive_prices_query``
takes it only when it is positive CNY. ``purchase_price_on`` renders the same two
filters as a join predicate for callers that join the cost row themselves.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

DEFAULT_PURCHASE_UNIT_COST_CNY = Decimal(40)

PURCHASE_PRICE_JOINS = (
    "LEFT JOIN procurement.manual_product_costs m "
    "  ON m.spu_pk = cp.id AND m.valid_to IS NULL "
)
PURCHASE_PRICE_AMOUNT = "m.unit_cost"
PURCHASE_PRICE_CURRENCY = "m.currency"


def purchase_price_on(spu_pk_expr: str, *, cny_positive: bool) -> str:
    """The predicate that matches ``m`` to one SPU's effective purchase price.

    ``cny_positive=True`` renders the ``cny_positive_prices_query`` filter, otherwise
    the ``open_row_prices_query`` one. Callers put it in a LEFT JOIN's ``ON`` clause,
    where an unmatched cost row drops out without dropping the joined fact row.
    """
    predicate = f"m.spu_pk = {spu_pk_expr} AND m.valid_to IS NULL"
    if cny_positive:
        predicate += " AND m.currency = 'CNY' AND m.unit_cost > 0"
    return predicate


@dataclass(frozen=True)
class PurchasePrice:
    unit_cost: Decimal
    currency: str
    record_id: int | None


_SQL_OPEN_ROW_PRICES = text(
    "SELECT m.spu_pk, m.id AS record_id, m.unit_cost, m.currency "
    "FROM procurement.manual_product_costs m "
    "WHERE m.valid_to IS NULL AND m.spu_pk = ANY(CAST(:spu_pks AS bigint[]))"
)

_SQL_CNY_POSITIVE_PRICES = text(
    "SELECT spu_pk, unit_cost, currency, id AS record_id "
    "FROM procurement.manual_product_costs WHERE valid_to IS NULL "
    "AND currency = 'CNY' AND unit_cost > 0 AND spu_pk = ANY(CAST(:spu_pks AS bigint[]))"
)


def open_row_prices_query(spu_pks: list[int]) -> tuple[TextClause, dict[str, Any]]:
    """The open manual-cost row of each SPU, whatever its currency or amount."""
    return _SQL_OPEN_ROW_PRICES, {"spu_pks": spu_pks}


def cny_positive_prices_query(spu_pks: list[int]) -> tuple[TextClause, dict[str, Any]]:
    """The open manual-cost row of each SPU, keeping positive CNY rows only."""
    return _SQL_CNY_POSITIVE_PRICES, {"spu_pks": spu_pks}


def effective_purchase_prices_query(spu_pks: list[int]) -> tuple[TextClause, dict[str, Any]]:
    """Legacy name of ``open_row_prices_query``, kept for existing callers."""
    return open_row_prices_query(spu_pks)


def purchase_prices_from_rows(
    rows: Iterable[Mapping[str, Any]],
) -> dict[int, PurchasePrice]:
    """Materialize the same prices for standalone and batched reads."""
    return {
        int(row["spu_pk"]): PurchasePrice(
            unit_cost=Decimal(row["unit_cost"]),
            currency=row["currency"],
            record_id=row["record_id"],
        )
        for row in rows
    }


def load_effective_purchase_prices(
    session: Session,
    spu_pks: list[int],
) -> dict[int, PurchasePrice]:
    """One price owner for catalogue, editing and import previews."""
    if not spu_pks:
        return {}
    statement, params = open_row_prices_query(spu_pks)
    return purchase_prices_from_rows(session.execute(statement, params).mappings())


__all__ = [
    "DEFAULT_PURCHASE_UNIT_COST_CNY",
    "PURCHASE_PRICE_AMOUNT",
    "PURCHASE_PRICE_CURRENCY",
    "PURCHASE_PRICE_JOINS",
    "PurchasePrice",
    "cny_positive_prices_query",
    "effective_purchase_prices_query",
    "load_effective_purchase_prices",
    "open_row_prices_query",
    "purchase_price_on",
    "purchase_prices_from_rows",
]
