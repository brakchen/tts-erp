"""Quantity-weighted CNY price statistics for the SPU price panels.

The module reads the immutable TikTok line-price observations written by
``tts_erp_v2.jobs.tiktok.order_prices`` plus the current ROI effective-cost map
resolved by ``_context._resolve_costs_batch``, and produces the
``purchase`` / ``originalSale`` / ``paid`` mean+median metrics and the
population coverage counters shared by ``/v2/pages/spu-roi`` and
``/v2/pages/focused-spus``.

Approved contract: ``docs/design/spu-price-statistics.md`` (measurement) and
``docs/business/spu-profitability.md`` (business rubric).  Arithmetic is
delegated to the approved pure-Decimal kernel
``_price_math.summarize_weighted_prices``; this module only owns eligibility,
coverage classification, the per-observation FX conversion and metric assembly.
Refund facts are never joined here, so a later refund or full loss cannot erase
a historical paid price observation.
"""


from __future__ import annotations


from ._aggregation import (
    Any as Any,
    DEFAULT_COST_SOURCE as DEFAULT_COST_SOURCE,
    _MetricAggregate as _MetricAggregate,
    _coverage_from_row as _coverage_from_row,
    _field_metric as _field_metric,
    _purchase_metric as _purchase_metric,
    field as field,
)
from ._metrics import SUPPORTED_PRICE_CURRENCIES, native_to_cny_rates, summarize_price_metric
from ._metrics import (
    DivisionByZero as DivisionByZero,
    InvalidOperation as InvalidOperation,
    Iterator as Iterator,
    MappingProxyType as MappingProxyType,
    Overflow as Overflow,
    PriceFxUnavailable as PriceFxUnavailable,
    ROUND_HALF_EVEN as ROUND_HALF_EVEN,
    UTC as UTC,
    Underflow as Underflow,
    _CONVERSION_EMAX as _CONVERSION_EMAX,
    _CONVERSION_EMIN as _CONVERSION_EMIN,
    _CONVERSION_PRECISION as _CONVERSION_PRECISION,
    _ORIGINAL as _ORIGINAL,
    _PAID as _PAID,
    _cny_unit_price as _cny_unit_price,
    _conversion_context as _conversion_context,
    _cost_basis_fingerprint as _cost_basis_fingerprint,
    contextmanager as contextmanager,
    hashlib as hashlib,
    localcontext as localcontext,
    summarize_weighted_prices as summarize_weighted_prices,
)
from ._models import (
    PriceCoverage,
    PriceCoverageStatus,
    PriceMetric,
    PriceSource,
    PriceStatsBasis,
    PriceStatsOverview,
    PriceStatsRequest,
    SpuPriceStats,
)
from ._models import (
    Decimal as Decimal,
    FxBasis as FxBasis,
    Mapping as Mapping,
    StrEnum as StrEnum,
    annotations as annotations,
    dataclass as dataclass,
    datetime as datetime,
)
from ._queries import read_price_stats
from ._queries import (
    Iterable as Iterable,
    PAID_SALES_ORDER_STATUSES as PAID_SALES_ORDER_STATUSES,
    ReadQuery as ReadQuery,
    Session as Session,
    _read_price_rows as _read_price_rows,
    build_price_stats as build_price_stats,
    price_stats_capability_query as price_stats_capability_query,
    price_stats_query as price_stats_query,
    split_price_rows as split_price_rows,
)
from ._sorting import is_price_sort_field, price_sort_value
from ._sorting import _PRICE_SORT_FIELDS as _PRICE_SORT_FIELDS
from ._sql import (
    _BUCKET_SELECT as _BUCKET_SELECT,
    _COVERAGE_SELECT as _COVERAGE_SELECT,
    _POPULATION_CTE as _POPULATION_CTE,
    _SQL_PRICE_OBSERVATION_TABLE_EXISTS as _SQL_PRICE_OBSERVATION_TABLE_EXISTS,
    _SQL_PRICE_STATS as _SQL_PRICE_STATS,
    text as text,
)


__all__ = [
    "SUPPORTED_PRICE_CURRENCIES",
    "PriceCoverage",
    "PriceCoverageStatus",
    "PriceMetric",
    "PriceSource",
    "PriceStatsBasis",
    "PriceStatsOverview",
    "PriceStatsRequest",
    "SpuPriceStats",
    "is_price_sort_field",
    "native_to_cny_rates",
    "price_sort_value",
    "read_price_stats",
    "summarize_price_metric",
]
