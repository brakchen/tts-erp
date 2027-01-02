"""价格统计的枚举与数据契约（覆盖率、指标、请求与概览）。"""


from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import (
    Decimal,
)
from enum import StrEnum

from tts_erp_v2.analytics.spu_profitability._types import (
    CostSource,
    FxBasis,
    UnitCost,
)


class PriceCoverageStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    NO_SAMPLES = "no_samples"
    UNAVAILABLE = "unavailable"


class PriceSource(StrEnum):
    ROI_UNIT_COST = "roi_unit_cost"
    TIKTOK_LINE_ITEM_ORIGINAL_PRICE = "tiktok_line_item_original_price"
    TIKTOK_LINE_ITEM_SALE_PRICE = "tiktok_line_item_sale_price"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class PriceMetric:
    """One quantity-weighted metric plus its independent field coverage."""

    mean_cny: Decimal | None
    median_cny: Decimal | None
    eligible_quantity: int
    observed_quantity: int
    missing_quantity: int
    invalid_quantity: int
    observed_line_count: int
    missing_line_count: int
    invalid_line_count: int
    coverage_ratio: Decimal | None
    status: PriceCoverageStatus
    source: PriceSource
    estimated: bool


@dataclass(frozen=True, slots=True)
class PriceCoverage:
    """Population classification counts for one SPU or the whole scope.

    The per-reason line counts and ``selected_line_count`` are internal
    diagnostics: they verify the mutually-exclusive partition of
    ``population_lines`` and are deliberately not part of the wire payload.
    """

    selected_line_count: int = 0
    eligible_line_count: int = 0
    eligible_quantity: int = 0
    excluded_unpaid_line_count: int = 0
    excluded_unpaid_quantity: int = 0
    excluded_on_hold_line_count: int = 0
    excluded_on_hold_quantity: int = 0
    excluded_cancelled_line_count: int = 0
    excluded_cancelled_quantity: int = 0
    excluded_gift_line_count: int = 0
    excluded_gift_quantity: int = 0
    unknown_gift_line_count: int = 0
    unknown_gift_quantity: int = 0
    unknown_status_line_count: int = 0
    unknown_status_quantity: int = 0
    invalid_quantity_line_count: int = 0
    excluded_valid_quantity: int = 0
    missing_currency_quantity: int = 0
    fx_unavailable_quantity: int = 0
    missing_observation_line_count: int = 0

    def classification_partition_total(self) -> int:
        """Sum of the mutually-exclusive population classifications."""
        return (
            self.eligible_line_count
            + self.excluded_unpaid_line_count
            + self.excluded_on_hold_line_count
            + self.excluded_cancelled_line_count
            + self.excluded_gift_line_count
            + self.unknown_gift_line_count
            + self.unknown_status_line_count
            + self.invalid_quantity_line_count
            + self.missing_observation_line_count
        )


@dataclass(frozen=True, slots=True)
class SpuPriceStats:
    spu_pk: int
    purchase: PriceMetric
    original_sale: PriceMetric
    paid: PriceMetric
    coverage: PriceCoverage


@dataclass(frozen=True, slots=True)
class PriceStatsBasis:
    """Read basis shared with the profitability result of the same snapshot."""

    calculated_at: datetime
    fx: FxBasis
    unit_costs_cny: Mapping[int, UnitCost]
    default_k1_cny: Decimal

    def unit_cost(self, spu_pk: int) -> UnitCost:
        """One SPU's resolved cost, falling back to the K1 default estimate."""
        return self.unit_costs_cny.get(
            spu_pk, UnitCost(self.default_k1_cny, CostSource.DEFAULT_K1)
        )


@dataclass(frozen=True, slots=True)
class PriceStatsRequest:
    """One shop, one already-resolved SPU selection and one operating window.

    ``selected_spu_pks`` is the profitability selection resolved once by the
    caller (active/focused/exact), so ``scope=focused`` and the standard page
    share this relation instead of resolving a second scope.
    """

    shop_pk: int
    selected_spu_pks: tuple[int, ...]
    window_start_utc: datetime | None
    window_end_exclusive_utc: datetime | None


@dataclass(frozen=True, slots=True)
class PriceStatsOverview:
    by_spu: Mapping[int, SpuPriceStats]
    totals: SpuPriceStats
    cost_basis_fingerprint: str
    cost_basis_estimated: bool
    default_k1_cny: Decimal
