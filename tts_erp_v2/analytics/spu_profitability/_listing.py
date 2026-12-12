"""Current-performance table reads, without dashboard or prediction work.

Global metric ordering still needs scoped ranking facts. Only the selected page
is enriched with campaign status and (unless sorting by price) price statistics.
The v10 calculator and existing fact SQL remain the business-rule owners.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import (
    _context,
    _query_reader,
    _sql,
    _window_query,
)
from tts_erp_v2.analytics.spu_profitability._assembly import (
    spu_window_facts_from_rows,
)
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    FormulaOutput,
    calculate,
)
from tts_erp_v2.analytics.spu_profitability._price_stats import (
    PriceStatsBasis,
    PriceStatsOverview,
    PriceStatsRequest,
    build_price_stats,
    is_price_sort_field,
    price_sort_value,
    price_stats_capability_query,
    price_stats_query,
    split_price_rows,
)
from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery
from tts_erp_v2.analytics.spu_profitability._selection import selected_spu_query
from tts_erp_v2.analytics.spu_profitability._types import (
    FxBasis,
    ProfitScope,
    RowView,
    SortDirection,
    _profit_status,
)
from tts_erp_v2.commerce.shop_access import require_authorized_shop
from tts_erp_v2.db.constants import (
    PAID_SALES_ORDER_STATUSES,
    SHOP_FEE_RATE_CALCULATION_VERSION,
)
from tts_erp_v2.plugin.ads.campaign_status import (
    ad_delivery_filter_matches,
    spu_ad_delivery_view,
)
from tts_erp_v2.reporting.purchase_cost import (
    effective_purchase_prices_query,
    purchase_prices_from_rows,
)

TABLE_SORT_FIELDS = frozenset(
    {
        "roi_real",
        "spend",
        "ad_system_actual_roi",
        "ad_system_breakeven_roi",
        "total_orders",
        "net_profit",
        "effective_order_count",
        "strict_full_loss_rate",
        "cancel_rate",
        "effective_sales",
        "purchasePriceMean",
        "purchasePriceMedian",
        "originalSalePriceMean",
        "originalSalePriceMedian",
        "paidPriceMean",
        "paidPriceMedian",
    }
)


def _ad_status_snapshots(
    rows: Sequence[Mapping[str, Any]],
) -> dict[int, list[dict[str, Any] | None]]:
    """Group latest campaign observations by SPU, keeping unobserved links."""
    snapshots: dict[int, list[dict[str, Any] | None]] = {}
    for row in rows:
        snapshots.setdefault(int(row["spu_pk"]), []).append(
            row if row["observed_at"] is not None else None
        )
    return snapshots


@dataclass(frozen=True)
class ProfitabilityListing:
    items: tuple[dict[str, Any], ...]
    total: int
    fx: FxBasis
    price_stats: PriceStatsOverview | None


def _formula(
    *,
    ad: Mapping[str, Any],
    sales: Mapping[str, Any],
    status: Mapping[str, Any],
    refunds: Mapping[str, Any],
    loss: Mapping[str, Any],
    unit_cost: Decimal,
    fx: FxBasis,
    fee_rate: Decimal,
) -> FormulaOutput:
    """Normalize the existing SQL facts into the one v10 formula entry point."""
    facts = spu_window_facts_from_rows(
        ad=ad, sales=sales, row_status=status, refunds=refunds, full_loss=loss
    )
    return calculate(
        facts.formula_input(
            unit_cost_cny=unit_cost,
            usd_cny=fx.usd_cny,
            usd_vnd=fx.usd_vnd,
            fee_rate=fee_rate,
        )
    )


def read_listing_in_snapshot(
    session: Session,
    *,
    scope: ProfitScope,
    view: RowView,
    calculated_at: datetime,
    listed_only: bool,
    delisted_only: bool,
    ad_delivery: str = "all",
    tiktok_only: bool = False,
) -> ProfitabilityListing:
    if scope.shop_pk is None and not tiktok_only:
        raise ValueError("shop_pk is required with view=table")
    active_only, keep_idle = _window_query._scope_catalog_flags(
        scope,
        listed_only=listed_only,
        delisted_only=delisted_only,
    )
    catalog_query = selected_spu_query(
        selection=scope.effective_selection,
        shop_pk=scope.shop_pk,
        catalog_search=None,
        active_only=active_only,
        delisted_only=delisted_only,
        platform="tiktok" if tiktok_only else None,
    )
    preflight = _query_reader.read_batch(
        session,
        {
            "catalog": catalog_query,
            "fee_table": ReadQuery(_sql._SQL_SHOP_FEE_TABLE_EXISTS, {}),
            "price_table": price_stats_capability_query(),
        },
    )
    if scope.shop_pk is not None and not preflight["catalog"]:
        require_authorized_shop(session, shop_pk=scope.shop_pk)
    fx = _context._resolve_fx_basis(session)
    cats = preflight["catalog"]
    if view.search:
        needle = view.search.casefold()
        cats = [
            cat
            for cat in cats
            if needle in str(cat["spu_id"] or "").casefold()
            or needle in str(cat["title"] or "").casefold()
        ]
    pks = [int(cat["spu_pk"]) for cat in cats]
    if not pks:
        return ProfitabilityListing((), 0, fx, None)
    seller_ids = sorted({str(cat["shop_id"]) for cat in cats if cat["shop_id"]})
    ws, we = _context._window_dates(
        scope.start_date, scope.end_date, REPORTING_TIMEZONE
    )
    ad_start, ad_end = _context._ad_window_dates(scope.start_date, scope.end_date)
    common = {
        "selected_pks": pks,
        "selected_seller_ids": seller_ids,
        "ws": ws,
        "we": we,
    }
    paid = {
        **common,
        "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        "st0": _context._CASE_COMPLETED_STATUSES[0],
        "st1": _context._CASE_COMPLETED_STATUSES[1],
    }
    # The shared classification CTE owns strict full loss. Its current-only tail
    # never aggregates prediction samples, target risk pools, or shop totals.
    current = {
        **paid,
        "current_start": ws,
        "current_end": we,
        "projection_sample_start": None,
        "projection_sample_end": None,
        "projection_as_of_end": None,
        "projection_target_start": None,
        "projection_target_end": None,
        "delivery_terminal_order_statuses": list(
            _context._DELIVERY_TERMINAL_ORDER_STATUSES
        ),
        "delivery_terminal_shipment_statuses": list(
            _context._DELIVERY_TERMINAL_SHIPMENT_STATUSES
        ),
        "delivered_action_code": _context._TRACK_ACTION_CODE_DELIVERED,
        "overseas_action_code": _context._TRACK_ACTION_CODE_OVERSEAS,
        "returned_to_seller_action_code": _context._TRACK_ACTION_CODE_RETURNED_TO_SELLER,
    }
    queries = {
        "ads": ReadQuery(
            _sql._SQL_ROI_AD, {**common, "ad_start": ad_start, "ad_end": ad_end}
        ),
        "sales": ReadQuery(_sql._SQL_ROI_SALES, paid),
        "row_status": ReadQuery(
            _sql._SQL_ROI_ROW_STATUS, {**paid, "ac": _context._TRACK_ACTION_CODE_OVERSEAS}
        ),
        "refunds": ReadQuery(_sql._SQL_ROI_REFUNDS, paid),
        "current_loss": ReadQuery(_sql._SQL_CURRENT_FULL_LOSS, current),
        "costs": ReadQuery(*effective_purchase_prices_query(pks)),
    }
    if bool(next(iter(preflight["fee_table"][0].values()))):
        queries["fees"] = ReadQuery(
            _sql._SQL_SHOP_FEE_RATES,
            {
                "calculation_version": SHOP_FEE_RATE_CALCULATION_VERSION,
            },
        )
    # Activity is exactly the union of ads and paid/cancelled order rows: the
    # sales, refund and current-loss relations are all subsets of those orders.
    # Read only the ranking field's dependencies before choosing a page.
    ranking_dependencies = {
        "spend": {"ads", "row_status"},
        "ad_system_actual_roi": {"ads", "row_status"},
        "total_orders": {"ads", "row_status", "sales"},
        "effective_order_count": {"ads", "row_status", "sales"},
        "cancel_rate": {"ads", "row_status", "sales"},
        "strict_full_loss_rate": {"ads", "row_status", "sales", "current_loss"},
    }
    price_sort = is_price_sort_field(view.sort.value)
    rank_names = (
        {"ads", "row_status", "costs"}
        if price_sort
        else ranking_dependencies.get(view.sort.value, set(queries))
    ) | {"fees"}
    facts = _query_reader.read_batch(
        session, {name: query for name, query in queries.items() if name in rank_names}
    )
    maps = {
        name: {int(row["spu_pk"]): row for row in facts.get(name, [])}
        for name in ("ads", "sales", "row_status", "refunds", "current_loss")
    }
    costs = _context._costs_from_prices(
        purchase_prices_from_rows(facts.get("costs", [])), pks
    )
    estimates = _context._fee_estimates_from_rows(facts.get("fees", []))
    shop_fees = {}
    for cat in cats:
        shop_pk = int(cat["shop_pk"])
        if shop_pk not in shop_fees:
            shop_fees[shop_pk] = _context._resolve_shop_fee(
                shop_pk, shop_name=cat["shop_name"], estimates=estimates,
                fresh_before=calculated_at.astimezone(REPORTING_TIMEZONE).date()
                - timedelta(days=_context.MAX_ESTIMATE_AGE_DAYS),
            )

    def make_row(cat: Mapping[str, Any]) -> dict[str, Any]:
        pk = int(cat["spu_pk"])
        unit_cost, cost_source = costs.get(pk, (_context.K1_DEFAULT_CNY, "DEFAULT_K1"))
        formula = _formula(
            ad=maps["ads"].get(pk, {}),
            sales=maps["sales"].get(pk, {}),
            status=maps["row_status"].get(pk, {}),
            refunds=maps["refunds"].get(pk, {}),
            loss=maps["current_loss"].get(pk, {}),
            unit_cost=unit_cost,
            fx=fx,
            fee_rate=shop_fees[int(cat["shop_pk"])].fee_rate,
        )
        return {
            **{
                key: cat[key]
                for key in ("spu_pk", "spu_id", "title", "status", "main_image_url")
            },
            **({"shop_id": cat["shop_id"], "shop_name": cat["shop_name"]} if scope.shop_pk is None else {}),
            "spend": formula.spend_cny,
            "ad_system_actual_roi": formula.ad_system_actual_roi,
            "ad_system_breakeven_roi": formula.ad_system_breakeven_roi,
            "ad_system_breakeven_roi_status": "estimated_known_costs",
            "total_orders": formula.total_orders,
            "net_profit": formula.net_profit_cny,
            "effective_order_count": formula.effective_order_count,
            "strict_full_loss_rate": formula.strict_full_loss_rate,
            "cancel_rate": formula.cancel_rate,
            "effective_sales": formula.effective_sales_cny,
            "profit_status": _profit_status(formula.net_profit_cny),
            "uses_default_unit_cost": cost_source == "DEFAULT_K1",
            # Ranking-only: roi_real remains a supported saved/default sort.
            "roi_real": formula.roi_real,
        }

    eligible = [
        cat
        for cat in cats
        if keep_idle
        or int(cat["spu_pk"]) in maps["ads"]
        or int(cat["spu_pk"]) in maps["row_status"]
    ]
    rows = [make_row(cat) for cat in eligible]

    # The delivery filter narrows the row set itself, so the current campaign
    # state is read once for every candidate SPU before ranking. The page
    # enrichment below then reuses the same snapshots instead of asking again.
    ad_status_snapshots: dict[int, list[dict[str, Any] | None]] | None = None
    if ad_delivery != "all" and rows:
        status_rows = _query_reader.read_batch(
            session,
            {
                "ad_status": ReadQuery(
                    _sql._SQL_ROI_AD_STATUS,
                    {
                        **common,
                        "selected_pks": [int(row["spu_pk"]) for row in rows],
                    },
                )
            },
        )["ad_status"]
        ad_status_snapshots = _ad_status_snapshots(status_rows)
        rows = [
            row
            for row in rows
            if ad_delivery_filter_matches(
                spu_ad_delivery_view(
                    ad_status_snapshots.get(int(row["spu_pk"]), [])
                )["code"],
                ad_delivery,
            )
        ]

    def prices(selected: list[int]) -> PriceStatsOverview:
        request = PriceStatsRequest(
            shop_pk=scope.shop_pk,
            selected_spu_pks=tuple(selected),
            window_start_utc=ws,
            window_end_exclusive_utc=we,
        )
        result = _query_reader.read_batch(
            session, {"prices": price_stats_query(request)}
        )
        return build_price_stats(
            basis=PriceStatsBasis(
                calculated_at=calculated_at,
                fx=fx,
                unit_costs_cny=costs,
                default_k1_cny=_context.K1_DEFAULT_CNY,
            ),
            request=request,
            rows=split_price_rows(result["prices"]),
        )

    price_available = scope.shop_pk is not None and bool(next(iter(preflight["price_table"][0].values())))
    price_stats = (
        prices([int(row["spu_pk"]) for row in rows])
        if price_available and price_sort and rows
        else None
    )
    ascending = view.direction is SortDirection.ASC

    def key(row: dict[str, Any]) -> tuple[bool, Decimal, Decimal, int]:
        pk = int(row["spu_pk"])
        value = (
            price_sort_value(price_stats, view.sort.value, pk)
            if price_sort
            else row[view.sort.value]
        )
        if value is None:
            return True, Decimal(0), Decimal(0), pk
        return (
            False,
            value if ascending else -value,
            -row["spend"] if ascending else row["spend"],
            pk,
        )

    rows.sort(key=key)
    page = rows[view.offset : view.offset + view.limit]
    page_pks = [int(row["spu_pk"]) for row in page]
    if page_pks:
        enrichment = {
            name: (
                ReadQuery(*effective_purchase_prices_query(page_pks))
                if name == "costs"
                else ReadQuery(
                    query.statement, {**query.params, "selected_pks": page_pks}
                )
            )
            for name, query in queries.items()
            if name not in facts
        }
        if ad_status_snapshots is None:
            enrichment["ad_status"] = ReadQuery(
                _sql._SQL_ROI_AD_STATUS,
                {**common, "selected_pks": page_pks},
            )
        page_facts = _query_reader.read_batch(session, enrichment)
        for name, by_pk in maps.items():
            by_pk.update({int(row["spu_pk"]): row for row in page_facts.get(name, [])})
        if "costs" in page_facts:
            costs.update(
                _context._costs_from_prices(
                    purchase_prices_from_rows(page_facts["costs"]), page_pks
                )
            )
        # Complete metrics are calculated only after all of this page's inputs
        # are available. The partial ranking records never leave this module.
        cat_by_pk = {int(cat["spu_pk"]): cat for cat in eligible}
        page = [make_row(cat_by_pk[pk]) for pk in page_pks]
        snapshots = (
            _ad_status_snapshots(page_facts["ad_status"])
            if ad_status_snapshots is None
            else ad_status_snapshots
        )
        for row in page:
            status = spu_ad_delivery_view(snapshots.get(int(row["spu_pk"]), []))
            row["ad_delivery"] = {"code": status["code"]}
        if price_available and not price_sort:
            price_stats = prices(page_pks)
    return ProfitabilityListing(tuple(page), len(rows), fx, price_stats)
