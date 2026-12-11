"""Private PostgreSQL implementation for the v10 SPU profitability module.

This file owns fact queries, cost resolution, normalization, global order-level
deduplication, and evidence reads.  The pure business formula lives in
``_formula_v10.py``; request-level snapshot ownership lives in ``_snapshot.py``.
HTTP routes and wire formatting are intentionally absent.

The stable ``/v2/analytics/spu-roi`` name remains only in the adapter because it
is an existing client contract.  The canonical business rubric is
``docs/business/spu-profitability.md`` v10.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import _daily, _query_reader
from tts_erp_v2.analytics.spu_profitability._assembly import (
    assemble_projection,
    shop_daily_formula_input,
    spu_window_facts_from_rows,
)
from tts_erp_v2.analytics.spu_profitability._assembly import (
    row_int as _row_int,
)
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    FormulaOutput,
    ProjectionInput,
    calculate,
    calculate_order_metrics,
    calculate_projection,
    daily_roi_ratios,
    scope_overall_ratios,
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
from tts_erp_v2.analytics.spu_profitability._projection import (
    ProjectionPolicy,
    projection_warning_codes,
)
from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery
from tts_erp_v2.analytics.spu_profitability._selection import (
    selected_spu_query,
    wide_spu_query,
)
from tts_erp_v2.analytics.spu_profitability._sql import (
    _AD_DELIVERY_NONE,
    _RESOLVED_SHOP_FACTS,
    _SQL_CURRENT_FULL_LOSS,  # noqa: F401 — re-export
    _SQL_CURRENT_FULL_LOSS_COLUMNS,  # noqa: F401 — re-export
    _SQL_ROI_AD,
    _SQL_ROI_AD_DAILY,
    _SQL_ROI_AD_STATUS,
    _SQL_ROI_DATA_WINDOW,
    _SQL_ROI_ORDER_SCOPE,
    _SQL_ROI_ORDER_SCOPE_COLUMNS,  # noqa: F401 — re-export
    _SQL_ROI_ORDER_SCOPE_DAILY,
    _SQL_ROI_ORDER_SCOPE_DAILY_SELECT_DAY,  # noqa: F401 — re-export
    _SQL_ROI_ORDER_SCOPE_FROM,  # noqa: F401 — re-export
    _SQL_ROI_ORDER_SCOPE_SELECT,  # noqa: F401 — re-export
    _SQL_ROI_PROJECTION,
    _SQL_ROI_PROJECTION_BODY,  # noqa: F401 — re-export
    _SQL_ROI_PROJECTION_DAILY,
    _SQL_ROI_PROJECTION_SCOPE_COUNTS_DAILY,
    _SQL_ROI_PROJECTION_TAIL,  # noqa: F401 — re-export
    _SQL_ROI_REFUND_SCOPE,
    _SQL_ROI_REFUND_SCOPE_DAILY,
    _SQL_ROI_REFUND_SCOPE_FROM,  # noqa: F401 — re-export
    _SQL_ROI_REFUNDS,
    _SQL_ROI_REFUNDS_COLUMNS,  # noqa: F401 — re-export
    _SQL_ROI_REFUNDS_DAILY,
    _SQL_ROI_REFUNDS_DAILY_SELECT_DAY,  # noqa: F401 — re-export
    _SQL_ROI_REFUNDS_FROM,  # noqa: F401 — re-export
    _SQL_ROI_REFUNDS_SELECT,  # noqa: F401 — re-export
    _SQL_ROI_ROW_STATUS,
    _SQL_ROI_ROW_STATUS_DAILY,
    _SQL_ROI_SALES,
    _SQL_ROI_SALES_AGGREGATES,  # noqa: F401 — re-export
    _SQL_ROI_SALES_BODY,  # noqa: F401 — re-export
    _SQL_ROI_SALES_DAILY,
    _SQL_ROI_SALES_DAILY_DAY_COLUMN,  # noqa: F401 — re-export
    _SQL_ROI_SALES_DAILY_SELECT_DAY,  # noqa: F401 — re-export
    _SQL_ROI_SALES_DAILY_SO_JOIN,  # noqa: F401 — re-export
    _SQL_ROI_SALES_LINES_FROM,  # noqa: F401 — re-export
    _SQL_ROI_SALES_LINES_TAIL,  # noqa: F401 — re-export
    _SQL_ROI_SALES_SELECT,  # noqa: F401 — re-export
    _SQL_ROI_UNATTRIBUTED,
    _SQL_ROI_WINDOW,
    _SQL_SHOP_DAILY_FULL_LOSS,
    _SQL_SHOP_DAILY_PROJECTION,
    _SQL_SHOP_DAILY_REVENUE,
    _SQL_SHOP_FEE_RATES,
    _SQL_SHOP_FEE_TABLE_EXISTS,
)
from tts_erp_v2.analytics.spu_profitability._types import (
    DailyNetProfit,
    DailyProfitAndRoi,
    DailyRoi,
    DailyRoiComponents,
    FormulaConstants,
    FormulaStatus,
    FxBasis,
    FxRateUnavailable,
    ProfitabilityBasis,
    ProfitabilityOverview,
    ProfitabilityTotals,
    ProfitScope,
    ProjectionBasis,
    ProjectionStatus,
    ShopDailyScopeCounts,
    ShopFeeRateEntry,
    ShopFeeRateEstimate,
    SpuDailyFacts,
    SpuFormulaConstants,
    SpuProfitability,
    SpuSelection,
)
from tts_erp_v2.commerce.shop_access import (
    authorized_shop_clause,
    require_authorized_shop,
)
from tts_erp_v2.db.constants import (
    PAID_SALES_ORDER_STATUSES,
    SHOP_FEE_RATE_CALCULATION_VERSION,
)
from tts_erp_v2.fx.rates import load_rate_map
from tts_erp_v2.plugin.ads.campaign_status import (
    spu_ad_delivery_view,
)
from tts_erp_v2.reporting.purchase_cost import (
    DEFAULT_PURCHASE_UNIT_COST_CNY,
    PurchasePrice,
    effective_purchase_prices_query,
    load_effective_purchase_prices,
    purchase_prices_from_rows,
)

log = logging.getLogger(__name__)

# ═════════════════════════════════════════════════════════════════════
# §3.1 模块抽取：常量（口径见 dashboard §4 + D9/D10 实测重定）
# ═════════════════════════════════════════════════════════════════════

# K1 默认 = 40 CNY/件（D1 拍板：原 K1=30 作废；≈ $5.95/件 @0.148823）
K1_DEFAULT_CNY = DEFAULT_PURCHASE_UNIT_COST_CNY
# 平台佣金基线 r̂（dashboard D10 2026-09-06 实测重定）
# 2026-09-29 起为兜底值：reporting.shop_fee_rate_estimates 有当前口径实测行的
# 店铺使用近 180 天费率；analytics.shop_fee_rate 每 24h 重算。无新鲜实测样本
# 的店铺回退此基线。
FEE_RATE_BASELINE = Decimal("0.308")

_RATE_Q8 = Decimal("0.00000001")

# 售后/case 完结状态白名单（与旧实现一致）
_CASE_COMPLETED_STATUSES = (
    "CANCELLATION_REQUEST_COMPLETE",
    "RETURN_OR_REFUND_REQUEST_COMPLETE",
)

_TRACK_ACTION_CODE_OVERSEAS = 38301  # "Arrived in destination country/region"
_TRACK_ACTION_CODE_RETURNED_TO_SELLER = 80101
_TRACK_ACTION_CODE_DELIVERED = 50101  # "Your package was delivered!"
_DELIVERY_TERMINAL_ORDER_STATUSES = ("DELIVERED", "COMPLETED")
_DELIVERY_TERMINAL_SHIPMENT_STATUSES = ("DELIVERED",)





#: 店铺费率快照的最大有效期（天）。超过即视为过期并回退全局基线 —— job 长
#: 期未跑时不应继续用陈旧费率估算未结算净额。
MAX_ESTIMATE_AGE_DAYS = 7


# ═════════════════════════════════════════════════════════════════════
# 工具函数
# ═════════════════════════════════════════════════════════════════════


def _resolve_fx_basis(sess: Session) -> FxBasis:
    """Load the mandatory database FX snapshot used by one calculation."""
    rm = load_rate_map(sess, base_code="USD")
    if rm is None or not {"VND", "CNY"} <= set(rm.rates):
        raise FxRateUnavailable(
            "USD exchange-rate snapshot must contain both VND and CNY"
        )
    cny_rate = rm.rates["CNY"]
    vnd_rate = rm.rates["VND"]
    if (
        not cny_rate.is_finite()
        or not vnd_rate.is_finite()
        or cny_rate <= 0
        or vnd_rate <= 0
    ):
        raise FxRateUnavailable(
            "USD exchange-rate snapshot must contain finite positive rates"
        )
    cny_usd = (Decimal(1) / cny_rate).quantize(_RATE_Q8, rounding=ROUND_HALF_UP)
    return FxBasis(
        snapshot_id=rm.snapshot_id,
        usd_cny=cny_rate,
        cny_usd=cny_usd,
        usd_vnd=vnd_rate,
        as_of=rm.upstream_last_update,
    )


def _vnd_per_cny(fx: FxBasis) -> Decimal:
    """VND per CNY of one FX snapshot.

    Same expression (and therefore the same Decimal) as the second element of
    :func:`_resolve_conversion_rates`, so a caller that already resolved the
    snapshot can reuse it without reading the FX tables again.
    """
    return fx.usd_vnd / fx.usd_cny


def _resolve_conversion_rates(sess: Session) -> tuple[Decimal, Decimal]:
    """Return exact USD→CNY and VND-per-CNY rates from one snapshot."""
    basis = _resolve_fx_basis(sess)
    return basis.usd_cny, _vnd_per_cny(basis)


def _shop_reporting_timezone(
    sess: Session, *, shop_pk: int | None
) -> tzinfo:
    """Use the Vietnam calendar for every scope, retaining shop authorization."""
    if shop_pk is not None:
        require_authorized_shop(sess, shop_pk=shop_pk)
    return REPORTING_TIMEZONE


def _window_dates(
    w_start: date | None,
    w_end: date | None,
    reporting_timezone: tzinfo = REPORTING_TIMEZONE,
) -> tuple[datetime | None, datetime | None]:
    """Convert inclusive local dates to half-open UTC timestamp bounds."""
    ws_dt = (
        datetime.combine(w_start, time.min, tzinfo=reporting_timezone).astimezone(UTC)
        if w_start
        else None
    )
    we_dt = (
        datetime.combine(
            w_end + timedelta(days=1), time.min, tzinfo=reporting_timezone
        ).astimezone(UTC)
        if w_end
        else None
    )
    return ws_dt, we_dt


def _ad_window_dates(
    w_start: date | None, w_end: date | None
) -> tuple[date | None, date | None]:
    """Return inclusive UI dates as half-open DATE bounds for daily ad facts."""
    return w_start, w_end + timedelta(days=1) if w_end else None


def _spu_pk_exists(sess: Session, spu_pk: int) -> bool:
    row = sess.execute(
        text(
            "SELECT 1 FROM commerce.products_spu p JOIN commerce.shops s ON s.id = p.shop_pk "
            "WHERE p.id = :pk AND " + authorized_shop_clause("s")
        ),
        {"pk": spu_pk},
    ).first()
    return row is not None


def _load_shop_fee_estimates(
    sess: Session,
) -> dict[int, ShopFeeRateEstimate]:
    """加载每店最新费率快照：``{shop_pk: ShopFeeRateEstimate}``。

    表不存在（迁移未跑）时按空 map 处理，全量回退全局基线 —— 读路径不因
    快照表缺失而失败（存在性用 ``to_regclass`` 探测，不走异常）。
    """
    if not sess.execute(_SQL_SHOP_FEE_TABLE_EXISTS).scalar():
        log.warning(
            "reporting.shop_fee_rate_estimates missing (migration not applied?); "
            "falling back to baseline %s",
            FEE_RATE_BASELINE,
        )
        return {}
    rows = (
        sess.execute(
            _SQL_SHOP_FEE_RATES,
            {"calculation_version": SHOP_FEE_RATE_CALCULATION_VERSION},
        )
        .mappings()
        .all()
    )
    return _fee_estimates_from_rows(rows)


def _fee_estimates_from_rows(
    rows: Sequence[Mapping[str, Any]],
) -> dict[int, ShopFeeRateEstimate]:
    # 这里不再套 int()：列值是 psycopg 直接返回的 Python int/Decimal，
    # 多余的类型转换还会触发 pi-lens 的 unchecked-throwing-call-python。
    return {
        r["shop_pk"]: ShopFeeRateEstimate(
            calculated_on=r["calculated_on"],
            calculated_at=r["calculated_at"],
            lookback_days=r["lookback_days"],
            fee_rate=Decimal(r["fee_rate"]),
            kept_order_count=r["kept_order_count"],
            kept_line_gmv=Decimal(r["kept_line_gmv"]),
            window_line_gmv=Decimal(r["window_line_gmv"]),
            kept_share=Decimal(r["kept_share"]),
            total_fee=Decimal(r["total_fee"]),
            currency=r["currency"],
        )
        for r in rows
    }


def _resolve_shop_fee(
    shop_pk: int,
    *,
    shop_name: str | None,
    estimates: dict[int, ShopFeeRateEstimate],
    fresh_before: date,
) -> ShopFeeRateEntry:
    """解析单店费率：未过期实测快照 > 全局基线。"""
    estimate = estimates.get(shop_pk)
    if estimate is not None and estimate.calculated_on >= fresh_before:
        return ShopFeeRateEntry(
            shop_pk=shop_pk,
            shop_name=shop_name,
            fee_rate=estimate.fee_rate,
            source="shop_estimate",
            estimate=estimate,
        )
    return ShopFeeRateEntry(
        shop_pk=shop_pk,
        shop_name=shop_name,
        fee_rate=FEE_RATE_BASELINE,
        source="baseline",
        fallback_reason="no_estimate" if estimate is None else "stale_estimate",
    )


# ═════════════════════════════════════════════════════════════════════
# 成本批量解析
# ═════════════════════════════════════════════════════════════════════




@dataclass
class ShopDailyProfitInputs:
    net_revenue: Decimal = Decimal(0)
    cancelled_full_loss_cost: Decimal = Decimal(0)
    missing_loss_quantities: int = 0
    projected_net_revenue: Decimal | None = None


def shop_daily_profit_inputs(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime,
    vnd_per_cny: Decimal, reporting_tz: tzinfo,
    include_projection: bool = False,
) -> dict[date | None, ShopDailyProfitInputs]:
    """Reuse the sales and terminal full-loss classifiers for cockpit money."""
    from ._formula_v10 import unsettled_net

    if scope.shop_pk is None:
        raise ValueError("shop daily profit inputs require a shop")
    catalog = _wide_scope_catalog(sess, scope)
    if not catalog:
        return {}
    ws, we = _window_dates(scope.start_date, scope.end_date, reporting_tz)
    fee_entry = _resolve_shop_fee(
        scope.shop_pk, shop_name=None, estimates=_load_shop_fee_estimates(sess),
        fresh_before=calculated_at.astimezone(REPORTING_TIMEZONE).date()
        - timedelta(days=MAX_ESTIMATE_AGE_DAYS),
    )
    fee = fee_entry.fee_rate
    selected_pks = [int(c["spu_pk"]) for c in catalog]
    params = _daily_projection_params(
        selected_pks=selected_pks, reporting_tz=reporting_tz, ws_dt=ws, we_dt=we,
        body_ws_dt=ws, body_we_dt=we, calculated_at=calculated_at,
    )
    params["resolved_shop_pk"] = scope.shop_pk
    queries = {
        "sales": ReadQuery(_SQL_SHOP_DAILY_REVENUE, params),
        "losses": ReadQuery(_SQL_SHOP_DAILY_FULL_LOSS, params),
        "costs": ReadQuery(*effective_purchase_prices_query(selected_pks, manual_only=True)),
    }
    if include_projection:
        # The mature sample stays independent of the requested chart dates.
        # Read both ranges in one statement, never one engine query per day.
        projection_params = {
            **params,
            "ws": min(ws, params["projection_sample_start"]) if ws else None,
            "we": max(we, params["projection_sample_end"]) if we else None,
        }
        queries["projection"] = ReadQuery(_SQL_SHOP_DAILY_PROJECTION, projection_params)
    rows = _query_reader.read_batch(sess, queries)
    costs = _costs_from_prices(purchase_prices_from_rows(rows["costs"]), selected_pks)
    result: dict[date | None, ShopDailyProfitInputs] = defaultdict(ShopDailyProfitInputs)
    for r in rows["sales"]:
        net = Decimal(r["settled_net_vnd"] or 0) / vnd_per_cny + unsettled_net(
            Decimal(r["unsettled_sales_vnd"] or 0), Decimal(r["confirmed_unsettled_refund_vnd"] or 0),
            fee, vnd_per_cny)
        result[r["report_day"]].net_revenue += net
    for r in rows["losses"]:
        quantity = r["full_loss_cancelled_qty"]
        missing = r["full_loss_cancelled_missing_qty"]
        if quantity or missing:
            day = result[r["report_day"]]
            day.cancelled_full_loss_cost += quantity * costs[int(r["spu_pk"])][0]
            day.missing_loss_quantities += missing
    if include_projection:
        _shop_daily_forecasts(
            result, rows=rows, catalog=catalog, costs=costs,
            fee_entry=fee_entry, vnd_per_cny=vnd_per_cny,
        )
    return dict(result)


def _shop_daily_forecasts(
    result: dict[date | None, ShopDailyProfitInputs], *,
    rows: dict[str, list[dict[str, Any]]], catalog: Sequence[Mapping[str, Any]],
    costs: dict[int, tuple[Decimal, str]], fee_entry: ShopFeeRateEntry,
    vnd_per_cny: Decimal,
) -> None:
    """Apply the window's projection owner to each day with one shared sample."""
    sample_by_spu: dict[int | None, dict[str, Any]] = defaultdict(lambda: defaultdict(Decimal))
    projection_by_day: dict[date | None, dict[int | None, dict[str, Any]]] = defaultdict(dict)
    for row in rows["projection"]:
        pk = row["spu_pk"]
        projection_by_day[row["report_day"]][pk] = row
        for key, value in row.items():
            if key.startswith("projection_"):
                sample_by_spu[pk][key] += value or 0
    sales_by_day: dict[date | None, dict[int, dict[str, Any]]] = defaultdict(dict)
    losses_by_day: dict[date | None, dict[int, dict[str, Any]]] = defaultdict(dict)
    for row in rows["sales"]:
        sales_by_day[row["report_day"]][row["spu_pk"]] = row
    for row in rows["losses"]:
        losses_by_day[row["report_day"]][row["spu_pk"]] = row
    empty_projection = {
        key: 0 for key in (rows["projection"][0] if rows["projection"] else {})
        if key not in {"spu_pk", "report_day"}
    }
    catalog_by_pk = {int(cat["spu_pk"]): cat for cat in catalog}

    # Only dates from the original sales/loss read are chart targets. Mature
    # sample-only dates outside that range must not extend the chart.
    for day, inputs in result.items():
        # Zero-activity catalog entries add no current money or forecast
        # targets. Keep the complete mature sample through the distinct scope
        # counts below, without recalculating every catalog SPU for every day.
        active_pks = (
            sales_by_day[day].keys() | losses_by_day[day].keys()
            | (projection_by_day[day].keys() - {None})
        )
        daily_catalog = [catalog_by_pk[pk] for pk in sorted(pk for pk in active_pks if pk is not None)]
        formulas = {}
        projection_map = {}
        for cat in daily_catalog:
            pk = int(cat["spu_pk"])
            sales = sales_by_day[day].get(pk, {})
            loss = losses_by_day[day].get(pk, {})
            formulas[pk] = calculate(
                shop_daily_formula_input(
                    sales=sales,
                    full_loss=loss,
                    unit_cost_cny=costs[pk][0],
                    vnd_per_cny=vnd_per_cny,
                    fee_rate=fee_entry.fee_rate,
                )
            )
            # Sample-only SPUs contribute observations with zero target facts.
            if empty_projection:
                projection_map[pk] = {
                    **empty_projection, **projection_by_day[day].get(pk, {}),
                    **sample_by_spu[pk],
                }
        fields = _projection_scope_aggregate(
            cats=daily_catalog, current_by_spu=formulas,
            shop_fee={fee_entry.shop_pk: fee_entry}, vnd_per_cny=vnd_per_cny,
            projection_map=projection_map,
            projection_counts_row={**projection_by_day[day].get(None, {}), **sample_by_spu[None]},
        )
        inputs.projected_net_revenue = fields["projected_net_revenue"]


