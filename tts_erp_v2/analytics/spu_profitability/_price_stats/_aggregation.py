"""从查询行到覆盖率与度量对象的聚合适配。"""


from __future__ import annotations


from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import (
    Decimal,
)
from typing import Any


from tts_erp_v2.analytics.spu_profitability._types import (
    DEFAULT_COST_SOURCE,
)


from ._metrics import summarize_price_metric
from ._models import PriceCoverage, PriceMetric, PriceSource


# ─── aggregation ─────────────────────────────────────────────────────


@dataclass(slots=True)
class _MetricAggregate:
    buckets: dict[Decimal, int] = field(default_factory=dict)
    observed_quantity: int = 0
    observed_line_count: int = 0
    missing_quantity: int = 0
    missing_line_count: int = 0
    invalid_quantity: int = 0
    invalid_line_count: int = 0


def _coverage_from_row(row: Mapping[Any, Any]) -> PriceCoverage:
    def count(key: str) -> int:
        value = row[key]
        return int(value) if value is not None else 0

    coverage = PriceCoverage(
        selected_line_count=count("selected_line_count"),
        eligible_line_count=count("eligible_line_count"),
        eligible_quantity=count("eligible_quantity"),
        excluded_unpaid_line_count=count("excluded_unpaid_line_count"),
        excluded_unpaid_quantity=count("excluded_unpaid_quantity"),
        excluded_on_hold_line_count=count("excluded_on_hold_line_count"),
        excluded_on_hold_quantity=count("excluded_on_hold_quantity"),
        excluded_cancelled_line_count=count("excluded_cancelled_line_count"),
        excluded_cancelled_quantity=count("excluded_cancelled_quantity"),
        excluded_gift_line_count=count("excluded_gift_line_count"),
        excluded_gift_quantity=count("excluded_gift_quantity"),
        unknown_gift_line_count=count("unknown_gift_line_count"),
        unknown_gift_quantity=count("unknown_gift_quantity"),
        unknown_status_line_count=count("unknown_status_line_count"),
        unknown_status_quantity=count("unknown_status_quantity"),
        invalid_quantity_line_count=count("invalid_quantity_line_count"),
        excluded_valid_quantity=count("excluded_valid_quantity"),
        missing_currency_quantity=count("missing_currency_quantity"),
        # An observed price whose currency has no verifiable rate fails the
        # whole response with 503 PRICE_FX_UNAVAILABLE (§2.3), so a served
        # response can never carry an FX-unavailable unit count.
        fx_unavailable_quantity=0,
        missing_observation_line_count=count("missing_observation_line_count"),
    )
    if coverage.classification_partition_total() != coverage.selected_line_count:
        raise ValueError(
            "price population classifications must partition the selected lines: "
            f"{coverage.classification_partition_total()}"
            f" != {coverage.selected_line_count}"
        )
    return coverage


def _field_metric(
    coverage: PriceCoverage, aggregate: _MetricAggregate | None, source: PriceSource
) -> PriceMetric:
    builder = aggregate or _MetricAggregate()
    return summarize_price_metric(
        eligible_quantity=coverage.eligible_quantity,
        eligible_line_count=coverage.eligible_line_count,
        observed_buckets=builder.buckets,
        observed_line_count=builder.observed_line_count,
        missing_quantity=builder.missing_quantity,
        missing_line_count=builder.missing_line_count,
        invalid_quantity=builder.invalid_quantity,
        invalid_line_count=builder.invalid_line_count,
        source=source,
    )


def _purchase_metric(
    coverage: PriceCoverage, unit_cost_cny: Decimal, cost_source: str
) -> PriceMetric:
    """``purchase`` is the current ROI effective unit cost for the whole SPU."""
    buckets = (
        {unit_cost_cny: coverage.eligible_quantity}
        if coverage.eligible_quantity > 0
        else {}
    )
    return summarize_price_metric(
        eligible_quantity=coverage.eligible_quantity,
        eligible_line_count=coverage.eligible_line_count,
        observed_buckets=buckets,
        observed_line_count=coverage.eligible_line_count,
        source=PriceSource.ROI_UNIT_COST,
        estimated=cost_source == DEFAULT_COST_SOURCE,
    )
