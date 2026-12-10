"""Deep module for v10 SPU profitability.

Public interface:

* :func:`read_overview` returns SPU rows and globally deduplicated overview totals.
* :func:`explain_spu` recomputes one SPU and its evidence in one new consistent
  snapshot.
* :func:`conversion_rates` exposes the read snapshot's USD→CNY and VND-per-CNY
  rates for readers that aggregate the same facts outside the row engine.
* :func:`read_spu_daily_facts_in_snapshot` returns the additive facts of one
  scope split by (shop, SPU, day).
* :func:`read_shop_daily_scope_counts_in_snapshot` returns the scope-level
  distinct counts of one scope split by (shop, day).
* :func:`read_formula_constants_in_snapshot` resolves the per-SPU constants
  with the engine's own cost, fee and FX resolvers.

PostgreSQL queries, normalization, v10 formulas, and fallback disclosure remain
behind this seam.  HTTP adapters must not reach into private implementation files.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, tzinfo
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import _implementation
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    ScopeOverallRatios,
    SpuDailySums,
    calculate,
    calculate_order_metrics,
    daily_roi_ratios,
    formula_input_from_sums,
    scope_overall_ratios,
    scope_rows,
    spu_enters_scope,
    sum_spu_daily_facts,
)
from tts_erp_v2.analytics.spu_profitability._listing import (
    TABLE_SORT_FIELDS,
    ProfitabilityListing,
    read_listing_in_snapshot,
)
from tts_erp_v2.analytics.spu_profitability._price_stats import (
    PriceCoverage,
    PriceCoverageStatus,
    PriceMetric,
    PriceSource,
    PriceStatsOverview,
    SpuPriceStats,
    is_price_sort_field,
)
from tts_erp_v2.analytics.spu_profitability._projection import ProjectionPolicy
from tts_erp_v2.analytics.spu_profitability._snapshot import consistent_read_snapshot
from tts_erp_v2.analytics.spu_profitability._types import (
    REFUND_RATE_ALERT_THRESHOLD,
    ActivitySelection,
    DailyNetProfit,
    DailyProfitAndRoi,
    DailyRoi,
    DailyRoiComponents,
    EvidenceKind,
    EvidenceRequest,
    ExactIdsSelection,
    FocusedSelection,
    FormulaConstants,
    FormulaStatus,
    FxBasis,
    FxRateUnavailable,
    PriceFxUnavailable,
    ProfitabilityBasis,
    ProfitabilityError,
    ProfitabilityEvidence,
    ProfitabilityOverview,
    ProfitabilityTotals,
    ProfitScope,
    ProjectionBasis,
    ReportingTimezoneUnavailable,
    RowView,
    ShopDailyScopeCounts,
    SnapshotIsolationUnavailable,
    SortDirection,
    SortField,
    SpuDailyFacts,
    SpuFormulaConstants,
    SpuNotFound,
    SpuProfitability,
    SpuProfitExplanation,
    SpuSelection,
)
from tts_erp_v2.db.models import (
    Case,
    CaseLine,
    SalesOrder,
    SalesOrderLine,
    SettlementComponent,
    SettlementTransaction,
)

read_shop_daily_profit_inputs_in_snapshot = _implementation.shop_daily_profit_inputs


__all__ = [
    "REFUND_RATE_ALERT_THRESHOLD",
    "REPORTING_TIMEZONE",
    "ActivitySelection",
    "DailyNetProfit",
    "DailyProfitAndRoi",
    "DailyRoi",
    "DailyRoiComponents",
    "EvidenceKind",
    "EvidenceRequest",
    "ExactIdsSelection",
    "FocusedSelection",
    "FormulaConstants",
    "FormulaStatus",
    "FxBasis",
    "FxRateUnavailable",
    "PriceCoverage",
    "PriceCoverageStatus",
    "PriceFxUnavailable",
    "PriceMetric",
    "PriceSource",
    "PriceStatsOverview",
    "ProfitScope",
    "ProfitabilityBasis",
    "ProfitabilityError",
    "ProfitabilityEvidence",
    "ProfitabilityListing",
    "ProfitabilityOverview",
    "ProfitabilityTotals",
    "ProjectionBasis",
    "ProjectionPolicy",
    "ReportingTimezoneUnavailable",
    "RowView",
    "ScopeOverallRatios",
    "ShopDailyScopeCounts",
    "SnapshotIsolationUnavailable",
    "SortDirection",
    "SortField",
    "SpuDailyFacts",
    "SpuDailySums",
    "SpuFormulaConstants",
    "SpuNotFound",
    "SpuPriceStats",
    "SpuProfitExplanation",
    "SpuProfitability",
    "SpuSelection",
    "calculate",
    "calculate_order_metrics",
    "consistent_read_snapshot",
    "conversion_rates",
    "count_orders_in_snapshot",
    "daily_roi_ratios",
    "explain_spu",
    "formula_input_from_sums",
    "is_price_sort_field",
    "missing_completed_refund_amounts_in_snapshot",
    "read_daily_net_profit",
    "read_daily_net_profit_in_snapshot",
    "read_daily_profit_and_roi_in_snapshot",
    "read_daily_roi_in_snapshot",
    "read_daily_scope_catalog_in_snapshot",
    "read_formula_constants_in_snapshot",
    "read_listing",
    "read_overview",
    "read_overview_in_snapshot",
    "read_shop_daily_profit_inputs_in_snapshot",
    "read_shop_daily_scope_counts_in_snapshot",
    "read_spu_daily_facts_in_snapshot",
    "read_wide_catalog_in_snapshot",
    "reporting_timezone",
    "scope_overall_ratios",
    "scope_rows",
    "spu_enters_scope",
    "sum_spu_daily_facts",
]


def _read_overview_in_snapshot(
    session: Session,
    *,
    scope: ProfitScope,
    view: RowView,
    calculated_at,
    only_spu_pk: int | None = None,
    listed_only: bool = False,
    delisted_only: bool = False,
    projection_lookback_days: int = 30,
    tiktok_only: bool = False,
    wide_totals: bool = True,
    manual_costs_only: bool = False,
    resolve_shop_lines: bool = False,
) -> ProfitabilityOverview:
    active_only, include_without_activity = _implementation._scope_catalog_flags(
        scope,
        listed_only=listed_only,
        delisted_only=delisted_only,
    )
    return _implementation._query_spu_roi(
        session,
        q=view.search or None,
        shop_pk=scope.shop_pk,
        selection=scope.effective_selection,
        active_only=active_only,
        delisted_only=delisted_only,
        include_without_activity=include_without_activity,
        sort_field=view.sort.value,
        ascending=view.direction is SortDirection.ASC,
        limit=view.limit,
        offset=view.offset,
        calculated_at=calculated_at,
        only_spu_pk=only_spu_pk,
        w_start=scope.start_date,
        w_end=scope.end_date,
        projection_lookback_days=projection_lookback_days,
        tiktok_only=tiktok_only,
        wide_totals=wide_totals,
        manual_costs_only=manual_costs_only,
        resolve_shop_lines=resolve_shop_lines,
    )


def reporting_timezone(session: Session, *, shop_pk: int) -> tzinfo:
    """Resolve the canonical shop-local reporting calendar."""
    return _implementation._shop_reporting_timezone(session, shop_pk=shop_pk)


def conversion_rates(session: Session) -> tuple[Decimal, Decimal]:
    """Return ``(usd_cny, vnd_per_cny)`` from the mandatory FX snapshot."""
    return _implementation._resolve_conversion_rates(session)



def read_overview_in_snapshot(
    session: Session,
    *,
    scope: ProfitScope,
    view: RowView,
    calculated_at: datetime,
    wide_totals: bool = True,
    manual_costs_only: bool = False,
    resolve_shop_lines: bool = False,
) -> ProfitabilityOverview:
    """Compose reads inside ``consistent_read_snapshot`` with its shared timestamp."""
    return _read_overview_in_snapshot(
        session,
        scope=scope,
        view=view,
        calculated_at=calculated_at,
        wide_totals=wide_totals,
        manual_costs_only=manual_costs_only,
        resolve_shop_lines=resolve_shop_lines,
    )


def count_orders_in_snapshot(
    session: Session,
    *,
    shop_pk: int,
    spu_pks: tuple[int, ...],
    start_date: date,
    end_date: date,
) -> int:
    """Canonical paid-order DISTINCT over the full relation, never batch totals."""
    start, end = _implementation._window_dates(
        start_date, end_date, reporting_timezone(session, shop_pk=shop_pk)
    )
    row = (
        session.execute(
            _implementation._SQL_ROI_ORDER_SCOPE,
            {
                "pks": list(spu_pks),
                "paid_statuses": list(_implementation.PAID_SALES_ORDER_STATUSES),
                "ac": _implementation._TRACK_ACTION_CODE_OVERSEAS,
                "ws": start,
                "we": end,
            },
        )
        .mappings()
        .one()
    )
    return int(row["order_count"])


def missing_completed_refund_amounts_in_snapshot(
    session: Session,
    *,
    shop_pk: int,
    spu_pks: tuple[int, ...],
    start_date: date,
    end_date: date,
) -> set[int]:
    """Find SPUs whose current ROI/profit need missing unsettled refund money.

    Match ``_SQL_ROI_REFUND_SCOPE`` case/order/window criteria and
    ``_SQL_ROI_SALES``'s unsettled-refund cohort. Settled current metrics use
    actual net receipts and known refund quantity, not case refund amounts;
    amount-dependent projection classifications are not current metrics.
    """
    if not spu_pks:
        return set()
    start, end = _implementation._window_dates(
        start_date, end_date, reporting_timezone(session, shop_pk=shop_pk)
    )
    event_time = func.coalesce(SalesOrder.order_time, SalesOrder.paid_at)
    # Component.amount is NOT NULL: presence is exactly SUM(amount) IS NOT NULL
    # in _SQL_ROI_SALES, even for explicit zero or offsetting settlements.
    has_settlement = (
        select(SettlementTransaction.id)
        .join(
            SettlementComponent,
            SettlementComponent.transaction_id == SettlementTransaction.id,
        )
        .where(
            SettlementTransaction.order_pk == SalesOrder.id,
            SettlementComponent.component_code == "SETTLEMENT",
        )
        .exists()
    )
    return {
        pk
        for pk in session.scalars(
            select(SalesOrderLine.spu_pk)
            .join(SalesOrder, SalesOrder.id == SalesOrderLine.order_pk)
            .join(CaseLine, CaseLine.sales_order_line_id == SalesOrderLine.id)
            .join(Case, Case.id == CaseLine.case_id)
            .where(
                SalesOrderLine.spu_pk.in_(spu_pks),
                SalesOrder.shop_pk == shop_pk,
                SalesOrder.status.in_(_implementation.PAID_SALES_ORDER_STATUSES),
                Case.status.in_(_implementation._CASE_COMPLETED_STATUSES),
                Case.case_type.in_(("REFUND_ONLY", "RETURN_AND_REFUND")),
                CaseLine.refund_amount.is_(None),
                ~has_settlement,
                event_time >= start,
                event_time < end,
            )
            .distinct()
        ).all()
        if pk is not None
    }


def read_overview(
    session: Session,
    *,
    scope: ProfitScope,
    view: RowView,
    listed_only: bool = False,
    delisted_only: bool = False,
    projection_lookback_days: int = 30,
    tiktok_only: bool = False,
) -> ProfitabilityOverview:
    """Read one typed v10 profitability overview from a consistent snapshot."""

    with consistent_read_snapshot(session) as calculated_at:
        return _read_overview_in_snapshot(
            session,
            scope=scope,
            view=view,
            calculated_at=calculated_at,
            listed_only=listed_only,
            delisted_only=delisted_only,
            projection_lookback_days=projection_lookback_days,
            tiktok_only=tiktok_only,
        )


def read_daily_net_profit_in_snapshot(
    session: Session,
    *,
    scope: ProfitScope,
    calculated_at: datetime,
) -> tuple[DailyNetProfit, ...]:
    """Daily current net profit inside the caller's read snapshot."""
    return _implementation._read_daily_net_profit(
        session, scope=scope, calculated_at=calculated_at
    )