def _resolve_costs_batch(
    sess: Session, spu_pks: list[int]
) -> dict[int, tuple[Decimal, str]]:
    """批量读取统一采购价；缺价时保留现有 40 CNY/件估算兜底。"""
    if not spu_pks:
        return {}
    return _costs_from_prices(load_effective_purchase_prices(sess, spu_pks), spu_pks)


def _costs_from_prices(
    prices: Mapping[int, PurchasePrice],
    spu_pks: list[int],
) -> dict[int, tuple[Decimal, str]]:
    out = {pk: (price.unit_cost, "PURCHASE_PRICE") for pk, price in prices.items()}

    for pk in spu_pks:
        if pk not in out:
            out[pk] = (K1_DEFAULT_CNY, "DEFAULT_K1")

    return out


# ═════════════════════════════════════════════════════════════════════
# 主表查询 + 计算（§2/§3.3 公式）
# ═════════════════════════════════════════════════════════════════════


#: 合并投影语句的全范围行（spu_pk 为空）提供的 scope 计数列。
#: 与旧 _SQL_ROI_PROJECTION_SCOPE_COUNTS 的输出列逐条同名同义，顺序即旧顺序；
#: 只暴露这些列，合并前后消费者的键集合与取值类型完全一致。
_PROJECTION_SCOPE_COUNT_COLUMNS = (
    "projection_basis_order_count",
    "projection_terminal_basis_order_count",
    "projection_terminal_full_loss_order_count",
    "projection_completed_basis_order_count",
    "projection_completed_full_loss_order_count",
    "projection_delivered_basis_order_count",
    "projection_delivered_full_loss_order_count",
    "current_strict_full_loss_order_count",
    "current_strict_full_loss_qty",
    "current_strict_full_loss_cancelled_qty",
    "unsettled_order_count",
    "full_loss_exposure_unsettled_order_count",
    "confirmed_unsettled_full_loss_order_count",
    "confirmed_full_loss_exposure_order_count",
    "unresolved_unsettled_order_count",
    "unresolved_full_loss_exposure_order_count",
)


