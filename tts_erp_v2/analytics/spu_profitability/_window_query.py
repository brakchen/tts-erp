"""Window overview queries and scope catalog flags for SPU profitability."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, datetime, timedelta  # noqa: F401
from decimal import Decimal

from sqlalchemy import text  # noqa: F401
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.forecast_audit.quality import ForecastTotal
from tts_erp_v2.analytics.spu_profitability import (
    _context,  # noqa: F401
    _formula_v10,
    _query_reader,
    _sql,  # noqa: F401
)
from tts_erp_v2.analytics.spu_profitability._assembly import (
    assemble_projection,  # noqa: F401
    spu_window_facts_from_rows,  # noqa: F401
)
from tts_erp_v2.analytics.spu_profitability._assembly import (
    row_int as _row_int,
)
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE  # noqa: F401
from tts_erp_v2.analytics.spu_profitability._context import (
    _CASE_COMPLETED_STATUSES,  # noqa: F401
    _DELIVERY_TERMINAL_ORDER_STATUSES,  # noqa: F401
    _DELIVERY_TERMINAL_SHIPMENT_STATUSES,  # noqa: F401
    _TRACK_ACTION_CODE_DELIVERED,  # noqa: F401
    _TRACK_ACTION_CODE_OVERSEAS,
    _TRACK_ACTION_CODE_RETURNED_TO_SELLER,  # noqa: F401
    FEE_RATE_BASELINE,
    K1_DEFAULT_CNY,  # noqa: F401
    MAX_ESTIMATE_AGE_DAYS,  # noqa: F401
    _ad_window_dates,  # noqa: F401
    _costs_from_prices,  # noqa: F401
    _fee_estimates_from_rows,  # noqa: F401
    _window_dates,  # noqa: F401
)
from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    FormulaOutput,  # noqa: F401
    calculate_order_metrics,
    scope_overall_ratios,
)
from tts_erp_v2.analytics.spu_profitability._price_stats import (
    PriceStatsBasis,  # noqa: F401
    PriceStatsOverview,  # noqa: F401
    PriceStatsRequest,  # noqa: F401
    build_price_stats,  # noqa: F401
    is_price_sort_field,
    price_sort_value,
    price_stats_capability_query,  # noqa: F401
    price_stats_query,  # noqa: F401
    split_price_rows,  # noqa: F401
)
from tts_erp_v2.analytics.spu_profitability._projection import (
    ProjectionPolicy,  # noqa: F401
    # 2026-12-13 统计投影下线：投影 warning 码生成暂不使用，导入注释保留待恢复
    projection_warning_codes,  # noqa: F401
)
from tts_erp_v2.analytics.spu_profitability._projection_scope import (
    _projection_scope_aggregate,
    _projection_scope_counts,  # noqa: F401
)
from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery
from tts_erp_v2.analytics.spu_profitability._selection import (
    selected_spu_query,  # noqa: F401
    wide_spu_query,  # noqa: F401
)
from tts_erp_v2.analytics.spu_profitability._sql import (
    _AD_DELIVERY_NONE,  # noqa: F401
    _RESOLVED_SHOP_FACTS,  # noqa: F401
    _SQL_ROI_AD,  # noqa: F401
    _SQL_ROI_AD_STATUS,  # noqa: F401
    _SQL_ROI_DATA_WINDOW,
    _SQL_ROI_ORDER_SCOPE,
    _SQL_ROI_PROJECTION,  # noqa: F401
    _SQL_ROI_REFUND_SCOPE,
    _SQL_ROI_REFUNDS,  # noqa: F401
    _SQL_ROI_ROW_STATUS,  # noqa: F401
    _SQL_ROI_UNATTRIBUTED,
    _SQL_ROI_WINDOW,
    _SQL_SHOP_FEE_RATES,  # noqa: F401
    _SQL_SHOP_FEE_TABLE_EXISTS,  # noqa: F401
)
from tts_erp_v2.analytics.spu_profitability._types import (
    EmptyFocusedOverview,
    FocusedSelection,  # noqa: F401
    FormulaStatus,
    ProfitabilityBasis,
    ProfitabilityOverview,
    ProfitabilityTotals,
    ProfitComparison,
    ProfitScope,
    # 2026-12-13 统计投影下线：ProjectionBasis 构造与 ProjectionStatus 比较暂不使用，
    # 导入注释保留待恢复
    ProjectionBasis,  # noqa: F401
    ProjectionStatus,  # noqa: F401
    ReportInfo,
    ShopFeeRateEntry,  # noqa: F401
    SpuProfitability,
    SpuSelection,
)
from tts_erp_v2.analytics.spu_profitability._window_query_row_stages import (
    _build_window_rows,
    _init_window_accumulators,
)
from tts_erp_v2.analytics.spu_profitability._window_query_stages import (
    _build_fact_params,
    _build_fact_queries_and_read,
    _map_window_fact_rows,
    _resolve_window_bounds,
    _resolve_window_preflight,
    _select_window_catalogs,
)
from tts_erp_v2.commerce.shop_access import (
    authorized_shop_clause,  # noqa: F401
    require_authorized_shop,  # noqa: F401
)
from tts_erp_v2.db.constants import (
    PAID_SALES_ORDER_STATUSES,  # noqa: F401
    SHOP_FEE_RATE_CALCULATION_VERSION,  # noqa: F401
)
from tts_erp_v2.plugin.ads.campaign_status import (
    ad_delivery_filter_matches,
    spu_ad_delivery_view,  # noqa: F401
)
from tts_erp_v2.reporting.purchase_cost import (
    effective_purchase_prices_query,  # noqa: F401
    purchase_prices_from_rows,  # noqa: F401
)

log = logging.getLogger(__name__)

# ═════════════════════════════════════════════════════════════════════
# 主表查询 + 计算（§2/§3.3 公式）
# ═════════════════════════════════════════════════════════════════════


def ranking_key(value, spend, spu_pk, ascending):
    """Same null ordering and tie breaks for both overview and cached pages."""
    if value is None:
        return True, Decimal(0), Decimal(0), int(spu_pk)
    return False, value if ascending else -value, -spend if ascending else spend, int(spu_pk)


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
    ad_delivery: str = "all",
    model_profit: bool = False,
    report_v2: bool = False,
    model_projection: bool = False,
    publish_current=None,
) -> ProfitabilityOverview | EmptyFocusedOverview:
    fee_fresh_before, focus_mode, preflight, focus_catalog, focused_pks = (
        _resolve_window_preflight(
            sess, q=q, shop_pk=shop_pk, selection=selection,
            active_only=active_only, delisted_only=delisted_only,
            tiktok_only=tiktok_only, wide_totals=wide_totals,
            only_spu_pk=only_spu_pk, report_v2=report_v2,
            calculated_at=calculated_at,
        )
    )
    if focus_mode and not focused_pks:
        return EmptyFocusedOverview(shop_pk, w_start, w_end, calculated_at)
    (
        fx_basis, fx_usd_cny, fx_usd_vnd, vnd_per_cny, reporting_timezone,
        fee_table_available, price_table_available, ws_dt, we_dt,
        projection_sample_start, projection_sample_end, projection_as_of_end,
        ad_start, ad_end, paid_statuses, st0, st1,
    ) = _resolve_window_bounds(
        sess, preflight=preflight, shop_pk=shop_pk, w_start=w_start,
        w_end=w_end, projection_lookback_days=projection_lookback_days,
        calculated_at=calculated_at, log=log,
    )
    cats, model_catalog, wide_cats, active_pks = _select_window_catalogs(
        preflight=preflight, only_spu_pk=only_spu_pk, wide_totals=wide_totals,
        focus_catalog=focus_catalog, focus_mode=focus_mode,
        focused_pks=focused_pks,
    )
    (
        detail_pks, selected_pks, common_fact_params,
        paid_fact_params, projection_params,
    ) = _build_fact_params(
        cats=cats, wide_cats=wide_cats, ws_dt=ws_dt, we_dt=we_dt,
        paid_statuses=paid_statuses, st0=st0, st1=st1,
        projection_sample_start=projection_sample_start,
        projection_sample_end=projection_sample_end,
        projection_as_of_end=projection_as_of_end,
    )
    facts, price_request = _build_fact_queries_and_read(
        sess, selected_pks=selected_pks, ad_start=ad_start, ad_end=ad_end,
        common_fact_params=common_fact_params, paid_fact_params=paid_fact_params,
        projection_params=projection_params, resolve_shop_lines=resolve_shop_lines,
        shop_pk=shop_pk, fee_table_available=fee_table_available,
        manual_costs_only=manual_costs_only, ws_dt=ws_dt, we_dt=we_dt,
        price_table_available=price_table_available,
    )
    (
        shop_fee, ad_map, ad_delivery_map, sales_map, rs_map, refund_map,
        projection_map, projection_scope_counts_row, cost_map, price_stats,
    ) = _map_window_fact_rows(
        facts=facts, cats=cats, wide_cats=wide_cats, selected_pks=selected_pks,
        fee_fresh_before=fee_fresh_before, calculated_at=calculated_at,
        fx_basis=fx_basis, price_request=price_request,
        price_table_available=price_table_available,
    )
    (
        all_rows, current_by_spu, total_spend, total_net_revenue_cny,
        total_strict_full_loss_cost, wide_pks, contributions, forecast_total,
        model_spend, model_total, sources, groups, model_products,
    ) = _init_window_accumulators(
        wide_cats=wide_cats, publish_current=publish_current, sess=sess,
        shop_pk=shop_pk, w_start=w_start, w_end=w_end,
        model_profit=model_profit, model_projection=model_projection,
        calculated_at=calculated_at, focus_mode=focus_mode, ad_map=ad_map,
        focused_pks=focused_pks, fx_usd_cny=fx_usd_cny, vnd_per_cny=vnd_per_cny,
        model_catalog=model_catalog,
    )
    (
        all_rows, current_by_spu, active_pks, total_spend, total_net_revenue_cny,
        total_strict_full_loss_cost,
    ) = _build_window_rows(
        wide_cats=wide_cats, ad_map=ad_map, sales_map=sales_map, rs_map=rs_map,
        refund_map=refund_map, projection_map=projection_map, cost_map=cost_map,
        shop_fee=shop_fee, fx_usd_cny=fx_usd_cny, fx_usd_vnd=fx_usd_vnd,
        vnd_per_cny=vnd_per_cny, contributions=contributions,
        forecast_total=forecast_total, model_profit=model_profit,
        model_products=model_products, publish_current=publish_current,
        focus_mode=focus_mode, include_without_activity=include_without_activity,
        detail_pks=detail_pks, ad_delivery_map=ad_delivery_map,
        all_rows=all_rows, current_by_spu=current_by_spu, active_pks=active_pks,
        total_spend=total_spend, total_net_revenue_cny=total_net_revenue_cny,
        total_strict_full_loss_cost=total_strict_full_loss_cost,
    )

    # 明细行 = 目录过滤后的集合（无活动的行仍受旧开关约束）；大盘行 = 宽集合
    # 里的全部 SPU。目录过滤与活动范围都只改明细，不改大盘 totals。
    detail_rows = [row for row in all_rows if int(row["spu_pk"]) in detail_pks]
    wide_rows = [row for row in all_rows if int(row["spu_pk"]) in wide_pks]
    if publish_current is not None:
        wide_rows = [row for row in wide_rows if row["spu_pk"] in active_pks]
    # 搜索只改变明细行，不改变大盘 totals。
    listing_rows = detail_rows
    if q and (report_v2 or shop_pk is not None):
        needle = q.casefold()
        listing_rows = [
            row
            for row in detail_rows
            if needle in str(row["spu_id"] or "").casefold()
            or needle in str(row["title"] or "").casefold()
        ]

    # 排序（None 沉底；spend 后以 spu_pk ASC 最终决胜，分页稳定）。
    def _key(r: dict) -> tuple[bool, Decimal, Decimal, int]:
        if sort_field == "current_net_profit":
            v = current_by_spu[int(r["spu_pk"])].net_profit_cny
        elif is_price_sort_field(sort_field):
            v = price_sort_value(price_stats, sort_field, int(r["spu_pk"]))
        else:
            v = r[sort_field]
        return ranking_key(v, r["spend"], r["spu_pk"], ascending)

    # 投广筛选和目录筛选只收窄明细。
    if ad_delivery != "all":
        listing_rows = [
            row
            for row in listing_rows
            if ad_delivery_filter_matches(
                row["ad_delivery"]["code"], ad_delivery
            )
        ]

    if publish_current is None:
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
        "gmv_ad": sum((r["gmv_ad"] for r in wide_rows), Decimal(0)),
        "net_revenue": sum((r["net_revenue"] for r in wide_rows), Decimal(0)),
        "cogs_total": sum((r["cogs_total"] for r in wide_rows), Decimal(0)),
    }
    if focus_mode and model_spend != money_total["spend"]:
        raise ValueError("focus advertising spend does not reconcile")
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
    if focus_mode:
        del scope_queries["unattributed"]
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

    if forecast_total is not None:
        if model_profit:
            projection_totals_source["projected_net_revenue"] = forecast_total.projected_net_revenue
        projection_totals_source["projected_net_profit"] = model_total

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
        net_profit=model_total if model_profit else sum((r["net_profit"] for r in wide_rows), Decimal(0)),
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
    unattributed = next(iter(scope_facts.get("unattributed", [])), None)

    warnings: list[str] = []
    if any(row["cost_source"] == "DEFAULT_K1" for row in (wide_rows if report_v2 else detail_rows)):
        warnings.append("default_unit_cost_used")
    if any(row["settled_order_count"] < row["order_count"] for row in (wide_rows if report_v2 else detail_rows)):
        warnings.append("unsettled_orders_estimated")
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：投影相关 warning 不再产出。
    # if any(
    #     row["projection_status"] is ProjectionStatus.INSUFFICIENT_SAMPLE
    #     for row in detail_rows
    # ):
    #     warnings.append("projection_insufficient_sample")
    # if any(row["unsettled_order_count"] > 0 for row in (wide_rows if report_v2 else detail_rows)):
    #     warnings.append("projection_uses_completed_order_full_loss_rate")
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

    # 2026-12-13 统计投影下线（逻辑保留待恢复）：不再构造 ProjectionBasis，
    # basis.projection 置 None；meta.projection 由 spu_roi.py 输出下线标记。
    # projection_totals = projection_totals_source
    # projection_warnings = list(
    #     projection_warning_codes(
    #         projection_totals["projection_status"],
    #         projection_totals["projection_delivered_basis_order_count"],
    #     )
    # )
    # if shop_pk is None:
    #     projection_scope = "all shops plus applied SPU selection"
    # elif selection.__class__.__name__ == "ActivitySelection":
    #     projection_scope = f"shop_pk={shop_pk}"
    # else:
    #     projection_scope = f"shop_pk={shop_pk} plus applied SPU selection"
    # projection_basis = ProjectionBasis(
    #     status=projection_totals["projection_status"],
    #     warnings=tuple(projection_warnings),
    #     as_of=projection_window.as_of,
    #     lookback_days=projection_policy.lookback_days,
    #     maturity_lag_days=projection_policy.maturity_lag_days,
    #     sample_start=projection_window.sample_start,
    #     sample_end=projection_window.sample_end,
    #     basis_order_count=projection_totals["projection_delivered_basis_order_count"],
    #     basis_full_loss_order_count=projection_totals["projection_delivered_full_loss_order_count"],
    #     completed_full_loss_rate=projection_totals["completed_full_loss_rate"],
    #     delivered_full_loss_rate=projection_totals["delivered_full_loss_rate"],
    #     scope_description=projection_scope,
    #     calculated_at=calculated_at,
    # )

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
        # 2026-12-13 统计投影下线（逻辑保留待恢复）：projection 基础信息不再挂载。
        # projection=projection_basis,
    )

    info = None
    if report_v2:
        returns = int(refund_scope_row["return_refund_order_count"]) if refund_scope_row else 0
        info = ReportInfo(
            kind="focused" if focus_mode else "shop" if shop_pk else "all",
            shop_by_spu={int(cat["spu_pk"]): int(cat["shop_pk"]) for cat in cats} if shop_pk is None else {},
            focused_pks=focused_pks, active_pks=frozenset(active_pks),
            base_count=len(wide_rows), return_refund_count=returns,
            return_refund_rate=_formula_v10.order_rate(returns, dashboard_orders.total_orders),
        )
    if publish_current is not None:
        from tts_erp_v2.analytics.forecast_audit.freshness import source_status

        from ._model_profit import read_model_profit

        # Publish immutable current values before the expensive ledger valuation.
        # No temporary trading profit may appear in the model profit column.
        current_profit = sum(
            (current_by_spu[r["spu_pk"]].net_profit_cny for r in wide_rows), Decimal(0)
        )
        publish_current(ProfitabilityOverview(
            report_info=info,
            preview_profit={pk: value.net_profit_cny for pk, value in current_by_spu.items()},
            items=tuple(SpuProfitability(**{**row, "net_profit": None}) for row in listing_rows),
            total=len(listing_rows), totals=totals, basis=basis, price_stats=price_stats,
            window_end=w_end,
        ), current_profit, active_pks)
        sources = source_status(sess, shop_pk, calculated_at, w_start, w_end)
        contributions, forecast_total, model_spend = read_model_profit(
            sess, shop_pk=shop_pk, catalog=wide_cats, start=w_start, end=w_end,
            now=calculated_at, usd_cny=fx_usd_cny, vnd_per_cny=vnd_per_cny, groups=groups,
        )
        model_total = forecast_total.profit(model_spend)
        totals = replace(
            totals, net_profit=model_total, projected_net_profit=model_total,
            projected_net_revenue=forecast_total.projected_net_revenue,
        )
        for row in listing_rows:
            value = contributions.setdefault(row["spu_pk"], ForecastTotal())
            row["net_profit"] = row["projected_net_profit"] = value.profit(row["spend"])
            row["projected_net_revenue"] = value.projected_net_revenue
        # The staged reader owns pagination, including global forecast ranking.
        limit = len(listing_rows)
        offset = 0
    page = listing_rows[offset : offset + limit]
    items = tuple(SpuProfitability(**row) for row in page)
    comparison = None
    comparison_rows = None
    if forecast_total is not None:
        # Preserve the engine's current result separately from the model
        # used for ranking and the top-line forecast. Filters only affect rows.
        comparison = ProfitComparison(
            current_net_profit=sum(
                (current_by_spu[r["spu_pk"]].net_profit_cny for r in wide_rows),
                Decimal(0),
            ),
            forecast_ad_spend=model_spend,
            forecast=forecast_total,
        )
        comparison_rows = {
            row.spu_pk: ProfitComparison(
                current_net_profit=current_by_spu[row.spu_pk].net_profit_cny,
                forecast_ad_spend=row.spend,
                forecast=contributions[row.spu_pk],
            )
            for row in items
        }
    return ProfitabilityOverview(
        report_info=info,
        items=items,
        total=len(listing_rows),
        totals=totals,
        basis=basis,
        price_stats=price_stats,
        sources=sources,
        forecast_total=comparison,
        forecast_by_spu=comparison_rows,
        window_end=w_end,
    )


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