def read_daily_net_profit(
    session: Session, *, scope: ProfitScope
) -> tuple[DailyNetProfit, ...]:
    """Daily current net profit from one consistent read snapshot."""
    with consistent_read_snapshot(session) as calculated_at:
        return read_daily_net_profit_in_snapshot(
            session, scope=scope, calculated_at=calculated_at
        )


def read_daily_roi_in_snapshot(
    session: Session,
    *,
    scope: ProfitScope,
    calculated_at: datetime,
) -> tuple[DailyRoi, ...]:
    """Daily ROI ratios inside the caller's read snapshot.

    The four ratios come from the same facts and the same formula call as
    ``read_daily_net_profit_in_snapshot``, so the daily series and the daily
    net profit can never drift apart.  Only days with fact rows are returned.
    """
    return _implementation._read_daily_roi(
        session, scope=scope, calculated_at=calculated_at
    )


def read_daily_profit_and_roi_in_snapshot(
    session: Session,
    *,
    scope: ProfitScope,
    calculated_at: datetime,
) -> DailyProfitAndRoi:
    """Daily net profit and daily ROI from one shared daily read.

    One facts fetch and one formula pass produce both products, so a caller
    that needs both never pays for the daily fact queries twice.
    """
    return _implementation._read_daily_profit_and_roi(
        session, scope=scope, calculated_at=calculated_at
    )


