"""Row accumulation stages extracted verbatim from _window_query._query_spu_roi.

Each function owns one contiguous block of the original body. The block is
moved unchanged; values the block read from the enclosing scope are passed as
parameters and values it produced are returned, so the order of database
reads, exceptions, logging and callbacks is identical to the original
_query_spu_roi body.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from tts_erp_v2.analytics.forecast_audit.quality import ForecastTotal
from tts_erp_v2.analytics.spu_profitability import (
    _formula_v10,
)
from tts_erp_v2.analytics.spu_profitability._assembly import (
    assemble_projection,
    spu_window_facts_from_rows,
)
from tts_erp_v2.analytics.spu_profitability._context import (
    K1_DEFAULT_CNY,
)
from tts_erp_v2.analytics.spu_profitability._formula_v10 import FormulaOutput
from tts_erp_v2.analytics.spu_profitability._sql import (
    _AD_DELIVERY_NONE,
)
from tts_erp_v2.analytics.spu_profitability._types import (
    FormulaStatus,
)


def _init_window_accumulators(
    *,
    wide_cats: list,
    publish_current,
    sess: Session,
    shop_pk: int | None,
    w_start: date | None,
    w_end: date | None,
    model_profit: bool,
    model_projection: bool,
    calculated_at: datetime,
    focus_mode: bool,
    ad_map: dict,
    focused_pks: frozenset[int],
    fx_usd_cny: Decimal,
    vnd_per_cny: Decimal,
    model_catalog: list,
) -> tuple:
    all_rows: list[dict] = []
    current_by_spu: dict[int, FormulaOutput] = {}
    total_spend = Decimal(0)
    total_net_revenue_cny = Decimal(0)
    total_strict_full_loss_cost = Decimal(0)
    # 大盘集合 = 宽集合里的全部 SPU（目录过滤与活动范围都不影响它）。
    # 大盘口径（row_count 与 scope 计数）覆盖宽集合里的全部 SPU；建行仍只针对
    # 有活动的 SPU，避免为无活动 SPU 白算公式与投影。
    wide_pks = {int(cat["spu_pk"]) for cat in wide_cats}
    contributions: dict[int, ForecastTotal] = {}
    forecast_total = None
    model_spend = Decimal(0)
    model_total = None
    sources = None
    groups = None
    model_products = set()
    if publish_current is not None:
        from ._model_profit import order_groups

        groups = list(order_groups(sess, shop_pk, w_start, w_end))
        # _allocate always returns every product key, even for missing valuations.
        model_products = {
            key for _, _, orders in groups for order in orders
            for key in order["product_pks"] if key is not None
        }
    elif model_profit or model_projection:
        from tts_erp_v2.analytics.forecast_audit.freshness import source_status

        sources = source_status(sess, shop_pk, calculated_at, w_start, w_end)
        from ._model_profit import read_model_profit

        focus_spend = None
        if focus_mode:
            focus_spend = sum(
                (Decimal(ad["spend"] or 0) * fx_usd_cny
                 for pk, ad in ad_map.items() if pk in focused_pks), Decimal(0)
            )
        contributions, forecast_total, model_spend = read_model_profit(
            focus_pks=focused_pks if focus_mode else None, focus_spend=focus_spend,
            session=sess, shop_pk=shop_pk, catalog=model_catalog, start=w_start, end=w_end,
            now=calculated_at, usd_cny=fx_usd_cny, vnd_per_cny=vnd_per_cny,
        )
        model_total = forecast_total.profit(model_spend)
    return (
        all_rows, current_by_spu, total_spend, total_net_revenue_cny,
        total_strict_full_loss_cost, wide_pks, contributions, forecast_total,
        model_spend, model_total, sources, groups, model_products,
    )


def _build_window_rows(
    *,
    wide_cats: list,
    ad_map: dict,
    sales_map: dict,
    rs_map: dict,
    refund_map: dict,
    projection_map: dict,
    cost_map: dict,
    shop_fee: dict,
    fx_usd_cny: Decimal,
    fx_usd_vnd: Decimal,
    vnd_per_cny: Decimal,
    contributions: dict,
    forecast_total,
    model_profit: bool,
    model_products: set,
    publish_current,
    focus_mode: bool,
    include_without_activity: bool,
    detail_pks: set,
    ad_delivery_map: dict,
    all_rows: list,
    current_by_spu: dict,
    active_pks: set,
    total_spend: Decimal,
    total_net_revenue_cny: Decimal,
    total_strict_full_loss_cost: Decimal,
) -> tuple:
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
        formula = _formula_v10.calculate(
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
            or (model_profit and (pk in contributions or pk in model_products))
        )
        # 明细集合保留“无活动也进目录行”的旧开关；无活动的 SPU 不建行。
        if has_activity:
            active_pks.add(pk)
        if publish_current is None and not has_activity and not focus_mode and not (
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
        # 2026-12-13 统计投影下线（逻辑保留待恢复）：不再计算行级统计投影，
        # 恢复时解开下一行并把行级输出键还原为 projection.* 取值。
        # projection = _formula_v10.calculate_projection(proj_in)
        profit = formula.net_profit_cny
        # 2026-12-13 统计投影下线：原 projection 回退值（projection.projected_net_profit_cny）置 None，
        # 仅保留 V15 模型预测（forecast_total/contributions）输出。
        projected_profit = None
        if forecast_total is not None:
            projected_profit = contributions.setdefault(pk, ForecastTotal()).profit(formula.spend_cny)
            # Only legacy model_projection retains current profit in net_profit.
            if model_profit:
                profit = projected_profit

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
                "net_profit": profit,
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
                # 2026-12-13 统计投影下线（逻辑保留待恢复）：成熟样本统计与状态不再输出，键保留置 None。
                # "projection_status": projection.status,
                "projection_status": None,
                # "projection_basis_order_count": proj_in.projection_basis_order_count,
                "projection_basis_order_count": None,
                # "projection_basis_qty": int(proj_in.projection_basis_qty),
                "projection_basis_qty": None,
                # "projection_basis_sales": proj_in.projection_basis_sales_cny,
                "projection_basis_sales": None,
                # "projection_basis_refund_amount": proj_in.projection_basis_refund_amount_cny,
                "projection_basis_refund_amount": None,
                # "projection_terminal_basis_order_count": proj_in.projection_terminal_basis_order_count,
                "projection_terminal_basis_order_count": None,
                # "projection_terminal_basis_sales": proj_in.projection_terminal_basis_sales_cny,
                "projection_terminal_basis_sales": None,
                # "projection_terminal_full_loss_sales": proj_in.projection_terminal_full_loss_sales_cny,
                "projection_terminal_full_loss_sales": None,
                # "projection_terminal_full_loss_order_count": proj_in.projection_terminal_full_loss_order_count,
                "projection_terminal_full_loss_order_count": None,
                # "projection_terminal_full_loss_qty": int(proj_in.projection_terminal_full_loss_qty),
                "projection_terminal_full_loss_qty": None,
                # "projection_completed_basis_order_count": proj_in.projection_completed_basis_order_count,
                "projection_completed_basis_order_count": None,
                # "projection_completed_full_loss_order_count": proj_in.projection_completed_full_loss_order_count,
                "projection_completed_full_loss_order_count": None,
                # "projection_delivered_basis_order_count": proj_in.projection_delivered_basis_order_count,
                "projection_delivered_basis_order_count": None,
                # "projection_delivered_full_loss_order_count": proj_in.projection_delivered_full_loss_order_count,
                "projection_delivered_full_loss_order_count": None,
                # "projection_refund_amount_rate": projection.refund_amount_rate,
                "projection_refund_amount_rate": None,
                # "completed_full_loss_rate": projection.completed_full_loss_rate,
                "completed_full_loss_rate": None,
                # "delivered_full_loss_rate": projection.delivered_full_loss_rate,
                "delivered_full_loss_rate": None,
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
                # 2026-12-13 统计投影下线（逻辑保留待恢复）：全部 projected_* 预测值不再输出，键保留置 None；
                # 例外：projected_net_profit 走 V15 模型预测（forecast_total），
                # projected_net_revenue 在 model_profit 模式下走模型预测收入。
                # "projected_future_refund_amount": projection.projected_future_refund_amount_cny,
                "projected_future_refund_amount": None,
                # "projected_terminal_refund_amount": projection.projected_terminal_refund_amount_cny,
                "projected_terminal_refund_amount": None,
                # "projected_future_full_loss_order_count": projection.projected_future_full_loss_order_count,
                "projected_future_full_loss_order_count": None,
                # "projected_future_full_loss_qty": projection.projected_future_full_loss_qty,
                "projected_future_full_loss_qty": None,
                # "projected_terminal_full_loss_qty": projection.projected_terminal_full_loss_qty,
                "projected_terminal_full_loss_qty": None,
                # "projected_full_loss_cost": projection.projected_full_loss_cost_cny,
                "projected_full_loss_cost": None,
                # "projected_unsettled_net": projection.projected_unsettled_net_cny,
                "projected_unsettled_net": None,
                # "projected_net_revenue": (
                #     contributions[pk].projected_net_revenue
                #     if model_profit else projection.projected_net_revenue_cny
                # ),
                "projected_net_revenue": (
                    contributions[pk].projected_net_revenue if model_profit and forecast_total is not None else None
                ),
                # "projected_net_profit": projected_profit,
                "projected_net_profit": projected_profit,
                # "projected_roi_real": projection.projected_roi_real,
                "projected_roi_real": None,
                # "projected_roi_breakeven": projection.projected_roi_breakeven,
                "projected_roi_breakeven": None,
                # "projected_nc_prime": projection.projected_nc_prime_cny,
                "projected_nc_prime": None,
                # "projected_cogs_kept": projection.projected_cogs_kept_cny,
                "projected_cogs_kept": None,
                # "projected_ad_gmv": projection.projected_ad_gmv_cny,
                "projected_ad_gmv": None,
                # "projected_ad_system_actual_roi": projection.projected_ad_system_actual_roi,
                "projected_ad_system_actual_roi": None,
                # "projected_ad_system_max_ad_spend": projection.projected_ad_system_max_ad_spend_cny,
                "projected_ad_system_max_ad_spend": None,
                # "projected_ad_system_breakeven_roi": projection.projected_ad_system_breakeven_roi,
                "projected_ad_system_breakeven_roi": None,
            }
        )
        if has_activity:
            total_spend += formula.spend_cny
            total_net_revenue_cny += formula.net_revenue_cny
            total_strict_full_loss_cost += formula.strict_full_loss_cost_cny
    return (
        all_rows, current_by_spu, active_pks, total_spend,
        total_net_revenue_cny, total_strict_full_loss_cost,
    )
