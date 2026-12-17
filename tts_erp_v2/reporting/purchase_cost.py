"""Resolve the single effective purchase price for each TikTok SPU.

``procurement.manual_product_costs`` owns the price: the open entry
(``valid_to IS NULL``) is authoritative for its SPU, and a SPU without one has
no effective purchase price. Callers fall back to
``DEFAULT_PURCHASE_UNIT_COST_CNY``. Retained ``miaoshou.purchase_prices`` rows
are history only and never read for pricing.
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


@dataclass(frozen=True)
class PurchasePrice:
    unit_cost: Decimal
    currency: str
    record_id: int | None


_SQL_EFFECTIVE_PURCHASE_PRICES = text(
    "SELECT m.spu_pk, m.id AS record_id, m.unit_cost, m.currency "
    "FROM procurement.manual_product_costs m "
    "WHERE m.valid_to IS NULL AND m.spu_pk = ANY(CAST(:spu_pks AS bigint[]))"
)


def effective_purchase_prices_query(
    spu_pks: list[int], *, manual_only: bool = False,
) -> tuple[TextClause, dict[str, Any]]:
    """Expose the source-owned query for same-snapshot batched reads.

    ``manual_only`` keeps the CNY/positive filter for callers that request CNY
    manual costs only. Both branches read the same manual-cost rows.
    """
    if manual_only:
        return text(
            "SELECT spu_pk, unit_cost, currency, id AS record_id "
            "FROM procurement.manual_product_costs WHERE valid_to IS NULL "
            "AND currency = 'CNY' AND unit_cost > 0 AND spu_pk = ANY(CAST(:spu_pks AS bigint[]))"
        ), {"spu_pks": spu_pks}
    return _SQL_EFFECTIVE_PURCHASE_PRICES, {"spu_pks": spu_pks}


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
    statement, params = effective_purchase_prices_query(spu_pks)
    return purchase_prices_from_rows(session.execute(statement, params).mappings())


__all__ = [
    "DEFAULT_PURCHASE_UNIT_COST_CNY",
    "PURCHASE_PRICE_AMOUNT",
    "PURCHASE_PRICE_CURRENCY",
    "PURCHASE_PRICE_JOINS",
    "PurchasePrice",
    "effective_purchase_prices_query",
    "load_effective_purchase_prices",
    "purchase_prices_from_rows",
]
