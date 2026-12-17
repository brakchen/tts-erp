"""价格面板排序标识与排序值提取。"""


from __future__ import annotations


from collections.abc import Mapping
from decimal import (
    Decimal,
)
from types import MappingProxyType




from ._models import PriceStatsOverview


# ─── independent price sort identifiers (§4.4) ───────────────────────

_PRICE_SORT_FIELDS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "purchasePriceMean": ("purchase", "mean_cny"),
        "purchasePriceMedian": ("purchase", "median_cny"),
        "originalSalePriceMean": ("original_sale", "mean_cny"),
        "originalSalePriceMedian": ("original_sale", "median_cny"),
        "paidPriceMean": ("paid", "mean_cny"),
        "paidPriceMedian": ("paid", "median_cny"),
    }
)


def is_price_sort_field(sort_field: str) -> bool:
    return sort_field in _PRICE_SORT_FIELDS


def price_sort_value(
    overview: PriceStatsOverview | None, sort_field: str, spu_pk: int
) -> Decimal | None:
    """Return the sort key for one price column (``None`` sorts last)."""
    if overview is None:
        return None
    stats = overview.by_spu.get(spu_pk)
    if stats is None:
        return None
    metric_name, attribute = _PRICE_SORT_FIELDS[sort_field]
    return getattr(getattr(stats, metric_name), attribute)
