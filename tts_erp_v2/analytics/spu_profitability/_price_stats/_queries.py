"""价格统计查询描述、读取与概览构建。"""


from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import (
    Decimal,
)
from types import MappingProxyType
from typing import Any

from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery
from tts_erp_v2.analytics.spu_profitability._types import (
    DEFAULT_COST_SOURCE,
    PriceFxUnavailable,
)
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES

from ._aggregation import (
    _coverage_from_row,
    _field_metric,
    _MetricAggregate,
    _purchase_metric,
)
from ._metrics import (
    _ORIGINAL,
    _PAID,
    SUPPORTED_PRICE_CURRENCIES,
    _cny_unit_price,
    _conversion_context,
    _cost_basis_fingerprint,
    native_to_cny_rates,
    summarize_price_metric,
)
from ._models import (
    PriceCoverage,
    PriceSource,
    PriceStatsBasis,
    PriceStatsOverview,
    PriceStatsRequest,
    SpuPriceStats,
)
from ._sql import _SQL_PRICE_OBSERVATION_TABLE_EXISTS, _SQL_PRICE_STATS


def price_stats_query(request: PriceStatsRequest) -> ReadQuery:
    return ReadQuery(
        _SQL_PRICE_STATS,
        {
            "shop_pk": request.shop_pk,
            "selected_pks": list(request.selected_spu_pks),
            "ws": request.window_start_utc,
            "we": request.window_end_exclusive_utc,
            "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        },
    )


def price_stats_capability_query() -> ReadQuery:
    return ReadQuery(_SQL_PRICE_OBSERVATION_TABLE_EXISTS, {})


def split_price_rows(rows: Iterable[Mapping[str, Any]]) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    coverage_rows: list[Mapping[str, Any]] = []
    bucket_rows: list[Mapping[str, Any]] = []
    for row in rows:
        if row["row_kind"] == "coverage":
            coverage_rows.append(row)
        else:
            bucket_rows.append(row)
    return coverage_rows, bucket_rows


def _read_price_rows(
    session: Session, params: Mapping[str, Any]
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    return split_price_rows(session.execute(_SQL_PRICE_STATS, params).mappings())


def read_price_stats(
    session: Session,
    *,
    basis: PriceStatsBasis,
    request: PriceStatsRequest,
) -> PriceStatsOverview | None:
    """Read one price-statistics overview inside the caller's read snapshot.

    Returns ``None`` when the observation relation is absent (migration 0054 not
    applied): the price module is then unavailable as a whole and the HTTP
    adapter omits the price fields instead of failing the page.  The probe is a
    ``to_regclass`` capability check, never try/except, because this read shares
    the caller's transaction.
    """
    if not session.execute(_SQL_PRICE_OBSERVATION_TABLE_EXISTS).scalar():
        return None
    query = price_stats_query(request)
    rows = _read_price_rows(session, query.params)
    return build_price_stats(basis=basis, request=request, rows=rows)


def build_price_stats(
    *,
    basis: PriceStatsBasis,
    request: PriceStatsRequest,
    rows: tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]],
) -> PriceStatsOverview:
    """Build the authoritative statistics from standalone or pipelined rows."""
    rates = native_to_cny_rates(basis.fx)
    coverage_rows, bucket_rows = rows

    coverage_by_spu: dict[int, PriceCoverage] = {}
    totals_coverage = PriceCoverage()
    for row in coverage_rows:
        coverage = _coverage_from_row(row)
        row_spu_pk = row["spu_pk"]
        if row_spu_pk is None:
            totals_coverage = coverage
        else:
            coverage_by_spu[int(row_spu_pk)] = coverage

    aggregates: dict[tuple[int | None, str], _MetricAggregate] = {}
    with _conversion_context():
        for row in bucket_rows:
            row_spu_pk = row["spu_pk"]
            key = (
                None if row_spu_pk is None else int(row_spu_pk),
                str(row["metric"]),
            )
            aggregate = aggregates.setdefault(key, _MetricAggregate())
            quantity = int(row["quantity"] or 0)
            line_count = int(row["line_count"] or 0)
            klass = str(row["klass"])
            if klass == "OBSERVED":
                currency = str(row["currency"] or "").strip().upper()
                rate = rates.get(currency)
                if rate is None:
                    raise PriceFxUnavailable(
                        "price currency cannot be converted in the read snapshot "
                        f"(supported: {', '.join(SUPPORTED_PRICE_CURRENCIES)})"
                    )
                price = _cny_unit_price(row["native_price"], rate)
                aggregate.buckets[price] = aggregate.buckets.get(price, 0) + quantity
                aggregate.observed_quantity += quantity
                aggregate.observed_line_count += line_count
            elif klass == "MISSING":
                aggregate.missing_quantity += quantity
                aggregate.missing_line_count += line_count
            else:
                aggregate.invalid_quantity += quantity
                aggregate.invalid_line_count += line_count

    by_spu: dict[int, SpuPriceStats] = {}
    for spu_pk in request.selected_spu_pks:
        coverage = coverage_by_spu.get(spu_pk, PriceCoverage())
        unit_cost_cny, cost_source = basis.unit_costs_cny.get(
            spu_pk, (basis.default_k1_cny, DEFAULT_COST_SOURCE)
        )
        by_spu[spu_pk] = SpuPriceStats(
            spu_pk=spu_pk,
            purchase=_purchase_metric(coverage, unit_cost_cny, cost_source),
            original_sale=_field_metric(
                coverage,
                aggregates.get((spu_pk, _ORIGINAL)),
                PriceSource.TIKTOK_LINE_ITEM_ORIGINAL_PRICE,
            ),
            paid=_field_metric(
                coverage,
                aggregates.get((spu_pk, _PAID)),
                PriceSource.TIKTOK_LINE_ITEM_SALE_PRICE,
            ),
            coverage=coverage,
        )

    totals_purchase_buckets: dict[Decimal, int] = {}
    totals_estimated = False
    for spu_pk, coverage in coverage_by_spu.items():
        if coverage.eligible_quantity <= 0:
            continue
        unit_cost_cny, cost_source = basis.unit_costs_cny.get(
            spu_pk, (basis.default_k1_cny, DEFAULT_COST_SOURCE)
        )
        totals_purchase_buckets[unit_cost_cny] = (
            totals_purchase_buckets.get(unit_cost_cny, 0) + coverage.eligible_quantity
        )
        totals_estimated = totals_estimated or cost_source == DEFAULT_COST_SOURCE
    totals = SpuPriceStats(
        spu_pk=0,
        purchase=summarize_price_metric(
            eligible_quantity=totals_coverage.eligible_quantity,
            eligible_line_count=totals_coverage.eligible_line_count,
            observed_buckets=totals_purchase_buckets,
            observed_line_count=totals_coverage.eligible_line_count,
            source=PriceSource.ROI_UNIT_COST,
            estimated=totals_estimated,
        ),
        original_sale=_field_metric(
            totals_coverage,
            aggregates.get((None, _ORIGINAL)),
            PriceSource.TIKTOK_LINE_ITEM_ORIGINAL_PRICE,
        ),
        paid=_field_metric(
            totals_coverage,
            aggregates.get((None, _PAID)),
            PriceSource.TIKTOK_LINE_ITEM_SALE_PRICE,
        ),
        coverage=totals_coverage,
    )

    return PriceStatsOverview(
        by_spu=MappingProxyType(by_spu),
        totals=totals,
        cost_basis_fingerprint=_cost_basis_fingerprint(
            basis.calculated_at, basis.unit_costs_cny
        ),
        cost_basis_estimated=any(
            source == DEFAULT_COST_SOURCE
            for _, source in basis.unit_costs_cny.values()
        ),
        default_k1_cny=basis.default_k1_cny,
    )