def _projection_scope_counts(
    rows: Iterable[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Pick the all-scope row out of the merged projection read.

    ``_SQL_ROI_PROJECTION`` groups by ``GROUPING SETS ((spu_pk), ())``: the
    per-SPU rows keep their SPU and the all-scope row has ``spu_pk IS NULL``.
    That row carries the same counters the old standalone scope-counts
    statement produced, so only the columns that statement exposed are
    returned and the consumer sees the same keys, values and types as before.
    """
    for row in rows:
        if row["spu_pk"] is None:
            return {name: row[name] for name in _PROJECTION_SCOPE_COUNT_COLUMNS}
    return None


def _projection_scope_aggregate(
    *,
    cats: list[dict[str, Any]],
    current_by_spu: dict[int, FormulaOutput],
    shop_fee: dict[int, ShopFeeRateEntry],
    vnd_per_cny: Decimal,
    projection_map: Mapping[int, Mapping[str, Any]],
    projection_counts_row: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Aggregate the full selection using already-read facts and current formulas.

    Mature sample facts stay independent in ``projection_map`` while current
    facts and unsettled forecast targets follow the reporting dates. SPUs with
    no current activity still contribute to the mature sample.
    """
    int_fields = {
        "projection_basis_order_count",
        "projection_basis_qty",
        "projection_terminal_basis_order_count",
        "projection_terminal_full_loss_order_count",
        "projection_terminal_full_loss_qty",
        "projection_completed_basis_order_count",
        "projection_completed_full_loss_order_count",
        "projection_delivered_basis_order_count",
        "projection_delivered_full_loss_order_count",
        "unsettled_order_count",
        "confirmed_unsettled_full_loss_order_count",
        "unresolved_unsettled_order_count",
        "full_loss_exposure_unsettled_order_count",
        "confirmed_full_loss_exposure_order_count",
        "unresolved_full_loss_exposure_order_count",
    }
    sum_fields = {
        name: (0 if name in int_fields else Decimal(0))
        for name in ProjectionInput.__dataclass_fields__
    }
    sum_fields.update(
        {
            "confirmed_unsettled_full_loss_qty": Decimal(0),
            "confirmed_full_loss_exposure_qty": Decimal(0),
            "unresolved_unsettled_qty": Decimal(0),
            "unresolved_full_loss_exposure_qty": Decimal(0),
            "projection_basis_qty": Decimal(0),
            "projection_terminal_full_loss_qty": Decimal(0),
            "projection_basis_sales_cny": Decimal(0),
            "projection_basis_refund_amount_cny": Decimal(0),
            "projection_terminal_basis_sales_cny": Decimal(0),
            "projection_terminal_full_loss_sales_cny": Decimal(0),
        }
    )
    extra = {
        "full_loss_exposure_unsettled_sales_cny": Decimal(0),
        "confirmed_unsettled_refund_amount_cny": Decimal(0),
        "confirmed_full_loss_exposure_refund_amount_cny": Decimal(0),
        "unresolved_unsettled_sales_cny": Decimal(0),
    }

    for cat in cats:
        pk = int(cat["spu_pk"])
        # 原始投影行 → ProjectionInput 的转换由 _assembly 单一所有；
        # scope 口径只是把逐 SPU 输入求和后走同一个纯公式。
        assembled = assemble_projection(
            projection_map.get(pk),
            formula=current_by_spu[pk],
            fee_rate=shop_fee[int(cat["shop_pk"])].fee_rate,
            vnd_per_cny=vnd_per_cny,
        )
        for name in sum_fields:
            sum_fields[name] += getattr(assembled.input, name)
        extra["full_loss_exposure_unsettled_sales_cny"] += (
            assembled.full_loss_exposure_unsettled_sales_cny
        )
        extra["confirmed_unsettled_refund_amount_cny"] += (
            assembled.confirmed_unsettled_refund_amount_cny
        )
        extra["confirmed_full_loss_exposure_refund_amount_cny"] += (
            assembled.confirmed_full_loss_exposure_refund_amount_cny
        )
        extra["unresolved_unsettled_sales_cny"] += (
            assembled.unresolved_unsettled_sales_cny
        )

    if projection_counts_row is not None:
        for name in int_fields:
            if name in projection_counts_row:
                sum_fields[name] = _row_int(projection_counts_row[name])

    projection = calculate_projection(
        ProjectionInput(**cast(dict[str, Any], sum_fields))
    )
    fields_out: dict[str, Any] = {
        "projection_status": projection.status,
        "projection_basis_order_count": sum_fields["projection_basis_order_count"],
        "projection_basis_qty": int(sum_fields["projection_basis_qty"]),
        "projection_basis_sales": sum_fields["projection_basis_sales_cny"],
        "projection_basis_refund_amount": sum_fields[
            "projection_basis_refund_amount_cny"
        ],
        "projection_terminal_basis_order_count": sum_fields[
            "projection_terminal_basis_order_count"
        ],
        "projection_terminal_basis_sales": sum_fields[
            "projection_terminal_basis_sales_cny"
        ],
        "projection_terminal_full_loss_sales": sum_fields[
            "projection_terminal_full_loss_sales_cny"
        ],
        "projection_terminal_full_loss_order_count": sum_fields[
            "projection_terminal_full_loss_order_count"
        ],
        "projection_terminal_full_loss_qty": int(
            sum_fields["projection_terminal_full_loss_qty"]
        ),
        "projection_completed_basis_order_count": sum_fields[
            "projection_completed_basis_order_count"
        ],
        "projection_completed_full_loss_order_count": sum_fields[
            "projection_completed_full_loss_order_count"
        ],
        "projection_delivered_basis_order_count": sum_fields[
            "projection_delivered_basis_order_count"
        ],
        "projection_delivered_full_loss_order_count": sum_fields[
            "projection_delivered_full_loss_order_count"
        ],
        "unsettled_order_count": sum_fields["unsettled_order_count"],
        "delivered_unsettled_order_count": max(
            0,
            sum_fields["unsettled_order_count"]
            - sum_fields["full_loss_exposure_unsettled_order_count"],
        ),
        "full_loss_exposure_unsettled_order_count": sum_fields[
            "full_loss_exposure_unsettled_order_count"
        ],
        "full_loss_exposure_unsettled_sales": extra[
            "full_loss_exposure_unsettled_sales_cny"
        ],
        "confirmed_full_loss_exposure_order_count": sum_fields[
            "confirmed_full_loss_exposure_order_count"
        ],
        "confirmed_full_loss_exposure_qty": int(
            sum_fields["confirmed_full_loss_exposure_qty"]
        ),
        "confirmed_full_loss_exposure_refund_amount": extra[
            "confirmed_full_loss_exposure_refund_amount_cny"
        ],
        "unresolved_unsettled_order_count": sum_fields[
            "unresolved_unsettled_order_count"
        ],
        "unresolved_full_loss_exposure_order_count": sum_fields[
            "unresolved_full_loss_exposure_order_count"
        ],
        "unresolved_unsettled_qty": int(sum_fields["unresolved_unsettled_qty"]),
        "unresolved_full_loss_exposure_qty": int(
            sum_fields["unresolved_full_loss_exposure_qty"]
        ),
        "unresolved_unsettled_sales": extra["unresolved_unsettled_sales_cny"],
        "confirmed_unsettled_refund_amount": extra[
            "confirmed_unsettled_refund_amount_cny"
        ],
        "confirmed_unsettled_full_loss_order_count": sum_fields[
            "confirmed_unsettled_full_loss_order_count"
        ],
        "confirmed_unsettled_full_loss_qty": int(
            sum_fields["confirmed_unsettled_full_loss_qty"]
        ),
        "projection_refund_amount_rate": projection.refund_amount_rate,
        "completed_full_loss_rate": projection.completed_full_loss_rate,
        "delivered_full_loss_rate": projection.delivered_full_loss_rate,
        "projected_future_refund_amount": projection.projected_future_refund_amount_cny,
        "projected_terminal_refund_amount": projection.projected_terminal_refund_amount_cny,
        "projected_future_full_loss_order_count": projection.projected_future_full_loss_order_count,
        "projected_future_full_loss_qty": projection.projected_future_full_loss_qty,
        "projected_terminal_full_loss_qty": projection.projected_terminal_full_loss_qty,
        "projected_full_loss_cost": projection.projected_full_loss_cost_cny,
        "projected_unsettled_net": projection.projected_unsettled_net_cny,
        "projected_net_revenue": projection.projected_net_revenue_cny,
        "projected_net_profit": projection.projected_net_profit_cny,
        "projected_roi_real": projection.projected_roi_real,
        "projected_roi_breakeven": projection.projected_roi_breakeven,
        "projected_nc_prime": projection.projected_nc_prime_cny,
        "projected_cogs_kept": projection.projected_cogs_kept_cny,
        "projected_ad_gmv": projection.projected_ad_gmv_cny,
        "projected_ad_system_actual_roi": projection.projected_ad_system_actual_roi,
        "projected_ad_system_max_ad_spend": projection.projected_ad_system_max_ad_spend_cny,
        "projected_ad_system_breakeven_roi": projection.projected_ad_system_breakeven_roi,
    }
    return fields_out




def _query_spu_roi(
    sess: Session,
    *,
    q: str | None,
    shop_pk: int | None,
    selection: SpuSelection,
    active_only: bool,
    include_without_activity: bool,
    sort_field: str,
    ascending: bool,
    limit: int,
    offset: int,
    calculated_at: datetime,
    delisted_only: bool = False,
    only_spu_pk: int | None = None,
    w_start: date | None = None,
    w_end: date | None = None,
    projection_lookback_days: int = 30,
    tiktok_only: bool = False,
    wide_totals: bool = True,
    manual_costs_only: bool = False,
    resolve_shop_lines: bool = False,
) -> ProfitabilityOverview:
    # 逐店使用未过期实测费率，无可用快照时回退全局基线。
    fee_fresh_before = (
        calculated_at.astimezone(REPORTING_TIMEZONE).date()
        - timedelta(days=MAX_ESTIMATE_AGE_DAYS)
    )
    fx_basis = _resolve_fx_basis(sess)
    fx_usd_cny = fx_basis.usd_cny
    fx_usd_vnd = fx_basis.usd_vnd
    vnd_per_cny = fx_usd_vnd / fx_usd_cny
    catalog_q = q if shop_pk is None else None
    preflight_queries = {
        "fee_table": ReadQuery(_SQL_SHOP_FEE_TABLE_EXISTS, {}),
        "catalog": selected_spu_query(
            selection=selection,
            shop_pk=shop_pk,
            catalog_search=catalog_q,
            active_only=active_only,
            delisted_only=delisted_only,
            platform="tiktok" if tiktok_only else None,
        ),
        # 大盘集合的目录读：同店铺、同授权范围，不带任何目录过滤。
        # 大盘集合的目录读：同店铺、同授权范围，不带任何目录过滤。
        # 内部批量调用方只消费明细行，可以关掉它让事实查询保持批次边界。
        **(
            {"wide_catalog": wide_spu_query(shop_pk=shop_pk, only_spu_pk=only_spu_pk, platform="tiktok" if tiktok_only else None)}
            if wide_totals
            else {}
        ),
    }
    if shop_pk is not None:
        preflight_queries["price_table"] = price_stats_capability_query()
        preflight_queries["shop"] = ReadQuery(
            text(
                "SELECT s.id FROM commerce.shops s WHERE s.id = :shop_pk AND "
                + authorized_shop_clause("s")
            ),
            {"shop_pk": shop_pk},
        )
    elif only_spu_pk is not None:
        preflight_queries["shop"] = ReadQuery(
            text(
                "SELECT s.id FROM commerce.products_spu p "
                "JOIN commerce.shops s ON s.id = p.shop_pk WHERE p.id = :spu_pk AND "
                + authorized_shop_clause("s")
            ),
            {"spu_pk": only_spu_pk},
        )
    preflight = _query_reader.read_batch(sess, preflight_queries)
    shop_rows = preflight.get("shop", [])
    if shop_pk is not None and not shop_rows:
        require_authorized_shop(sess, shop_pk=shop_pk)
    reporting_timezone = REPORTING_TIMEZONE
    fee_table_available = bool(next(iter(preflight["fee_table"][0].values())))
    price_table_available = shop_pk is not None and bool(
        next(iter(preflight["price_table"][0].values()))
    )
    if not fee_table_available:
        log.warning(
            "reporting.shop_fee_rate_estimates missing (migration not applied?); falling back to baseline %s",
            FEE_RATE_BASELINE,
        )
    ws_dt, we_dt = _window_dates(w_start, w_end, reporting_timezone)
    projection_policy = ProjectionPolicy(lookback_days=projection_lookback_days)
    projection_window = projection_policy.window(calculated_at, reporting_timezone)
    projection_sample_start, projection_sample_end = _window_dates(
        projection_window.sample_start,
        projection_window.sample_end,
        reporting_timezone,
    )
    _, projection_as_of_end = _window_dates(
        projection_window.as_of,
        projection_window.as_of,
        reporting_timezone,
    )
    ad_start, ad_end = _ad_window_dates(w_start, w_end)
    paid_statuses = list(PAID_SALES_ORDER_STATUSES)
    st0, st1 = _CASE_COMPLETED_STATUSES

    cats = preflight["catalog"]
    if only_spu_pk is not None:
        cats = [cat for cat in cats if int(cat["spu_pk"]) == only_spu_pk]
    # 大盘集合的目录行：同一 shop_pk、同一授权范围，不带状态/spu_ids/focused/q
    # 过滤。授权是安全边界，不是目录过滤，所以它同样约束大盘集合。
    wide_cats = preflight["wide_catalog"] if wide_totals else cats

    # Resolve the selected relation once, then push it into every expensive fact
    # query. This keeps focused scopes bounded without duplicating formulas.
    # 明细集合（目录过滤后）与大盘集合（授权范围内全部 SPU）共用同一次事实取数：
    # 取数范围是两者并集，之后用两套筛选分别得到明细行与大盘行。
    detail_pks = {int(cat["spu_pk"]) for cat in cats}  # pi-lens-ignore: no-try-except
    selected_pks = sorted(
        detail_pks | {int(cat["spu_pk"]) for cat in wide_cats}  # pi-lens-ignore: no-try-except
    )
    selected_seller_ids = sorted(
        {str(cat["shop_id"]) for cat in cats if cat.get("shop_id")}
        | {str(cat["shop_id"]) for cat in wide_cats if cat.get("shop_id")}
    )
    common_fact_params = {
        "selected_pks": selected_pks,
        "selected_seller_ids": selected_seller_ids,
        "ws": ws_dt,
        "we": we_dt,
    }

    paid_fact_params = {
        **common_fact_params,
        "paid_statuses": paid_statuses,
        "st0": st0,
        "st1": st1,
    }
    projection_params = {
        **paid_fact_params,
        "ws": None,
        "we": None,
        "current_start": ws_dt,
        "current_end": we_dt,
        "projection_sample_start": projection_sample_start,
        "projection_sample_end": projection_sample_end,
        "projection_as_of_end": projection_as_of_end,
        "projection_target_start": ws_dt,
        "projection_target_end": we_dt,
        "delivery_terminal_order_statuses": list(_DELIVERY_TERMINAL_ORDER_STATUSES),
        "delivery_terminal_shipment_statuses": list(
            _DELIVERY_TERMINAL_SHIPMENT_STATUSES
        ),
        "delivered_action_code": _TRACK_ACTION_CODE_DELIVERED,
        "overseas_action_code": _TRACK_ACTION_CODE_OVERSEAS,
        "returned_to_seller_action_code": _TRACK_ACTION_CODE_RETURNED_TO_SELLER,
    }
    # Selection and date/FX validation are complete. These facts are independent;
    # send them together on the same read-only snapshot before doing any math.
    fact_queries = (
        {
            "ads": ReadQuery(
                _SQL_ROI_AD,
                {**common_fact_params, "ad_start": ad_start, "ad_end": ad_end},
            ),
            "ad_status": ReadQuery(_SQL_ROI_AD_STATUS, common_fact_params),
            "sales": ReadQuery(_SQL_ROI_SALES, paid_fact_params),
            "row_status": ReadQuery(
                _SQL_ROI_ROW_STATUS,
                {**paid_fact_params, "ac": _TRACK_ACTION_CODE_OVERSEAS},
            ),
            "refunds": ReadQuery(_SQL_ROI_REFUNDS, paid_fact_params),
            "projection": ReadQuery(_SQL_ROI_PROJECTION, projection_params),
        }
        if selected_pks
        else {}
    )
    if resolve_shop_lines:
        if shop_pk is None:
            raise ValueError("resolving order-line products requires a shop")
        for name, statement in _RESOLVED_SHOP_FACTS.items():
            if name in fact_queries:
                fact_queries[name] = ReadQuery(
                    statement, {**fact_queries[name].params, "resolved_shop_pk": shop_pk}
                )
    if fee_table_available:
        fact_queries["fees"] = ReadQuery(
            _SQL_SHOP_FEE_RATES,
            {"calculation_version": SHOP_FEE_RATE_CALCULATION_VERSION},
        )
    if selected_pks:
        fact_queries["costs"] = ReadQuery(
            *effective_purchase_prices_query(selected_pks, manual_only=manual_costs_only)
        )
    price_request = (
        PriceStatsRequest(
            shop_pk=shop_pk,
            selected_spu_pks=tuple(selected_pks),
            window_start_utc=ws_dt,
            window_end_exclusive_utc=we_dt,
        )
        if shop_pk is not None
        else None
    )
    if price_table_available and price_request is not None:
        fact_queries["prices"] = price_stats_query(price_request)
    facts = _query_reader.read_batch(sess, fact_queries)
    shop_fee_estimates = _fee_estimates_from_rows(facts.get("fees", []))
    # 店铺费率解析（覆写 > 实测快照 > 基线）按 shop_pk 一次性算好，行级与
    # meta 共用同一份结果，避免两处各自推导出不一致口径。
    shop_fee: dict[int, ShopFeeRateEntry] = {}
    for cat in [*cats, *wide_cats]:
        spk = cat["shop_pk"]
        if spk in shop_fee:
            continue
        shop_fee[spk] = _resolve_shop_fee(
            spk,
            shop_name=cat["shop_name"],
            estimates=shop_fee_estimates,
            fresh_before=fee_fresh_before,
        )

    ad_rows = facts.get("ads", [])
    ad_map = {
        int(r["spu_pk"]): r for r in ad_rows if r["spu_pk"] is not None
    }  # pi-lens-ignore: no-try-except

    ad_status_rows = facts.get("ad_status", [])
    linked_snapshots: dict[int, list[dict | None]] = {}
    for r in ad_status_rows:
        pk = int(r["spu_pk"])
        snapshot = (
            {
                "product_status": r["product_status"],
                "raw_primary_status": r["raw_primary_status"],
                "raw_status": r["raw_status"],
                "raw_opt_status": r["raw_opt_status"],
                "observed_at": r["observed_at"],
                "received_at": r["received_at"],
            }
            if r["observed_at"] is not None
            else None
        )
        linked_snapshots.setdefault(pk, []).append(snapshot)
    ad_delivery_map = {
        pk: spu_ad_delivery_view(snaps) for pk, snaps in linked_snapshots.items()
    }

    sales_rows = facts.get("sales", [])
    sales_map = {
        int(r["spu_pk"]): r for r in sales_rows if r["spu_pk"] is not None
    }  # pi-lens-ignore: no-try-except

    rs_rows = facts.get("row_status", [])
    rs_map = {
        int(r["spu_pk"]): r for r in rs_rows if r["spu_pk"] is not None
    }  # pi-lens-ignore: no-try-except

    refund_rows = facts.get("refunds", [])
    refund_map = {
        int(r["spu_pk"]): r for r in refund_rows if r["spu_pk"] is not None
    }  # pi-lens-ignore: no-try-except

    projection_rows = facts.get("projection", [])
    projection_map = {
        int(r["spu_pk"]): r for r in projection_rows if r["spu_pk"] is not None
    }  # pi-lens-ignore: no-try-except
    # 合并后的投影语句同时给出 per-SPU 行和一行全范围行（spu_pk 为空）；
    # scope 计数就是那一行，per-SPU 口径与全局口径因此来自同一次读取。
    projection_scope_counts_row = _projection_scope_counts(projection_rows)

    cost_map = _costs_from_prices(
        purchase_prices_from_rows(facts.get("costs", [])), selected_pks
    )
    price_stats: PriceStatsOverview | None = (
        build_price_stats(
            basis=PriceStatsBasis(
                calculated_at=calculated_at,
                fx=fx_basis,
                unit_costs_cny=cost_map,
                default_k1_cny=K1_DEFAULT_CNY,
            ),
            request=price_request,
            rows=split_price_rows(facts["prices"]),
        )
        if price_table_available and price_request is not None
        else None
    )

    all_rows: list[dict] = []
    current_by_spu: dict[int, FormulaOutput] = {}
    total_spend = Decimal(0)
    total_net_revenue_cny = Decimal(0)
    total_strict_full_loss_cost = Decimal(0)
    # 大盘集合 = 宽集合里的全部 SPU（目录过滤与活动范围都不影响它）。
    # 大盘口径（row_count 与 scope 计数）覆盖宽集合里的全部 SPU；建行仍只针对
    # 有活动的 SPU，避免为无活动 SPU 白算公式与投影。
    wide_pks = {int(cat["spu_pk"]) for cat in wide_cats}

    for cat in wide_cats:
        pk = int(cat["spu_pk"])
        ad = ad_map.get(pk)
        sales = sales_map.get(pk)
        rs = rs_map.get(pk)
        refund = refund_map.get(pk)
        projection_facts = projection_map.get(pk)
        # 已读事实行 → 规范窗口事实 → FormulaInput：装配由 _assembly 单一所有。
        facts = spu_window_facts_from_rows(
            ad=ad,
            sales=sales,
            row_status=rs,
            refunds=refund,
            full_loss=projection_facts,
        )

        # 成本解析（D1 全链）与纯 v10 公式。
        unit_cost_cny, cost_source = cost_map.get(pk, (K1_DEFAULT_CNY, "DEFAULT_K1"))
        fee_entry = shop_fee[int(cat["shop_pk"])]
        row_rate, row_fee_source = fee_entry.fee_rate, fee_entry.source
        formula = calculate(
            facts.formula_input(
                unit_cost_cny=unit_cost_cny,
                usd_cny=fx_usd_cny,
                usd_vnd=fx_usd_vnd,
                fee_rate=row_rate,
            )
        )
        current_by_spu[pk] = formula
        has_activity = (
            ad is not None
            or sales is not None
            or refund is not None
            or rs is not None
            or facts.strict_full_loss_order_count != 0
        )
        # 明细集合保留“无活动也进目录行”的旧开关；无活动的 SPU 不建行。
        if not has_activity and not (
            include_without_activity and pk in detail_pks
        ):
            continue

        # 原始投影行 → ProjectionInput → 行级投影：同样由 _assembly 单一所有。
        assembled = assemble_projection(
            projection_facts,
            formula=formula,
            fee_rate=row_rate,
            vnd_per_cny=vnd_per_cny,
        )
        proj_in = assembled.input
        projection = calculate_projection(proj_in)

        all_rows.append(
            {
                "spu_pk": pk,
                "spu_id": cat["spu_id"],
                "title": cat["title"],
                "status": cat["status"],
                "main_image_url": cat["main_image_url"],
                "shop_id": cat["shop_id"],
                "shop_name": cat["shop_name"],
                "ad_count": facts.ad_count,
                "ad_orders": facts.ad_orders,
                "spend": formula.spend_cny,
                "gmv_ad": formula.ad_gmv_cny,
                "roi_l0": formula.roi_l0,
                "ad_first_day": facts.ad_first_day,
                "ad_last_day": facts.ad_last_day,
                "ad_delivery": ad_delivery_map.get(pk) or _AD_DELIVERY_NONE,
                "order_count": facts.order_count,
                "cancelled_order_count": facts.cancelled_orders,
                "total_orders": formula.total_orders,
                "effective_order_count": formula.effective_order_count,
                "effective_order_rate": formula.effective_order_rate,
                "refund_order_count": formula.refund_order_count,
                "strict_full_loss_order_count": formula.strict_full_loss_order_count,
                "domestic_cancelled_order_count": facts.domestic_cancelled_orders,
                "overseas_cancelled_order_count": facts.overseas_cancelled_orders,
                "units_sold": facts.units_sold,
                "sales": formula.sales_cny,
                "effective_sales": formula.effective_sales_cny,
                "gmv_sales": formula.gmv_sales_cny,
                "cancel_rate": formula.cancel_rate,
                "refund_rate_qty": formula.refund_rate_qty,
                "refund_only_qty": facts.refund_only_qty,
                "refund_only_amount": formula.refund_only_cny,
                "refund_return_qty": facts.refund_return_qty,
                "refund_return_amount": formula.refund_return_cny,
                "refund_net_qty": facts.refund_only_qty + facts.refund_return_qty,
                "refund_net_amount": formula.refund_net_cny,
                "refund_rate": formula.refund_rate,
                "refund_amount_rate": formula.refund_amount_rate,
                "refund_cancelled_qty": facts.refund_cancelled_qty,
                "refund_cancelled_amount": formula.refund_cancelled_cny,
                "refund_cancelled_missing_lines": facts.refund_cancelled_missing_lines,
                "strict_full_loss_cost": formula.strict_full_loss_cost_cny,
                "net_profit": formula.net_profit_cny,
                "platform_fee": formula.platform_fee_cny,
                "roi_real": formula.roi_real,
                "roi_breakeven": formula.roi_breakeven,
                "cpa": formula.cpa_cny,
                "unit_cost_used": formula.unit_cost_cny,
                "cost_source": cost_source,
                # v7 新增字段（§4）
                "net_revenue": formula.net_revenue_cny,
                "settled_net": formula.settled_net_cny,
                "unsettled_net": formula.unsettled_net_cny,
                "settled_sales": formula.settled_sales_cny,
                "unsettled_sales": formula.unsettled_sales_cny,
                "cogs_sold": formula.cogs_sold_cny,
                "strict_full_loss_cancelled_cogs": formula.strict_full_loss_cancelled_cogs_cny,
                "cogs_total": formula.cogs_all_cny,
                "settled_order_count": facts.settled_order_count,
                "strict_full_loss_qty": facts.strict_full_loss_qty,
                "strict_full_loss_cancelled_qty": facts.strict_full_loss_cancelled_qty,
                "strict_full_loss_rate": formula.strict_full_loss_rate,
                "strict_full_loss_qty_rate": formula.strict_full_loss_qty_rate,
                "ad_system_actual_roi": formula.ad_system_actual_roi,
                "ad_system_breakeven_roi": formula.ad_system_breakeven_roi,
                "ad_system_max_ad_spend": formula.ad_system_max_ad_spend_cny,
                "ad_system_remaining_ad_spend_capacity": (
                    formula.ad_system_remaining_ad_spend_capacity_cny
                ),
                "ad_system_breakeven_roi_status": (FormulaStatus.ESTIMATED_KNOWN_COSTS),
                "fee_rate_used": row_rate,
                "fee_source": row_fee_source,
                "projection_status": projection.status,
                "projection_basis_order_count": proj_in.projection_basis_order_count,
                "projection_basis_qty": int(proj_in.projection_basis_qty),
                "projection_basis_sales": proj_in.projection_basis_sales_cny,
                "projection_basis_refund_amount": (
                    proj_in.projection_basis_refund_amount_cny
                ),
                "projection_terminal_basis_order_count": (
                    proj_in.projection_terminal_basis_order_count
                ),
                "projection_terminal_basis_sales": (
                    proj_in.projection_terminal_basis_sales_cny
                ),
                "projection_terminal_full_loss_sales": (
                    proj_in.projection_terminal_full_loss_sales_cny
                ),
                "projection_terminal_full_loss_order_count": (
                    proj_in.projection_terminal_full_loss_order_count
                ),
                "projection_terminal_full_loss_qty": int(
                    proj_in.projection_terminal_full_loss_qty
                ),
                "projection_completed_basis_order_count": (
                    proj_in.projection_completed_basis_order_count
                ),
                "projection_completed_full_loss_order_count": (
                    proj_in.projection_completed_full_loss_order_count
                ),
                "projection_delivered_basis_order_count": (
                    proj_in.projection_delivered_basis_order_count
                ),
                "projection_delivered_full_loss_order_count": (
                    proj_in.projection_delivered_full_loss_order_count
                ),
                "projection_refund_amount_rate": projection.refund_amount_rate,
                "completed_full_loss_rate": projection.completed_full_loss_rate,
                "delivered_full_loss_rate": projection.delivered_full_loss_rate,
                "unsettled_order_count": proj_in.unsettled_order_count,
                "delivered_unsettled_order_count": max(
                    0,
                    proj_in.unsettled_order_count
                    - proj_in.full_loss_exposure_unsettled_order_count,
                ),
                "full_loss_exposure_unsettled_order_count": (
                    proj_in.full_loss_exposure_unsettled_order_count
                ),
                "confirmed_full_loss_exposure_order_count": (
                    proj_in.confirmed_full_loss_exposure_order_count
                ),
                "confirmed_full_loss_exposure_qty": int(
                    proj_in.confirmed_full_loss_exposure_qty
                ),
                "unresolved_unsettled_order_count": (
                    proj_in.unresolved_unsettled_order_count
                ),
                "unresolved_full_loss_exposure_order_count": (
                    proj_in.unresolved_full_loss_exposure_order_count
                ),
                "unresolved_unsettled_qty": int(proj_in.unresolved_unsettled_qty),
                "unresolved_full_loss_exposure_qty": int(
                    proj_in.unresolved_full_loss_exposure_qty
                ),
                "unresolved_unsettled_sales": (
                    assembled.unresolved_unsettled_sales_cny
                ),
                "full_loss_exposure_unsettled_sales": (
                    assembled.full_loss_exposure_unsettled_sales_cny
                ),
                "confirmed_unsettled_refund_amount": (
                    assembled.confirmed_unsettled_refund_amount_cny
                ),
                "confirmed_full_loss_exposure_refund_amount": (
                    assembled.confirmed_full_loss_exposure_refund_amount_cny
                ),
                "confirmed_unsettled_full_loss_order_count": (
                    proj_in.confirmed_unsettled_full_loss_order_count
                ),
                "confirmed_unsettled_full_loss_qty": int(
                    proj_in.confirmed_unsettled_full_loss_qty
                ),
                "projected_future_refund_amount": (
                    projection.projected_future_refund_amount_cny
                ),
                "projected_terminal_refund_amount": (
                    projection.projected_terminal_refund_amount_cny
                ),
                "projected_future_full_loss_order_count": (
                    projection.projected_future_full_loss_order_count
                ),
                "projected_future_full_loss_qty": (
                    projection.projected_future_full_loss_qty
                ),
                "projected_terminal_full_loss_qty": (
                    projection.projected_terminal_full_loss_qty
                ),
                "projected_full_loss_cost": (
                    projection.projected_full_loss_cost_cny
                ),
                "projected_unsettled_net": projection.projected_unsettled_net_cny,
                "projected_net_revenue": projection.projected_net_revenue_cny,
                "projected_net_profit": projection.projected_net_profit_cny,
                "projected_roi_real": projection.projected_roi_real,
                "projected_roi_breakeven": (
                    projection.projected_roi_breakeven
                ),
                "projected_nc_prime": projection.projected_nc_prime_cny,
                "projected_cogs_kept": projection.projected_cogs_kept_cny,
                "projected_ad_gmv": projection.projected_ad_gmv_cny,
                "projected_ad_system_actual_roi": (
                    projection.projected_ad_system_actual_roi
                ),
                "projected_ad_system_max_ad_spend": (
                    projection.projected_ad_system_max_ad_spend_cny
                ),
                "projected_ad_system_breakeven_roi": (
                    projection.projected_ad_system_breakeven_roi
                ),
            }
        )
        if has_activity:
            total_spend += formula.spend_cny
            total_net_revenue_cny += formula.net_revenue_cny
            total_strict_full_loss_cost += formula.strict_full_loss_cost_cny

    # 明细行 = 目录过滤后的集合（无活动的行仍受旧开关约束）；大盘行 = 宽集合
    # 里的全部 SPU。目录过滤与活动范围都只改明细，不改大盘 totals。
    detail_rows = [row for row in all_rows if int(row["spu_pk"]) in detail_pks]
    wide_rows = [row for row in all_rows if int(row["spu_pk"]) in wide_pks]
    # 搜索只改变明细行，不改变大盘 totals。
    listing_rows = detail_rows
    if q and shop_pk is not None:
        needle = q.casefold()
        listing_rows = [
            row
            for row in detail_rows
            if needle in str(row["spu_id"] or "").casefold()
            or needle in str(row["title"] or "").casefold()
        ]

    # 排序（None 沉底；spend 后以 spu_pk ASC 最终决胜，分页稳定）。
    def _key(r: dict) -> tuple[bool, Decimal, Decimal, int]:
        if is_price_sort_field(sort_field):
            v = price_sort_value(price_stats, sort_field, int(r["spu_pk"]))
        else:
            v = r[sort_field]
        if v is None:
            return (True, Decimal(0), Decimal(0), int(r["spu_pk"]))
        primary = v if ascending else -v
        tie = -r["spend"] if ascending else r["spend"]
        return (False, primary, tie, int(r["spu_pk"]))

    listing_rows.sort(key=_key)

    # totals（§3.3：跨分页/当前筛选；行级 CNY 服务端加总）
    # 大盘口径按大盘集合（wide_rows）加总，与明细行数无关。
    money_total: dict[str, Decimal] = {
        "spend": sum((r["spend"] for r in wide_rows), Decimal(0)),
        "sales": sum((r["sales"] for r in wide_rows), Decimal(0)),
        "effective_sales": sum((r["effective_sales"] for r in wide_rows), Decimal(0)),
        "refund_net_amount": sum(
            (r["refund_net_amount"] for r in wide_rows), Decimal(0)
        ),
        "strict_full_loss_cost": sum((r["strict_full_loss_cost"] for r in wide_rows), Decimal(0)),
        "net_profit": sum((r["net_profit"] for r in wide_rows), Decimal(0)),
        "gmv_ad": sum((r["gmv_ad"] for r in wide_rows), Decimal(0)),
        "net_revenue": sum((r["net_revenue"] for r in wide_rows), Decimal(0)),
        "cogs_total": sum((r["cogs_total"] for r in wide_rows), Decimal(0)),
    }
    spu_pks_in_scope = sorted(wide_pks)
    scope_queries = {
        "window": ReadQuery(_SQL_ROI_WINDOW, {}),
        "data_window": ReadQuery(
            _SQL_ROI_DATA_WINDOW,
            {
                "paid_statuses": paid_statuses,
                "st0": st0,
                "st1": st1,
                "shop_pk": shop_pk,
                "reporting_timezone": getattr(reporting_timezone, "key", "UTC"),
            },
        ),
        "unattributed": ReadQuery(
            _SQL_ROI_UNATTRIBUTED,
            {
                "st0": st0,
                "st1": st1,
                "paid_statuses": paid_statuses,
                "shop_pk": shop_pk,
            },
        ),
    }
    if spu_pks_in_scope:
        scope_params = {
            "paid_statuses": paid_statuses,
            "pks": spu_pks_in_scope,
            "st0": st0,
            "st1": st1,
            "ac": _TRACK_ACTION_CODE_OVERSEAS,
            "ws": ws_dt,
            "we": we_dt,
        }
        scope_queries["orders"] = ReadQuery(_SQL_ROI_ORDER_SCOPE, scope_params)
        scope_queries["refunds"] = ReadQuery(_SQL_ROI_REFUND_SCOPE, scope_params)
    # scope 计数不再单独发一条投影语句：它已经由事实批次里的合并投影语句
    # 一次算出（见 _projection_scope_counts）。
    scope_facts = _query_reader.read_batch(sess, scope_queries)
    scope_row = next(iter(scope_facts.get("orders", [])), None)
    eff_orders = _row_int(scope_row["order_count"]) if scope_row else 0
    cancelled_orders_total = (
        _row_int(scope_row["cancelled_order_count"]) if scope_row else 0
    )
    # 取消拆分：全局 distinct（不再 per-SPU 求和，避免跨 SPU 订单重复计数）
    total_domestic_cancelled = (
        _row_int(scope_row["domestic_cancelled_order_count"]) if scope_row else 0
    )
    total_overseas_cancelled = (
        _row_int(scope_row["overseas_cancelled_order_count"]) if scope_row else 0
    )
    gmv_total = Decimal(scope_row["gmv"]) / vnd_per_cny if scope_row else Decimal(0)

    # 全局退款订单数（distinct orders with refund cases；窗口跟随原订单）
    refund_scope_row = next(iter(scope_facts.get("refunds", [])), None)
    refund_order_count_total = (
        _row_int(refund_scope_row["refund_order_count"]) if refund_scope_row else 0
    )

    # 从行级数据聚合：全损件数、COGS_kept（件数口径，用于 strict_full_loss_cost/roi）
    total_full_loss_qty = sum((r["strict_full_loss_qty"] for r in wide_rows), 0)
    total_full_loss_cancelled_qty = sum(
        (r["strict_full_loss_cancelled_qty"] for r in wide_rows), 0
    )
    total_cogs_kept = sum(
        (current_by_spu[r["spu_pk"]].cogs_kept_cny for r in wide_rows), Decimal(0)
    )

    projection_totals_source = _projection_scope_aggregate(
        cats=wide_cats,
        current_by_spu=current_by_spu,
        shop_fee=shop_fee,
        vnd_per_cny=vnd_per_cny,
        projection_map=projection_map,
        projection_counts_row=projection_scope_counts_row,
    )

    # 行级和大盘共用同一个 v10 订单漏斗公式；大盘只替换为全局去重事实。
    dashboard_orders = calculate_order_metrics(
        order_count=eff_orders,
        cancelled_orders=cancelled_orders_total,
        domestic_cancelled_orders=total_domestic_cancelled,
        strict_full_loss_order_count=(
            _row_int(projection_scope_counts_row["current_strict_full_loss_order_count"])
            if projection_scope_counts_row else 0
        ),
        refund_order_count=refund_order_count_total,
    )

    # 有效销售额可按 SPU 行加总；订单数量必须使用上面的全局去重事实。
    effective_sales_total = money_total["effective_sales"]

    # 大盘口径的比率：唯一 owner 是公共纯函数 scope_overall_ratios。窗口 totals
    # 与预聚合读侧走同一套输入与同一套无解条件，两条路径不会漂移。
    overall_ratios = scope_overall_ratios(
        net_revenue_cny=total_net_revenue_cny,
        strict_full_loss_cost_cny=total_strict_full_loss_cost,
        spend_cny=total_spend,
        cogs_kept_cny=total_cogs_kept,
        cogs_total_cny=money_total["cogs_total"],
        gmv_ad_cny=money_total["gmv_ad"],
    )
    overall_roi = overall_ratios.roi_real
    overall_breakeven = overall_ratios.roi_breakeven
    ad_system_actual_roi = overall_ratios.ad_system_actual_roi
    ad_system_breakeven_roi = overall_ratios.ad_system_breakeven_roi
    ad_system_max_ad_spend = overall_ratios.ad_system_max_ad_spend_cny
    ad_system_remaining_ad_spend_capacity = (
        overall_ratios.ad_system_remaining_ad_spend_capacity_cny
    )

    totals = ProfitabilityTotals(
        # row_count 是大盘集合的 SPU 数；它与明细行数（total）允许不相等。
        row_count=len(wide_pks),
        order_count=eff_orders,
        cancelled_order_count=cancelled_orders_total,
        total_orders=dashboard_orders.total_orders,
        spend=money_total["spend"],
        sales=money_total["sales"],
        gmv=gmv_total,
        refund_net_amount=money_total["refund_net_amount"],
        strict_full_loss_cost=money_total["strict_full_loss_cost"],
        cogs_total=money_total["cogs_total"],
        net_revenue=money_total["net_revenue"],
        net_profit=money_total["net_profit"],
        roi_real=overall_roi,
        refund_order_count=refund_order_count_total,
        strict_full_loss_qty=total_full_loss_qty,
        strict_full_loss_cancelled_qty=total_full_loss_cancelled_qty,
        domestic_cancelled_order_count=total_domestic_cancelled,
        overseas_cancelled_order_count=total_overseas_cancelled,
        roi_breakeven=overall_breakeven,
        effective_sales=effective_sales_total,
        effective_order_count=dashboard_orders.effective_order_count,
        effective_order_rate=dashboard_orders.effective_order_rate,
        strict_full_loss_order_count=dashboard_orders.strict_full_loss_order_count,
        refund_rate=dashboard_orders.refund_rate,
        strict_full_loss_rate=dashboard_orders.strict_full_loss_rate,
        cancel_rate=dashboard_orders.cancel_rate,
        ad_system_actual_roi=ad_system_actual_roi,
        ad_system_breakeven_roi=ad_system_breakeven_roi,
        ad_system_max_ad_spend=ad_system_max_ad_spend,
        ad_system_remaining_ad_spend_capacity=(ad_system_remaining_ad_spend_capacity),
        ad_system_breakeven_roi_status=(FormulaStatus.ESTIMATED_KNOWN_COSTS),
        **projection_totals_source,
    )

    # meta（§4 v7）
    window_row = next(iter(scope_facts["window"]), None)
    data_window_row = next(iter(scope_facts["data_window"]), None)
    unattributed = next(iter(scope_facts["unattributed"]), None)

    warnings: list[str] = []
    if any(row["cost_source"] == "DEFAULT_K1" for row in detail_rows):
        warnings.append("default_unit_cost_used")
    if any(row["settled_order_count"] < row["order_count"] for row in detail_rows):
        warnings.append("unsettled_orders_estimated")
    if any(
        row["projection_status"] is ProjectionStatus.INSUFFICIENT_SAMPLE
        for row in detail_rows
    ):
        warnings.append("projection_insufficient_sample")
    if any(row["unsettled_order_count"] > 0 for row in detail_rows):
        warnings.append("projection_uses_completed_order_full_loss_rate")
    warnings.append("ad_system_other_necessary_costs_not_modeled")

    # 费率 meta：标量 source/rate 在 scope 内口径唯一时可信；多口径混合时
    # 为 "mixed" + 基线参考值。per_shop 携带逐店铺真实口径与实测样本
    # （含覆盖率、样本量、快照日期），前端/对账以它为准。
    fee_per_shop = [shop_fee[spk] for spk in sorted(shop_fee)]
    distinct = {(e.source, e.fee_rate) for e in fee_per_shop}
    if len(distinct) == 1:
        meta_fee_source, meta_fee_rate = next(iter(distinct))
    elif not distinct:
        meta_fee_source, meta_fee_rate = "baseline", FEE_RATE_BASELINE
    else:
        meta_fee_source, meta_fee_rate = "mixed", FEE_RATE_BASELINE

    projection_totals = projection_totals_source
    projection_warnings = list(
        projection_warning_codes(
            projection_totals["projection_status"],
            projection_totals["projection_delivered_basis_order_count"],
        )
    )
    if shop_pk is None:
        projection_scope = "all shops plus applied SPU selection"
    elif selection.__class__.__name__ == "ActivitySelection":
        projection_scope = f"shop_pk={shop_pk}"
    else:
        projection_scope = f"shop_pk={shop_pk} plus applied SPU selection"
    projection_basis = ProjectionBasis(
        status=projection_totals["projection_status"],
        warnings=tuple(projection_warnings),
        as_of=projection_window.as_of,
        lookback_days=projection_policy.lookback_days,
        maturity_lag_days=projection_policy.maturity_lag_days,
        sample_start=projection_window.sample_start,
        sample_end=projection_window.sample_end,
        basis_order_count=projection_totals["projection_delivered_basis_order_count"],
        basis_full_loss_order_count=projection_totals["projection_delivered_full_loss_order_count"],
        completed_full_loss_rate=projection_totals["completed_full_loss_rate"],
        delivered_full_loss_rate=projection_totals["delivered_full_loss_rate"],
        scope_description=projection_scope,
        calculated_at=calculated_at,
    )

    basis = ProfitabilityBasis(
        calculated_at=calculated_at,
        fx=fx_basis,
        fee_rate=meta_fee_rate,
        fee_source=meta_fee_source,
        rubric_version="v10",
        coverage_first_day=(
            data_window_row["first_day"]
            if data_window_row and data_window_row["first_day"]
            else None
        ),
        coverage_last_day=(
            data_window_row["last_day"]
            if data_window_row and data_window_row["last_day"]
            else None
        ),
        ad_first_day=window_row["first_day"] if window_row else None,
        ad_last_day=window_row["last_day"] if window_row else None,
        unattributed_refund_lines=_row_int(unattributed["n"]) if unattributed else 0,
        warnings=tuple(warnings),
        fee_per_shop=tuple(fee_per_shop),
        projection=projection_basis,
    )

    page = listing_rows[offset : offset + limit]
    items = tuple(SpuProfitability(**row) for row in page)
    return ProfitabilityOverview(
        items=items,
        total=len(listing_rows),
        totals=totals,
        basis=basis,
        price_stats=price_stats,
    )


@dataclass(frozen=True, slots=True)
class _DailyFacts:
    """Every fact the daily read needs, resolved to plain values.

    The daily net profit and the daily ROI share this one fetch and this one
    formula call, so the two can never drift apart.
    """

    usd_cny: Decimal
    usd_vnd: Decimal
    unit_cost_by_spu: Mapping[int, Decimal]
    fee_rate_by_spu: Mapping[int, Decimal]
    sales_rows: tuple[Mapping[str, Any], ...]
    ad_rows: tuple[Mapping[str, Any], ...]
    full_loss_rows: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, slots=True)
class _DailyAggregates:
    """Per-day net profit plus the four daily ROI ratios of the same facts.

    ``components_by_day`` keeps the numerators and denominators the ratios
    were built from, so a caller can store them and re-derive the ratios
    later (sum the components across shops first, then divide).
    """

    profit_by_day: Mapping[date, Decimal]
    roi_by_day: tuple[DailyRoi, ...]
    components_by_day: Mapping[date, DailyRoiComponents]


def _scope_catalog_flags(
    scope: ProfitScope,
    *,
    listed_only: bool = False,
    delisted_only: bool = False,
) -> tuple[bool, bool]:
    """Return ``(active_only, include_without_activity)`` for one scope.

    These flags drive the *listing* catalog of the window read only.  The
    daily read and the window totals use the wide set instead, so they no
    longer share this computation with the listing.

    Status and activity are independent: ``include_inactive`` drops the
    implicit ACTIVATE filter, while explicit listing filters still apply.
    Only ``include_without_activity`` adds catalog rows with no window facts.
    """
    active_only = not delisted_only and (listed_only or not scope.include_inactive)
    return active_only, scope.include_without_activity


def _read_daily_facts(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime
) -> _DailyFacts | None:
    """Read every fact the daily read needs; ``None`` when the scope is empty.

    Each daily bucket reuses the same fact definitions as ``_query_spu_roi``
    (paid-order sales, shipment allocation, confirmed refunds, strict
    full-loss cancellations and product-level ad spend). Because the formula
    is linear in those sums and the per-SPU cost / per-shop fee constants do
    not depend on the window, the daily values add up to the window total.

    The daily read uses the wide set: every authorized SPU of the scope,
    regardless of directory status, ``spu_ids`` or ``focused``.  That is
    the same set the window totals use, so the daily ROI and the cockpit
    totals of one window can never drift apart.

    The window, the catalog set and the projection parameters come from the
    shared daily core (``_daily``); this reader only adds the cost/fee
    constants and keeps its own lean query package (sales, ads, projection).
    """
    basis = _daily.build_daily_basis(sess, scope, wide=True)
    if basis is None:
        return None
    fx_basis = _resolve_fx_basis(sess)
    cost_map = _resolve_costs_batch(sess, basis.selected_pks)

    estimates = _load_shop_fee_estimates(sess)
    fresh_before = (
        calculated_at.astimezone(REPORTING_TIMEZONE).date()
        - timedelta(days=MAX_ESTIMATE_AGE_DAYS)
    )
    shop_fee: dict[int, ShopFeeRateEntry] = {}
    for cat in basis.catalog:
        spk = int(cat["shop_pk"])
        if spk not in shop_fee:
            shop_fee[spk] = _resolve_shop_fee(
                spk,
                shop_name=cat["shop_name"],
                estimates=estimates,
                fresh_before=fresh_before,
            )

    sales_rows = (
        sess.execute(_SQL_ROI_SALES_DAILY, basis.common_params())
        .mappings()
        .all()
    )
    ad_rows = (
        sess.execute(
            _SQL_ROI_AD_DAILY,
            {
                "selected_pks": basis.selected_pks,
                "selected_seller_ids": basis.seller_ids,
                "ad_start": basis.ad_start,
                "ad_end": basis.ad_end,
            },
        )
        .mappings()
        .all()
    )
    full_loss_rows = (
        sess.execute(
            _SQL_ROI_PROJECTION_DAILY,
            basis.projection_params(
                body_ws_dt=basis.ws_dt,
                body_we_dt=basis.we_dt,
                calculated_at=calculated_at,
            ),
        )
        .mappings()
        .all()
    )

    return _DailyFacts(
        usd_cny=fx_basis.usd_cny,
        usd_vnd=fx_basis.usd_vnd,
        unit_cost_by_spu={
            spu_pk: cost for spu_pk, (cost, _source) in cost_map.items()
        },
        fee_rate_by_spu={
            spu_pk: shop_fee[shop_pk].fee_rate
            for spu_pk, shop_pk in basis.shop_by_spu.items()
        },
        sales_rows=tuple(sales_rows),
        ad_rows=tuple(ad_rows),
        full_loss_rows=tuple(full_loss_rows),
    )


def _daily_aggregates(facts: _DailyFacts) -> _DailyAggregates:
    """Aggregate the daily facts into per-day net profit and the four ROI.

    Every ratio follows the window ``totals`` rule: sum the numerators and the
    denominators over the day's SPUs first, then divide.  Averaging the
    per-SPU ratios would weigh a one-piece SPU like a hundred-piece one.
    ``cogs_kept`` is truncated per (SPU, day) before it is summed, so a single
    day matches the window value of that same day.
    """
    sales_by: dict[tuple[int, date], Mapping[str, Any]] = {
        (int(row["spu_pk"]), row["report_day"]): row
        for row in facts.sales_rows
    }
    spend_by: dict[tuple[int, date], Decimal] = defaultdict(Decimal)
    ad_gmv_by: dict[tuple[int, date], Decimal] = defaultdict(Decimal)
    ad_orders_by: dict[tuple[int, date], int] = defaultdict(int)
    for row in facts.ad_rows:
        key = (int(row["spu_pk"]), row["report_day"])
        spend_by[key] += Decimal(row["spend_usd"] or 0)
        ad_gmv_by[key] += Decimal(row["ad_gmv_usd"] or 0)
        ad_orders_by[key] += _row_int(row["ad_orders"])
    full_loss_by: dict[tuple[int, date], tuple[int, int]] = {}
    for row in facts.full_loss_rows:
        full_loss_by[(int(row["spu_pk"]), row["report_day"])] = (
            _row_int(row["full_loss_cancelled_qty"]),
            _row_int(row["strict_full_loss_qty"]),
        )

    profit_by_day: dict[date, Decimal] = defaultdict(Decimal)
    nc_prime_by_day: dict[date, Decimal] = defaultdict(Decimal)
    spend_cny_by_day: dict[date, Decimal] = defaultdict(Decimal)
    cogs_kept_by_day: dict[date, Decimal] = defaultdict(Decimal)
    ad_gmv_cny_by_day: dict[date, Decimal] = defaultdict(Decimal)
    max_ad_spend_by_day: dict[date, Decimal] = defaultdict(Decimal)
    for spu_pk, day in set(sales_by) | set(spend_by) | set(full_loss_by):
        # Undated facts remain in unbounded window totals, but cannot belong
        # to a daily profit/ROI bucket. Do not invent a day for those orders.
        if day is None:
            continue
        sales = sales_by.get((spu_pk, day), {})
        unit_cost = facts.unit_cost_by_spu.get(spu_pk, K1_DEFAULT_CNY)
        fee_rate = facts.fee_rate_by_spu[spu_pk]
        cancelled_qty, strict_full_loss_qty = full_loss_by.get(
            (spu_pk, day), (0, 0)
        )
        window_facts = spu_window_facts_from_rows(
            ad={
                "spend": spend_by.get((spu_pk, day), Decimal(0)),
                "gmv_ad": ad_gmv_by.get((spu_pk, day), Decimal(0)),
                "ad_orders": ad_orders_by.get((spu_pk, day), 0),
            },
            sales=sales,
            full_loss={
                "current_strict_full_loss_cancelled_qty": cancelled_qty,
                "current_strict_full_loss_qty": strict_full_loss_qty,
            },
        )
        output = calculate(
            window_facts.formula_input(
                unit_cost_cny=unit_cost,
                usd_cny=facts.usd_cny,
                usd_vnd=facts.usd_vnd,
                fee_rate=fee_rate,
            )
        )
        profit_by_day[day] += output.net_profit_cny
        nc_prime_by_day[day] += (
            output.net_revenue_cny - output.strict_full_loss_cost_cny
        )
        spend_cny_by_day[day] += output.spend_cny
        cogs_kept_by_day[day] += output.cogs_kept_cny
        ad_gmv_cny_by_day[day] += output.ad_gmv_cny
        max_ad_spend_by_day[day] += output.ad_system_max_ad_spend_cny

    components_by_day: dict[date, DailyRoiComponents] = {}
    roi_by_day: list[DailyRoi] = []
    for day in sorted(profit_by_day):
        spend_cny = spend_cny_by_day[day]
        nc_prime = nc_prime_by_day[day]
        cogs_kept = cogs_kept_by_day[day]
        ad_gmv_cny = ad_gmv_cny_by_day[day]
        max_ad_spend = max_ad_spend_by_day[day]
        (
            roi_real,
            roi_breakeven,
            ad_system_actual_roi,
            ad_system_breakeven_roi,
        ) = daily_roi_ratios(
            nc_prime_cny=nc_prime,
            spend_cny=spend_cny,
            cogs_kept_cny=cogs_kept,
            ad_gmv_cny=ad_gmv_cny,
            ad_max_spend_cny=max_ad_spend,
        )
        components_by_day[day] = DailyRoiComponents(
            day=day,
            nc_prime_cny=nc_prime,
            spend_cny=spend_cny,
            cogs_kept_cny=cogs_kept,
            ad_gmv_cny=ad_gmv_cny,
            ad_max_spend_cny=max_ad_spend,
        )
        roi_by_day.append(
            DailyRoi(
                day=day,
                roi_real=roi_real,
                roi_breakeven=roi_breakeven,
                ad_system_actual_roi=ad_system_actual_roi,
                ad_system_breakeven_roi=ad_system_breakeven_roi,
            )
        )

    return _DailyAggregates(
        profit_by_day=dict(profit_by_day),
        roi_by_day=tuple(roi_by_day),
        components_by_day=components_by_day,
    )


def _daily_profit_rows(aggregates: _DailyAggregates) -> tuple[DailyNetProfit, ...]:
    """The daily net profit rows of one aggregation, in day order."""
    return tuple(
        DailyNetProfit(day=day, net_profit_cny=aggregates.profit_by_day[day])
        for day in sorted(aggregates.profit_by_day)
    )


def _read_daily_profit_and_roi(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime
) -> DailyProfitAndRoi:
    """One daily facts fetch and one formula pass for both daily products.

    Only days with fact rows are returned; the caller fills the gaps.
    """
    facts = _read_daily_facts(sess, scope=scope, calculated_at=calculated_at)
    if facts is None:
        return DailyProfitAndRoi(net_profit=(), roi=())
    aggregates = _daily_aggregates(facts)
    return DailyProfitAndRoi(
        net_profit=_daily_profit_rows(aggregates),
        roi=aggregates.roi_by_day,
        components=tuple(
            aggregates.components_by_day[day]
            for day in sorted(aggregates.components_by_day)
        ),
    )


def _read_daily_net_profit(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime
) -> tuple[DailyNetProfit, ...]:
    """Daily net profit by order-day attribution using the canonical v10 formula.

    The daily ROI reads the same facts through the same formula call, so the
    daily net profit and the daily ROI can never drift apart.
    """
    return _read_daily_profit_and_roi(
        sess, scope=scope, calculated_at=calculated_at
    ).net_profit


def _read_daily_roi(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime
) -> tuple[DailyRoi, ...]:
    """The four daily ROI ratios, from the same facts as the daily net profit."""
    return _read_daily_profit_and_roi(
        sess, scope=scope, calculated_at=calculated_at
    ).roi

# ═════════════════════════════════════════════════════════════════════
# 日维度事实读取（cockpit 日预聚合表的取数侧）
#
# 引擎仍然是公式的唯一所有者：这里只输出可加总的原生事实（日维度），
# 读取侧把同一 SPU 的日事实求和后仍调用本模块的 calculate()。
# ═════════════════════════════════════════════════════════════════════


# 窗口/投影参数构造、目录集合、(spu, day) 对齐与原生字段归一化已收口到
# 共享日事实核心 `_daily.py`；以下别名保持 impl 命名空间稳定（测试与
# 本模块既有调用点仍经 impl._* 访问），定义只有一份。
_scope_reporting_timezone = _daily.scope_reporting_timezone
_daily_scope_catalog = _daily.daily_scope_catalog
_wide_scope_catalog = _daily.wide_scope_catalog
_counting_scope_pks = _daily.counting_scope_pks
_daily_projection_params = _daily.daily_projection_params


def read_wide_catalog(
    sess: Session, *, shop_pk: int | None
) -> tuple[Mapping[str, Any], ...]:
    """The wide (大盘) catalog of one shop scope, for readers that need it.

    Authorization is a security boundary, not a catalog filter, so it
    constrains this set exactly as it constrains the listing set.
    """

    query = wide_spu_query(shop_pk=shop_pk, only_spu_pk=None)
    return tuple(sess.execute(query.statement, query.params).mappings())


def read_daily_scope_catalog(
    sess: Session, *, scope: ProfitScope
) -> tuple[Mapping[str, Any], ...]:
    """The listing catalog the daily read uses for one scope."""

    return tuple(_daily_scope_catalog(sess, scope))


def _read_spu_daily_facts(
    sess: Session,
    *,
    scope: ProfitScope,
    calculated_at: datetime,
    wide: bool = False,
    catalog: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[SpuDailyFacts, ...]:
    """Read the additive facts of one scope, split by (shop, SPU, day).

    The catalog selection, the window bounds, the ad window and the projection
    policy are the ones the window path uses, so one scope yields the same
    days on both paths.  Every amount keeps its native currency and every
    count stays an integer: no CNY conversion and no formula output happens
    here.

    wide=True swaps the listing catalog for the wide (大盘) catalog: same
    shop and same authorization, but no directory filter.  The window
    totals are summed over that wide set, so a pre-aggregation job must
    read the wide set or its totals would miss the non-active SPUs that
    still carry orders.

    Orders without an order_time and without a paid_at have no attributable
    day and are left out; they can only appear in a window that is unbounded
    on both sides.

    The window, the catalog set, the parameters and the (spu, day) assembly
    come from the shared daily core (``_daily``); this reader only keeps its
    own five-query package.
    """

    basis = _daily.build_daily_basis(sess, scope, wide=wide, catalog=catalog)
    if basis is None:
        return ()
    common = basis.common_params()
    projection_params = basis.projection_params(
        body_ws_dt=basis.ws_dt,
        body_we_dt=basis.we_dt,
        calculated_at=calculated_at,
    )
    facts = _query_reader.read_batch(
        sess,
        {
            "ads": ReadQuery(
                _SQL_ROI_AD_DAILY,
                {
                    "selected_pks": basis.selected_pks,
                    "selected_seller_ids": basis.seller_ids,
                    "ad_start": basis.ad_start,
                    "ad_end": basis.ad_end,
                },
            ),
            "sales": ReadQuery(_SQL_ROI_SALES_DAILY, common),
            "row_status": ReadQuery(
                _SQL_ROI_ROW_STATUS_DAILY,
                {**common, "ac": _TRACK_ACTION_CODE_OVERSEAS},
            ),
            "refunds": ReadQuery(_SQL_ROI_REFUNDS_DAILY, common),
            "projection": ReadQuery(_SQL_ROI_PROJECTION_DAILY, projection_params),
        },
    )
    return _daily.assemble_spu_daily_facts(
        shop_by_spu=basis.shop_by_spu,
        ads_by=_daily.index_rows_by_spu_day(facts.get("ads", [])),
        sales_by=_daily.index_rows_by_spu_day(facts.get("sales", [])),
        row_status_by=_daily.index_rows_by_spu_day(facts.get("row_status", [])),
        refunds_by=_daily.index_rows_by_spu_day(facts.get("refunds", [])),
        full_loss_by=_daily.index_rows_by_spu_day(facts.get("projection", [])),
    )


def _read_shop_daily_scope_counts(
    sess: Session, *, scope: ProfitScope, calculated_at: datetime
) -> tuple[ShopDailyScopeCounts, ...]:
    """Read the scope-level distinct counts of one scope, split by (shop, day).

    The counts follow the window path's own definition: every SPU of the
    scope's shop(s) regardless of the catalog status, not the subset of SPUs
    that produced a row.  The daily counts therefore do not depend on the
    query window's row set and add up across the days of a window.

    The window and the parameters come from the shared daily core
    (``_daily``); the (shop, day) bucket aggregation stays here because its
    scope-level global dedup is a different granularity than the per-SPU
    alignment.
    """

    reporting_tz, ws_dt, we_dt = _daily.daily_window(sess, scope)
    counting_pks = _counting_scope_pks(sess, scope)
    if not counting_pks:
        return ()

    scope_params = {
        **_daily.daily_common_params(
            ws_dt=ws_dt, we_dt=we_dt, reporting_tz=reporting_tz
        ),
        "pks": counting_pks,
        "ac": _TRACK_ACTION_CODE_OVERSEAS,
    }
    projection_params = _daily.daily_projection_params(
        selected_pks=counting_pks,
        reporting_tz=reporting_tz,
        ws_dt=ws_dt,
        we_dt=we_dt,
        body_ws_dt=ws_dt,
        body_we_dt=we_dt,
        calculated_at=calculated_at,
    )
    facts = _query_reader.read_batch(
        sess,
        {
            "orders": ReadQuery(_SQL_ROI_ORDER_SCOPE_DAILY, scope_params),
            "refunds": ReadQuery(_SQL_ROI_REFUND_SCOPE_DAILY, scope_params),
            "projection": ReadQuery(
                _SQL_ROI_PROJECTION_SCOPE_COUNTS_DAILY, projection_params
            ),
        },
    )
    buckets: dict[tuple[int, date], dict[str, Any]] = {}
    for row in facts.get("orders", []):
        key = (int(row["shop_pk"]), row["report_day"])
        bucket = buckets.setdefault(key, {})
        bucket["order_count"] = _row_int(row["order_count"])
        bucket["cancelled_order_count"] = _row_int(
            row["cancelled_order_count"]
        )
        bucket["domestic_cancelled_order_count"] = _row_int(
            row["domestic_cancelled_order_count"]
        )
        bucket["overseas_cancelled_order_count"] = _row_int(
            row["overseas_cancelled_order_count"]
        )
        bucket["gmv_vnd"] = Decimal(row["gmv_vnd"] or 0)
    for row in facts.get("refunds", []):
        key = (int(row["shop_pk"]), row["report_day"])
        buckets.setdefault(key, {})["refund_order_count"] = _row_int(
            row["refund_order_count"]
        )
    for row in facts.get("projection", []):
        key = (int(row["shop_pk"]), row["report_day"])
        buckets.setdefault(key, {})[
            "current_strict_full_loss_order_count"
        ] = _row_int(row["current_strict_full_loss_order_count"])
    rows: list[ShopDailyScopeCounts] = []
    for shop_pk, day in sorted(key for key in buckets if key[1] is not None):
        bucket = buckets[(shop_pk, day)]
        rows.append(
            ShopDailyScopeCounts(
                shop_pk=shop_pk,
                report_day=day,
                order_count=_row_int(bucket.get("order_count")),
                cancelled_order_count=_row_int(
                    bucket.get("cancelled_order_count")
                ),
                domestic_cancelled_order_count=_row_int(
                    bucket.get("domestic_cancelled_order_count")
                ),
                overseas_cancelled_order_count=_row_int(
                    bucket.get("overseas_cancelled_order_count")
                ),
                refund_order_count=_row_int(bucket.get("refund_order_count")),
                current_strict_full_loss_order_count=_row_int(
                    bucket.get("current_strict_full_loss_order_count")
                ),
                gmv_vnd=Decimal(bucket.get("gmv_vnd") or 0),
            )
        )
    return tuple(rows)


def _read_formula_constants(
    sess: Session,
    *,
    scope: ProfitScope,
    calculated_at: datetime,
    wide: bool = False,
    catalog: Sequence[Mapping[str, Any]] | None = None,
) -> FormulaConstants:
    """Resolve the per-SPU formula constants of one scope with the engine's own code.

    The unit cost comes from the shared purchase-price resolver, the fee rate
    from the shared shop-fee resolver and the FX rates from the shared FX
    snapshot, so a later read side never re-implements any of them.
    """

    fx_basis = _resolve_fx_basis(sess)
    if catalog is None:
        catalog = (
            _wide_scope_catalog(sess, scope)
            if wide
            else _daily_scope_catalog(sess, scope)
        )
    selected_pks = [int(cat["spu_pk"]) for cat in catalog]
    if not selected_pks:
        return FormulaConstants(fx=fx_basis, by_spu=())
    cost_map = _resolve_costs_batch(sess, selected_pks)
    estimates = _load_shop_fee_estimates(sess)
    fresh_before = (
        calculated_at.astimezone(REPORTING_TIMEZONE).date()
        - timedelta(days=MAX_ESTIMATE_AGE_DAYS)
    )
    fee_by_shop: dict[int, ShopFeeRateEntry] = {}
    entries: list[SpuFormulaConstants] = []
    for cat in catalog:
        spu_pk = int(cat["spu_pk"])
        shop_pk = int(cat["shop_pk"])
        unit_cost, cost_source = cost_map.get(
            spu_pk, (K1_DEFAULT_CNY, "DEFAULT_K1")
        )
        fee_entry = fee_by_shop.get(shop_pk)
        if fee_entry is None:
            fee_entry = _resolve_shop_fee(
                shop_pk,
                shop_name=cat["shop_name"],
                estimates=estimates,
                fresh_before=fresh_before,
            )
            fee_by_shop[shop_pk] = fee_entry
        entries.append(
            SpuFormulaConstants(
                spu_pk=spu_pk,
                shop_pk=shop_pk,
                unit_cost_cny=unit_cost,
                cost_source=cost_source,
                unsettled_fee_rate=fee_entry.fee_rate,
                fee_source=fee_entry.source,
            )
        )
    return FormulaConstants(fx=fx_basis, by_spu=tuple(entries))
