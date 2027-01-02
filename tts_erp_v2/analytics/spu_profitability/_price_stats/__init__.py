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

from tts_erp_v2.analytics.spu_profitability._types import (
    DEFAULT_COST_SOURCE as DEFAULT_COST_SOURCE,
)

from ._aggregation import Any as Any
from ._aggregation import _coverage_from_row as _coverage_from_row
from ._aggregation import _field_metric as _field_metric
from ._aggregation import _MetricAggregate as _MetricAggregate
from ._aggregation import _purchase_metric as _purchase_metric
from ._aggregation import field as field
from ._metrics import _CONVERSION_EMAX as _CONVERSION_EMAX
from ._metrics import _CONVERSION_EMIN as _CONVERSION_EMIN
from ._metrics import _CONVERSION_PRECISION as _CONVERSION_PRECISION
from ._metrics import _ORIGINAL as _ORIGINAL
from ._metrics import _PAID as _PAID
from ._metrics import ROUND_HALF_EVEN as ROUND_HALF_EVEN
from ._metrics import (
    SUPPORTED_PRICE_CURRENCIES,
    native_to_cny_rates,
    summarize_price_metric,
)
from ._metrics import UTC as UTC
from ._metrics import DivisionByZero as DivisionByZero
from ._metrics import InvalidOperation as InvalidOperation
from ._metrics import Iterator as Iterator
from ._metrics import MappingProxyType as MappingProxyType
from ._metrics import Overflow as Overflow
from ._metrics import PriceFxUnavailable as PriceFxUnavailable
from ._metrics import Underflow as Underflow
from ._metrics import _cny_unit_price as _cny_unit_price
from ._metrics import _conversion_context as _conversion_context
from ._metrics import _cost_basis_fingerprint as _cost_basis_fingerprint
from ._metrics import contextmanager as contextmanager
from ._metrics import hashlib as hashlib
from ._metrics import localcontext as localcontext
from ._metrics import summarize_weighted_prices as summarize_weighted_prices
from ._models import Decimal as Decimal
from ._models import FxBasis as FxBasis
from ._models import Mapping as Mapping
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
from ._models import StrEnum as StrEnum
from ._models import annotations as annotations
from ._models import dataclass as dataclass
from ._models import datetime as datetime
from ._queries import PAID_SALES_ORDER_STATUSES as PAID_SALES_ORDER_STATUSES
from ._queries import Iterable as Iterable
from ._queries import ReadQuery as ReadQuery
from ._queries import Session as Session
from ._queries import _read_price_rows as _read_price_rows
from ._queries import build_price_stats as build_price_stats
from ._queries import price_stats_capability_query as price_stats_capability_query
from ._queries import price_stats_query as price_stats_query
from ._queries import read_price_stats
from ._queries import split_price_rows as split_price_rows
from ._sorting import _PRICE_SORT_FIELDS as _PRICE_SORT_FIELDS
from ._sorting import is_price_sort_field, price_sort_value
from ._sql import _BUCKET_SELECT as _BUCKET_SELECT
from ._sql import _COVERAGE_SELECT as _COVERAGE_SELECT
from ._sql import _POPULATION_CTE as _POPULATION_CTE
from ._sql import (
    _SQL_PRICE_OBSERVATION_TABLE_EXISTS as _SQL_PRICE_OBSERVATION_TABLE_EXISTS,
)
from ._sql import _SQL_PRICE_STATS as _SQL_PRICE_STATS
from ._sql import text as text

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