def read_spu_daily_facts_in_snapshot(
    session: Session,
    *,
    scope: ProfitScope,
    calculated_at: datetime,
    wide: bool = False,
    catalog: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[SpuDailyFacts, ...]:
    """Read the additive facts of one scope, split by (shop, SPU, day).

    The same catalog selection, window bounds, ad window and projection
    policy the window path uses, so one scope yields the same days on both
    paths.  Summing the days of one SPU with :func:`sum_spu_daily_facts`
    rebuilds its window-level formula input; the engine still owns the
    formula.

    wide=True swaps the listing catalog for the wide (大盘) catalog, which
    is the set the window totals are summed over.  A pre-aggregation job
    must use it, or its totals would miss the non-active SPUs that still
    carry orders.  catalog lets a caller that already read the catalog
    reuse it instead of asking the database again.
    """
    return _implementation._read_spu_daily_facts(
        session,
        scope=scope,
        calculated_at=calculated_at,
        wide=wide,
        catalog=catalog,
    )


def read_shop_daily_scope_counts_in_snapshot(
    session: Session,
    *,
    scope: ProfitScope,
    calculated_at: datetime,
) -> tuple[ShopDailyScopeCounts, ...]:
    """Read the scope-level distinct counts of one scope, split by (shop, day).

    The counts follow the window path's own definition: every SPU of the
    scope's shop(s) regardless of the catalog status, not the subset of SPUs
    that produced a row.  The daily counts do not depend on the query
    window's row set and add up across the days of a window.
    """
    return _implementation._read_shop_daily_scope_counts(
        session, scope=scope, calculated_at=calculated_at
    )


def read_formula_constants_in_snapshot(
    session: Session,
    *,
    scope: ProfitScope,
    calculated_at: datetime,
    wide: bool = False,
    catalog: Sequence[Mapping[str, Any]] | None = None,
) -> FormulaConstants:
    """Resolve the per-SPU formula constants of one scope with the engine's own code.

    The unit cost, the shop fee rate and the FX rates come from the shared
    engine resolvers, so a later read side never re-implements them.

    wide=True resolves the constants of the wide (大盘) catalog, the set
    the window totals are summed over.  catalog lets a caller that already
    read the catalog reuse it instead of asking the database again.
    """
    return _implementation._read_formula_constants(
        session,
        scope=scope,
        calculated_at=calculated_at,
        wide=wide,
        catalog=catalog,
    )


def read_wide_catalog_in_snapshot(
    session: Session, *, shop_pk: int | None
) -> tuple[Mapping[str, Any], ...]:
    """The wide (大盘) catalog of one shop scope.

    Same shop and same authorization as the listing catalog, but every
    catalog filter (status, spu_ids, focused membership, search text) is
    dropped.  The window totals are summed over exactly this set, so a
    reader that rebuilds them from pre-aggregated facts needs this set.
    """
    return _implementation.read_wide_catalog(session, shop_pk=shop_pk)


def read_daily_scope_catalog_in_snapshot(
    session: Session, *, scope: ProfitScope
) -> tuple[Mapping[str, Any], ...]:
    """The listing catalog the daily read uses for one scope."""

    return _implementation.read_daily_scope_catalog(session, scope=scope)


def _typed_evidence_rows(
    kind: EvidenceKind, payload: dict[str, Any]
) -> tuple[dict, ...]:
    """Keep native PostgreSQL/domain values; the HTTP adapter formats them."""
    return tuple(dict(row) for row in payload.get(kind.value, []))


def explain_spu(
    session: Session,
    *,
    scope: ProfitScope,
    spu_pk: int,
    evidence: EvidenceRequest,
) -> SpuProfitExplanation:
    """Recompute one SPU and requested evidence in one consistent snapshot."""

    if spu_pk < 1:
        raise ValueError("spu_pk must be >= 1")
    with consistent_read_snapshot(session) as calculated_at:
        overview = _read_overview_in_snapshot(
            session,
            scope=scope,
            view=RowView(limit=1),
            calculated_at=calculated_at,
            only_spu_pk=spu_pk,
        )
        if not overview.items:
            raise SpuNotFound(f"spu_pk {spu_pk} not found in profitability scope")

        # The overview already resolved the FX snapshot, the SPU identity and
        # (for a dated scope) the reporting calendar in this same snapshot, so
        # the readers reuse them instead of asking the database again.
        reporting_timezone = REPORTING_TIMEZONE
        shared: dict[str, Any] = {
            "reporting_timezone": reporting_timezone,
            "fx": overview.basis.fx,
        }
        readers = {
            EvidenceKind.ORDERS: (
                _implementation._detail_orders,
                {**shared, "spu_id": overview.items[0].spu_id},
            ),
            EvidenceKind.SETTLEMENTS: (
                _implementation._detail_settlements,
                shared,
            ),
            EvidenceKind.CASES: (_implementation._detail_cases, shared),
            EvidenceKind.ADS: (_implementation._detail_ads, {"fx": overview.basis.fx}),
        }
        rows = {}
        for kind in evidence.kinds:
            reader, reader_kwargs = readers[kind]
            payload = reader(
                session,
                spu_pk,
                scope.start_date,
                scope.end_date,
                **reader_kwargs,
            )
            rows[kind] = _typed_evidence_rows(kind, payload)
        return SpuProfitExplanation(
            result=overview.items[0],
            evidence=ProfitabilityEvidence.from_rows(rows),
            basis=overview.basis,
        )


def read_listing(
    session: Session,
    *,
    scope: ProfitScope,
    view: RowView,
    listed_only: bool = False,
    delisted_only: bool = False,
    tiktok_only: bool = False,
) -> ProfitabilityListing:
    """Read only standard-table data, preserving scope-wide metric ordering."""
    if view.sort.value not in TABLE_SORT_FIELDS:
        raise ValueError("unsupported table sort")
    with consistent_read_snapshot(session) as calculated_at:
        return read_listing_in_snapshot(
            session, scope=scope, view=view, calculated_at=calculated_at,
            listed_only=listed_only, delisted_only=delisted_only,
            tiktok_only=tiktok_only,
        )
