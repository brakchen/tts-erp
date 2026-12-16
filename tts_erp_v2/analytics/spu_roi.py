"""HTTP adapter for the v10 SPU profitability deep module.

The historical module name and ``/v2/analytics/spu-roi`` URLs are stable wire
contracts.  PostgreSQL queries and profitability behavior live behind
``tts_erp_v2.analytics.spu_profitability``; this adapter only validates query
parameters, serializes exact domain values, and maps domain failures to HTTP.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import (
    REFUND_RATE_ALERT_THRESHOLD,
    REPORTING_TIMEZONE,
    FocusedSelection,
    FxRateUnavailable,
    PriceCoverage,
    PriceFxUnavailable,
    PriceMetric,
    PriceStatsOverview,
    ProfitabilityListing,
    ProfitScope,
    ProjectionPolicy,
    ReportingTimezoneUnavailable,
    RowView,
    SortDirection,
    SortField,
    SpuPriceStats,
    is_price_sort_field,
    read_listing,
    read_overview,
    read_report,
)
from tts_erp_v2.analytics.spu_profitability._types import EmptyFocusedOverview
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.query_params import parse_spu_ids
from tts_erp_v2.api.v2._common import error_response, request_id

_MONEY_Q = Decimal("0.0001")
_RATIO_Q = Decimal("0.01")
_RATE_Q = Decimal("0.0001")

_MONEY_FIELDS = {
    "spend",
    "gmv_ad",
    "sales",
    "gmv_sales",
    "refund_only_amount",
    "refund_return_amount",
    "refund_net_amount",
    "refund_cancelled_amount",
    "strict_full_loss_cost",
    "net_profit",
    "platform_fee",
    "cpa",
    "unit_cost_used",
    "net_revenue",
    "settled_net",
    "unsettled_net",
    "settled_sales",
    "unsettled_sales",
    "cogs_sold",
    "strict_full_loss_cancelled_cogs",
    "cogs_total",
    "gmv",
    "effective_sales",
    "ad_system_max_ad_spend",
    "ad_system_remaining_ad_spend_capacity",
    "line_gmv",
    "settled_net_share",
    "refund_amount",
    "amount",
    "amount_vnd",
    "projection_basis_sales",
    "projection_basis_refund_amount",
    "projection_terminal_basis_sales",
    "projection_terminal_full_loss_sales",
    "unresolved_unsettled_sales",
    "full_loss_exposure_unsettled_sales",
    "confirmed_unsettled_refund_amount",
    "confirmed_full_loss_exposure_refund_amount",
    "projected_future_refund_amount",
    "projected_terminal_refund_amount",
    "projected_full_loss_cost",
    "projected_unsettled_net",
    "projected_net_revenue",
    "projected_net_profit",
    "projected_nc_prime",
    "projected_cogs_kept",
    "projected_ad_gmv",
    "projected_ad_system_max_ad_spend",
}
_RATIO_FIELDS = {
    "roi_l0",
    "cancel_rate",
    "refund_rate_qty",
    "refund_rate",
    "refund_amount_rate",
    "roi_real",
    "roi_breakeven",
    "strict_full_loss_rate",
    "strict_full_loss_qty_rate",
    "share_ratio",
    "ad_system_actual_roi",
    "ad_system_breakeven_roi",
    "projected_roi_real",
    "projected_roi_breakeven",
    "projected_ad_system_actual_roi",
    "projected_ad_system_breakeven_roi",
}
_TOTAL_RATE_FIELDS = {"refund_rate", "strict_full_loss_rate", "cancel_rate"}
# fee_rate_used 与 DB 的 NUMERIC(8,6) 同量级，用 4 位小数与 meta.fee.rate 对齐。
_FOUR_DECIMAL_RATIO_FIELDS = {
    "effective_order_rate",
    "share_ratio",
    "fee_rate_used",
    "projection_refund_amount_rate",
    "completed_full_loss_rate",
    "delivered_full_loss_rate",
}

_COST_ASSUMPTION = (
    "按 SPU 解析：使用当前有效的统一采购价(PURCHASE_PRICE)；"
    "未命中 → 默认 40 CNY/件；"
    "DEFAULT_K1 行页面显示‘缺成本’标识，可补录"
)
_FEE_NOTE = (
    "平台佣金=平台从销售额直接扣除的全部费用；已结算=SETTLEMENT 实到账；"
    "未结算=sales×(1−r̂)×(1−SPU退款率)；信息列不重复计入净利。"
    "r̂ 优先级：页面覆写 > 店铺实测（近180天已结算单 Σ|FEE|/Σ行GMV，行GMV=客户实付；"
    "每24h重算，窗口内有一单已结算即产出） > 全局基线 0.308"
)
_PNL_HINTS = {
    "net_revenue": "净收入 = 已结算 SETTLEMENT 分摊 + 未结算净额估算",
    "cogs": (
        "采购成本按各 SPU 的当前有效采购单价乘以计成本件数后汇总；"
        "计成本件数为已付款商品件数，加上未包含在其中的严格全损取消件数。"
        "包含全部已确认全损货本，每件只计一次；历史经营窗口按当前采购价重估，"
        "缺价使用默认 40 CNY/件估算。汇总跟随店铺、已应用 SPU 和经营日期，不受分页影响"
    ),
    "ad_spend": "广告消耗 = mixed_real_cost；服务端按汇率快照换算为 CNY",
    "net_profit": "净利润 = 净收入 − 货本 − 广告消耗",
    "settled": "已结算部分使用 SETTLEMENT 实际到账净额",
    "unsettled": "未结算部分使用行级 fee_rate_used 与 SPU 退款率估算",
    "cogs_sold": "售出件使用已付款白名单订单的实际售出件数",
    "cogs_full_loss": "取消单只有符合严格全损判定时才按件数计入货本",
}
_SUMMARY_HINTS = {
    "cogs_total": _PNL_HINTS["cogs"],
    "strict_full_loss_cost": (
        "全部已确认严格全损件数对应的货本，包含符合条件的海外取消全损；"
        "是采购成本的其中项，计算净利润时不再额外扣除"
    ),
}
_DEFAULT_COST_ALERT_MESSAGE = "无人工或已核实采购成交价，使用后端默认成本估算"
_REFUND_RATE_ALERT_MESSAGE = "退款率超过后端配置的警戒线"
_UNSETTLED_ALERT_MESSAGE = "含未结算订单，净收入和净利润包含估算"
_FEE_FALLBACK_MESSAGE = (
    "未使用店铺实测费率：窗口内无可用已结算样本或费率快照已过期，"
    "由后端按全局基线估算"
)
_PROJECTION_NOTE = (
    "按店铺及已应用 SPU 范围，截至店铺本地 as-of 日期预测尚未送达的未结算订单；"
    "预测样本窗口独立于报表日期范围。成熟样本只包含有送达证据的已付款订单"
    "（订单状态 DELIVERED/COMPLETED、物流状态 DELIVERED、delivered_at 或 "
    "50101 事件任一确认），包含已结算和已送达未结算；全损分子=同一送达样本中"
    "终局物流全损、到达海外或送达后最终全额退款的订单，以及完结的退货退款"
    "（RETURN_AND_REFUND）订单。跨境业务没有海外仓，退货退款与全额退款"
    "都无法重新入库销售。该已送达订单全损率同时用于预测风险订单数、件数和收入折损。"
    "已送达但结算滞后的订单不再预测；已确认结果只扣一次，货本和广告费不重复扣除。"
)


def _fmt(value: Decimal | None, quantum: Decimal) -> str | None:
    if value is None:
        return None
    return format(value.quantize(quantum, rounding=ROUND_HALF_UP), "f")


def _fmt_rate(value: Decimal) -> str:
    """费率统一 4 位小数（与行级 ``fee_rate_used`` 同精度，避免 DB
    NUMERIC(8,6) 尾零直接外泄成 "0.359000" 这类前后端不一致的写法）。"""
    return format(value.quantize(_RATE_Q, rounding=ROUND_HALF_UP), "f")


def _wire_value(key: str, value: Any, *, totals: bool = False) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        if key in _MONEY_FIELDS:
            return _fmt(value, _MONEY_Q)
        if totals and key in _TOTAL_RATE_FIELDS:
            return _fmt(value, _RATE_Q)
        if key in _FOUR_DECIMAL_RATIO_FIELDS:
            return _fmt(value, _RATE_Q)
        if key in _RATIO_FIELDS:
            return _fmt(value, _RATIO_Q)
        return str(value)
    if is_dataclass(value):
        return {
            field.name: _wire_value(
                field.name, getattr(value, field.name), totals=totals
            )
            for field in fields(value)
        }
    if isinstance(value, Mapping):
        return {str(k): _wire_value(str(k), v, totals=totals) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_wire_value(key, item, totals=totals) for item in value]
    return value


def _row_payload(row) -> dict[str, Any]:
    payload = {
        field.name: _wire_value(field.name, getattr(row, field.name))
        for field in fields(row)
    }
    payload.update(
        {
            "profit_status": row.profit_status,
            "roi_status": row.roi_status,
            "has_unsettled_orders": row.has_unsettled_orders,
            "uses_default_unit_cost": row.uses_default_unit_cost,
            "refund_rate_alert": row.refund_rate_alert,
        }
    )
    return payload


def _totals_payload(totals) -> dict[str, Any]:
    payload = {
        field.name: _wire_value(field.name, getattr(totals, field.name), totals=True)
        for field in fields(totals)
    }
    payload.update(
        {
            "profit_status": totals.profit_status,
            "roi_status": totals.roi_status,
        }
    )
    return payload


def _price_metric_payload(metric: PriceMetric) -> dict[str, Any]:
    """一个价格的 wire 对象：CNY 四位小数字符串或 null + 独立字段覆盖计数。"""
    return {
        "mean": _fmt(metric.mean_cny, _MONEY_Q),
        "median": _fmt(metric.median_cny, _MONEY_Q),
        "eligibleQuantity": metric.eligible_quantity,
        "observedQuantity": metric.observed_quantity,
        "missingQuantity": metric.missing_quantity,
        "invalidQuantity": metric.invalid_quantity,
        "observedLineCount": metric.observed_line_count,
        "missingLineCount": metric.missing_line_count,
        "invalidLineCount": metric.invalid_line_count,
        "coverageRatio": _fmt(metric.coverage_ratio, _MONEY_Q),
        "status": metric.status.value,
        "source": metric.source.value,
        "estimated": metric.estimated,
    }


def _price_stats_payload(stats: SpuPriceStats) -> dict[str, Any]:
    return {
        "purchase": _price_metric_payload(stats.purchase),
        "originalSale": _price_metric_payload(stats.original_sale),
        "paid": _price_metric_payload(stats.paid),
    }


def _price_coverage_payload(coverage: PriceCoverage) -> dict[str, Any]:
    """人口分类计数（互斥）；不算物理件数的不确定量只出行数。"""
    return {
        "eligibleLineCount": coverage.eligible_line_count,
        "eligibleQuantity": coverage.eligible_quantity,
        "excludedUnpaidQuantity": coverage.excluded_unpaid_quantity,
        "excludedOnHoldQuantity": coverage.excluded_on_hold_quantity,
        "excludedCancelledQuantity": coverage.excluded_cancelled_quantity,
        "excludedGiftQuantity": coverage.excluded_gift_quantity,
        "unknownGiftQuantity": coverage.unknown_gift_quantity,
        "unknownStatusQuantity": coverage.unknown_status_quantity,
        "invalidQuantityLineCount": coverage.invalid_quantity_line_count,
        "excludedValidQuantity": coverage.excluded_valid_quantity,
        "missingCurrencyQuantity": coverage.missing_currency_quantity,
        "fxUnavailableQuantity": coverage.fx_unavailable_quantity,
        "missingObservationLineCount": coverage.missing_observation_line_count,
    }


def _price_meta(
    result, price_stats: PriceStatsOverview, price_sort: str | None
) -> dict[str, Any]:
    """价格模块的 meta 片段（与结果同一读快照的 calculatedAt/FX/成本基准）。"""
    basis = result.basis
    return {
        "calculatedAt": _iso_utc(basis.calculated_at),
        "priceCurrency": "CNY",
        "priceFx": {
            "snapshotId": basis.fx.snapshot_id,
            "asOfAt": _iso_utc(basis.fx.as_of),
            "conversionPolicy": "native_line_currency_to_cny_before_aggregation",
        },
        "priceCost": {
            "basisFingerprint": price_stats.cost_basis_fingerprint,
            "asOfAt": _iso_utc(basis.calculated_at),
            "defaultK1Cny": _fmt(price_stats.default_k1_cny, _MONEY_Q),
            "estimated": price_stats.cost_basis_estimated,
        },
        "priceSort": price_sort,
    }


def _estimate_payload(estimate) -> dict[str, Any] | None:
    """序列化一个店铺费率实测快照（无快照 → None）。"""
    if estimate is None:
        return None
    return {
        "calculated_on": estimate.calculated_on.isoformat(),
        "calculated_at": estimate.calculated_at.isoformat(),
        "lookback_days": estimate.lookback_days,
        "kept_order_count": estimate.kept_order_count,
        "kept_line_gmv": str(estimate.kept_line_gmv),
        "window_line_gmv": str(estimate.window_line_gmv),
        "kept_share": _fmt_rate(estimate.kept_share),
        "total_fee": str(estimate.total_fee),
        "currency": estimate.currency,
    }


def _iso_utc(ts: datetime) -> str:
    """Serialize a UTC-semantic timestamp with an offset so the page can format it."""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC).isoformat()


def _meta_payload(
    result, scope: ProfitScope
) -> dict[str, Any]:
    basis = result.basis
    if scope.start_date is None and scope.end_date is None and result.window_end is None:
        window_note = (
            "销售/退款=全历史(未裁剪,可传 w_start/w_end)；"
            "概览单量/GMV 按下单状态全量累计"
        )
    else:
        window_note = (
            "销售/退款已裁剪至日期窗口；ad 同窗口裁剪；退款跟随原订单，统一按 "
            "下单时间 order_time 归属（order_time 缺失时兜底 paid_at）"
        )
    return {
        "fx": {
            "usd_vnd": _fmt(basis.fx.usd_vnd, _MONEY_Q),
            "cny_usd": _fmt(basis.fx.cny_usd, _MONEY_Q),
            "usd_cny": format(basis.fx.usd_cny, "f"),
            "cny_vnd": format(basis.fx.usd_vnd / basis.fx.usd_cny, "f"),
            "vnd_cny": format(basis.fx.usd_cny / basis.fx.usd_vnd, "f"),
            "as_of": basis.fx.as_of.astimezone(REPORTING_TIMEZONE).date().isoformat(),
            "as_of_at": _iso_utc(basis.fx.as_of),
            "snapshot_id": basis.fx.snapshot_id,
            "source": "fx-cache",
        },
        "cost_assumption": _COST_ASSUMPTION,
        "fee": {
            "mode": "baseline",
            "source": basis.fee_source,
            "rate": _fmt_rate(basis.fee_rate),
            "override": None,
            "degraded": any(entry.source == "baseline" for entry in basis.fee_per_shop),
            "fallback_message": _FEE_FALLBACK_MESSAGE,
            "per_shop": [
                {
                    "shop_pk": entry.shop_pk,
                    "shop_name": entry.shop_name,
                    "rate": _fmt_rate(entry.fee_rate),
                    "source": entry.source,
                    "fallback_reason": entry.fallback_reason,
                    "estimate": _estimate_payload(entry.estimate),
                }
                for entry in basis.fee_per_shop
            ],
            "note": _FEE_NOTE,
        },
        "window": {
            "timezone": REPORTING_TIMEZONE.key,
            "first_day": basis.ad_first_day.isoformat() if basis.ad_first_day else None,
            "last_day": basis.ad_last_day.isoformat() if basis.ad_last_day else None,
            "coverage_first_day": (
                basis.coverage_first_day.isoformat()
                if basis.coverage_first_day
                else None
            ),
            "coverage_last_day": (
                basis.coverage_last_day.isoformat() if basis.coverage_last_day else None
            ),
            "note": window_note,
        },
        "unattributed_refund_lines": basis.unattributed_refund_lines,
        "warnings": list(basis.warnings),
        "computed_at": basis.calculated_at.isoformat(),
        "rubric_version": basis.rubric_version,
        "presentation": {
            "rubric_label": f"盈利 {basis.rubric_version}",
            "refund_rate_alert_threshold": _fmt_rate(
                REFUND_RATE_ALERT_THRESHOLD
            ),
            "refund_rate_alert_message": _REFUND_RATE_ALERT_MESSAGE,
            "default_cost_alert_message": _DEFAULT_COST_ALERT_MESSAGE,
            "unsettled_alert_message": _UNSETTLED_ALERT_MESSAGE,
            "pnl_hints": _PNL_HINTS,
            "summary_hints": _SUMMARY_HINTS,
        },
        "currency": {
            "display": basis.display_currency,
            "native": {"ad": "USD", "sales_refund": "VND", "cost": "CNY"},
        },
        # 2026-12-13 统计投影下线（逻辑保留待恢复）：meta.projection 的完整构造注释保留如下，
        # 现在只输出下线标记，前端据 status == "offline" 隐藏投影展示区。
        # "projection": {
        #     "timezone": REPORTING_TIMEZONE.key,
        #     "status": (
        #         basis.projection.status.value
        #         if basis.projection is not None
        #         else None
        #     ),
        #     "warnings": (
        #         list(basis.projection.warnings)
        #         if basis.projection is not None
        #         else []
        #     ),
        #     "as_of": (
        #         basis.projection.as_of.isoformat()
        #         if basis.projection is not None
        #         else None
        #     ),
        #     "lookback_days": (
        #         basis.projection.lookback_days
        #         if basis.projection is not None
        #         else 30
        #     ),
        #     "maturity_lag_days": (
        #         basis.projection.maturity_lag_days
        #         if basis.projection is not None
        #         else 7
        #     ),
        #     "sample_start": (
        #         basis.projection.sample_start.isoformat()
        #         if basis.projection is not None
        #         else None
        #     ),
        #     "sample_end": (
        #         basis.projection.sample_end.isoformat()
        #         if basis.projection is not None
        #         else None
        #     ),
        #     "basis_order_count": (
        #         basis.projection.basis_order_count
        #         if basis.projection is not None
        #         else 0
        #     ),
        #     "basis_full_loss_order_count": (
        #         basis.projection.basis_full_loss_order_count
        #         if basis.projection is not None
        #         else 0
        #     ),
        #     "completed_full_loss_rate": (
        #         _fmt_rate(basis.projection.completed_full_loss_rate)
        #         if basis.projection is not None
        #         and basis.projection.completed_full_loss_rate is not None
        #         else None
        #     ),
        #     "delivered_full_loss_rate": (
        #         _fmt_rate(basis.projection.delivered_full_loss_rate)
        #         if basis.projection is not None
        #         and basis.projection.delivered_full_loss_rate is not None
        #         else None
        #     ),
        #     "scope": (
        #         basis.projection.scope_description
        #         if basis.projection is not None
        #         else "shop_pk scope"
        #     ),
        #     "calculated_at": (
        #         _iso_utc(basis.projection.calculated_at)
        #         if basis.projection is not None
        #         else _iso_utc(basis.calculated_at)
        #     ),
        #     "note": _PROJECTION_NOTE,
        #     "date_attribution": "COALESCE(order_time, paid_at)",
        #     "refund_sample": (
        #         "已送达样本订单：有送达/签收证据的已付款订单，"
        #         "包含已结算和已送达未结算"
        #     ),
        #     "full_loss_sample": (
        #         "同一送达样本中的终局物流全损、商品到达海外/已送达后"
        #         "最终全额退款，或完结退货退款（RETURN_AND_REFUND）的订单"
        #     ),
        #     "refund_amount_rate_source": (
        #         "兼容诊断字段：旧物流终态金额率，不参与当前预测"
        #     ),
        #     "completed_full_loss_rate_source": (
        #         "兼容字段：旧已完结口径全损订单数 ÷ 已完结订单数，"
        #         "不参与当前预测"
        #     ),
        #     "full_loss_rate_source": (
        #         "全损订单数（已送达全损+退货退款） ÷ 已送达样本订单数"
        #     ),
        #     "target": "店铺及已应用 SPU 范围内，截至本地 as-of 尚未送达的未结算风险订单，已确认结果只扣一次",
        #     "refund_target": "待完结风险订单费后收入 × 已送达订单全损率",
        #     "full_loss_target": (
        #         "尚未送达的未结算订单；订单状态 DELIVERED/COMPLETED，或物流状态、"
        #         "delivered_at、50101 事件任一确认已送达时排除；80101 退回卖家证据视为终局全损"
        #     ),
        #     "status_labels": {
        #         "available": "可预测",
        #         "no_unsettled_orders": "无未结算订单",
        #         "insufficient_sample": "样本不足",
        #     },
        # },
        "projection": {
            "status": "offline",
            "note": "统计投影已下线，逻辑保留待恢复",
        },
        "ad_system_roi": {
            "actual_formula": "广告归因GMV ÷ 广告实际消耗",
            "max_ad_spend_formula": "预计净结算收入 − 同范围采购成本 − 结算外必要成本",
            "breakeven_formula": "广告归因GMV ÷ 最大可承受广告费",
            "settlement_basis": "已结算实际到账 + 未结算净额估算",
            "cost_scope": "与收入同日期范围的售出货本 + 海外取消全损货本",
            "spend_basis": "mixed_real_cost 广告实际消耗；不混入广告赠金",
            "advertising_credit_status": "not_available_separately",
            "additional_costs_status": "not_modeled",
            "warning": (
                "当前未结构化录入退货运费、提现费、汇兑损失、包装耗材等"
                "结算外必要成本；广告系统保本ROI仅为已知成本下限估算"
            ),
        },
    }


def _profit_comparison_payload(comparison, *, projection_only: bool) -> dict[str, Any]:
    if projection_only:
        # Revenue remains the historical estimate in this profile. Do not
        # expose model costs as if they reconciled that different estimate.
        return {"forecast_quality": comparison.forecast.quality()}
    return {
        "current_net_profit": _fmt(comparison.current_net_profit, _MONEY_Q),
        "projected_cogs_total": _fmt(comparison.forecast.projected_cogs_total, _MONEY_Q),
        "forecast_ad_spend": _fmt(comparison.forecast_ad_spend, _MONEY_Q),
        "forecast_quality": comparison.forecast.quality(),
    }


_TABLE_FIELDS = (
    "spu_pk", "spu_id", "title", "status", "main_image_url", "shop_id", "shop_name",
    "ad_delivery", "uses_default_unit_cost", "spend", "ad_system_actual_roi",
    "ad_system_breakeven_roi", "ad_system_breakeven_roi_status", "total_orders",
    "effective_order_count", "effective_order_rate", "strict_full_loss_rate", "cancel_rate",
    "effective_sales", "net_profit", "profit_status", "refund_rate", "refund_rate_alert",
)


def _overview_payload(
    result, scope: ProfitScope, price_sort: str | None = None, *, projection_only: bool = False,
    compact: bool = False, cross_shop_focus: bool = False,
) -> dict:
    price_stats: PriceStatsOverview | None = result.price_stats
    items: list[dict[str, Any]] = []
    for row in result.items:
        payload = (
            {key: _wire_value(key, getattr(row, key)) for key in _TABLE_FIELDS}
            if compact else _row_payload(row)
        )
        if info := result.report_info:
            if cross_shop_focus:
                payload["shopPk"] = str(info.shop_by_spu[row.spu_pk])
            payload["isFocused"] = row.spu_pk in info.focused_pks if scope.shop_pk or cross_shop_focus else None
            payload["hasActivity"] = row.spu_pk in info.active_pks
        if result.preview_profit is not None:
            payload["current_net_profit"] = _fmt(result.preview_profit[row.spu_pk], _MONEY_Q)
        if result.forecast_by_spu is not None:
            payload.update(_profit_comparison_payload(
                result.forecast_by_spu[row.spu_pk], projection_only=projection_only or (compact and not result.report_info)
            ))
        if price_stats is not None:
            stats = price_stats.by_spu.get(row.spu_pk)
            if stats is not None:
                payload["priceStats"] = _price_stats_payload(stats)
                if not compact:
                    payload["priceCoverage"] = _price_coverage_payload(stats.coverage)
        items.append(payload)
    totals = _totals_payload(result.totals)
    if result.forecast_total is not None:
        totals.update(_profit_comparison_payload(
            result.forecast_total, projection_only=projection_only
        ))
    meta = _meta_payload(result, scope)
    if info := result.report_info:
        totals["returnRefundOrderCount"] = info.return_refund_count
        totals["returnRefundRate"] = _fmt(info.return_refund_rate, _RATE_Q)
        meta["reportScope"] = {
            "version": 2, "kind": info.kind,
            "shopPk": str(scope.shop_pk) if scope.shop_pk else None,
            "focusedCount": len(info.focused_pks) if scope.shop_pk or cross_shop_focus else None,
            "baseCount": info.base_count, "emptyFocus": False,
            "idleCount": len(info.focused_pks - info.active_pks) if info.kind == "focused" else None,
        }
    if result.forecast_total is not None or result.preview_profit is not None:
        meta["window"]["start"] = scope.start_date.isoformat() if scope.start_date else None
        meta["window"]["end"] = result.window_end.isoformat() if result.window_end else None
    if price_stats is not None:
        totals["priceStats"] = _price_stats_payload(price_stats.totals)
        totals["priceCoverage"] = _price_coverage_payload(price_stats.totals.coverage)
        meta.update(_price_meta(result, price_stats, price_sort))
    return {
        "items": items,
        "total": result.total,
        "totals": totals,
        "meta": meta,
    }


def _listing_payload(result: ProfitabilityListing) -> dict[str, Any]:
    items = []
    for row in result.items:
        # roi_real is needed for the existing default sort, not rendered.
        item = {key: _wire_value(key, value) for key, value in row.items() if key != "roi_real"}
        stats = result.price_stats.by_spu.get(int(row["spu_pk"])) if result.price_stats else None
        if stats is not None:
            item["priceStats"] = {
                name: {"mean": _fmt(metric.mean_cny, _MONEY_Q),
                       "median": _fmt(metric.median_cny, _MONEY_Q),
                       **({"estimated": metric.estimated} if name == "purchase" else {})}
                for name, metric in (("purchase", stats.purchase),
                                     ("originalSale", stats.original_sale), ("paid", stats.paid))
            }
        items.append(item)
    return {
        "items": items, "total": result.total,
        "meta": {"fx": {"as_of_at": _iso_utc(result.fx.as_of)},
                 "presentation": {"default_cost_alert_message": _DEFAULT_COST_ALERT_MESSAGE}},
    }


def _scope(
    shop_pk,
    w_start,
    w_end,
    spu_ids: tuple[str, ...] | None = None,
    *,
    focused: bool = False,
) -> ProfitScope:
    try:
        return ProfitScope(
            shop_pk=shop_pk,
            start_date=w_start,
            end_date=w_end,
            # Status is unrestricted unless the caller explicitly requests
            # listed_only / delisted_only. Explicit selections keep idle rows.
            include_inactive=True,
            include_without_activity=focused or spu_ids is not None,
            spu_ids=spu_ids,
            selection=FocusedSelection() if focused else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _fx_error(request: Request) -> JSONResponse:
    return error_response(
        status=503,
        code="FX_RATE_UNAVAILABLE",
        message="汇率数据缺失，无法计算结果",
        request_id=request_id(request),
        retryable=True,
    )


roi_router = APIRouter(prefix="/v2/analytics", tags=["analytics"])


@roi_router.get("/spu-roi")
def list_spu_roi(
    request: Request,
    sess: Session = Depends(get_session),  # noqa: B008
    q: str | None = Query(default=None, max_length=200),
    spu_ids: str | None = Query(default=None, max_length=4096),
    scope: Literal["focused", "all"] | None = Query(default=None),
    sort: str = Query(default="roi_real"),
    order: str = Query(default="asc"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    listed_only: bool = Query(default=False),
    delisted_only: bool = Query(default=False),
    ad_delivery: Literal["all", "active", "inactive"] = Query(default="all"),
    shop_pk: int | None = Query(default=None, ge=1),
    w_start: date | None = Query(default=None),  # noqa: B008
    w_end: date | None = Query(default=None),  # noqa: B008
    projection_lookback_days: int = Query(default=30),
    report_version: Literal["2"] | None = None,
    focus: Literal["include", "only"] | None = None,
    response_view: Literal["overview", "table"] = Query(default="overview", alias="view"),
    profit_basis: Literal["model", "model_projection"] | None = None,
    through_yesterday: bool = False,
    stage: Literal["current", "forecast", "rows"] | None = None,
    batch: str | None = Query(None, min_length=16, max_length=64),
) -> Any:
    if focus and (not report_version or scope != "all"):
        raise HTTPException(422, "focus requires scope=all and report_version=2")
    focused = scope == "focused" or focus == "only"
    if report_version:
        for key in request.query_params:
            if len(set(request.query_params.getlist(key))) > 1:
                raise HTTPException(422, f"conflicting {key}")
        if profit_basis != "model" or response_view != "overview" or through_yesterday:
            raise HTTPException(422, "V2 requires model overview")
        if shop_pk is None and scope != "all":
            raise HTTPException(422, "V2 requires shop_pk or scope=all")
        if spu_ids is not None and (scope or q is not None):
            raise HTTPException(422, "invalid V2 spu_ids combination")
    if profit_basis is not None and response_view == "table":
        raise HTTPException(status_code=422, detail=f"profit_basis={profit_basis} requires view=overview")
    projection_only = profit_basis == "model_projection"
    if projection_only and scope != "focused":
        raise HTTPException(status_code=422, detail="profit_basis=model_projection requires scope=focused")
    if scope == "all" and shop_pk is not None:
        raise HTTPException(status_code=422, detail="scope=all and shop_pk cannot be combined")
    if listed_only and delisted_only:
        raise HTTPException(
            status_code=422, detail="listed_only and delisted_only cannot be combined"
        )
    try:
        sort_field = SortField(sort)
        if sort_field is SortField.CURRENT_NET_PROFIT and not report_version:
            raise ValueError("current_net_profit requires V2")
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"sort must be one of {tuple(field.value for field in SortField)}",
        ) from exc
    try:
        if response_view == "overview":
            ProjectionPolicy(lookback_days=projection_lookback_days)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        parsed_spu_ids = parse_spu_ids(spu_ids)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if parsed_spu_ids is not None and shop_pk is None:
        raise HTTPException(status_code=422, detail="shop_pk is required with spu_ids")
    if parsed_spu_ids is not None and q is not None and q.strip():
        raise HTTPException(status_code=422, detail="q and spu_ids cannot be combined")
    if scope == "focused" and shop_pk is None:
        raise HTTPException(status_code=422, detail="shop_pk is required with focused scope")
    if scope == "focused" and parsed_spu_ids is not None:
        raise HTTPException(
            status_code=422,
            detail="scope=focused and spu_ids cannot be combined",
        )
    profit_scope = _scope(
        shop_pk,
        w_start,
        w_end,
        parsed_spu_ids,
        focused=focused,
    )
    view = RowView(
        search=q or None,
        sort=sort_field,
        direction=SortDirection.DESC if order == "desc" else SortDirection.ASC,
        limit=limit,
        offset=offset,
    )
    if response_view == "table" and shop_pk is None and scope != "all":
        raise HTTPException(status_code=422, detail="shop_pk is required with view=table")
    try:
        if response_view == "table":
            return _listing_payload(read_listing(
                sess, scope=profit_scope, view=view,
                listed_only=listed_only, delisted_only=delisted_only,
                ad_delivery=ad_delivery, tiktok_only=scope == "all",
            ))
        if stage:
            if (not batch or profit_basis != "model" or focused
                    or (shop_pk is None and scope != "all") or q or through_yesterday):
                raise HTTPException(422, "Invalid staged SPU report")
            result, current_profit = read_report(
                sess, principal=(request.scope.get("user_id"), request.scope.get("api_key_hash")),
                batch=batch, stage=stage, scope=profit_scope, view=view,
                listed=listed_only, delisted=delisted_only, delivery=ad_delivery,
                lookback=projection_lookback_days, report_v2=bool(report_version),
            )
        else:
            result = read_overview(
                sess,
                scope=profit_scope,
                view=view,
                listed_only=listed_only,
                delisted_only=delisted_only,
                projection_lookback_days=projection_lookback_days,
                tiktok_only=scope == "all" or profit_basis is not None,
                ad_delivery=ad_delivery,
                model_profit=profit_basis == "model",
                model_projection=projection_only, report_v2=bool(report_version),
                through_yesterday=through_yesterday,
            )
    except FxRateUnavailable:
        return _fx_error(request)
    except PriceFxUnavailable:
        return error_response(
            status=503,
            code="PRICE_FX_UNAVAILABLE",
            message="价格币种无法在本次读取快照内换算为 CNY",
            request_id=request_id(request),
            retryable=True,
        )
    except (ReportingTimezoneUnavailable, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(result, EmptyFocusedOverview):
        return {
            "items": [], "total": 0, "totals": {},
            "meta": {
                "profit_basis": "model",
                "window": {"start": result.start_date, "end": result.end_date},
                "calculated_at": result.calculated_at,
                "reportScope": {
                    "version": 2, "kind": "focused", "shopPk": str(result.shop_pk) if result.shop_pk else None,
                    "baseCount": 0, "focusedCount": 0, "idleCount": 0, "emptyFocus": True,
                },
            },
        }
    payload = _overview_payload(
        result,
        profit_scope,
        sort_field.value if is_price_sort_field(sort_field.value) else None,
        projection_only=projection_only, compact=bool(stage), cross_shop_focus=focus is not None,
    )
    if stage:
        pending = result.forecast_total is None
        payload["meta"].update(batch=batch, forecast_pending=pending)
        if pending:
            payload["totals"].update(current_net_profit=_fmt(current_profit, _MONEY_Q),
                                     projected_net_profit=None, projected_net_revenue=None)
    if profit_basis is not None:
        payload["meta"]["profit_basis"] = profit_basis
        payload["meta"]["sources"] = result.sources
    if projection_only:
        note = "30/90 天样本用于预计净收入和全损等指标，不影响 V15 预计净利润。"
        payload["meta"]["projection"]["note"] = note
        forecast_hint = (
            "整店按订单创建日汇总已结算实际贡献和未结清订单的 V15 客观预测，再扣整店广告费。"
            "未结清优先使用今日盘中 V15，暂无盘中批次时使用越南昨日正式批次。两者均缺时暂用昨日最后一次盘中预测。缺失订单不计入，全部缺失时显示 —。"
            + note
        )
        presentation = payload["meta"]["presentation"]
        presentation["summary_hints"] = {**_SUMMARY_HINTS, "projected_net_profit": forecast_hint}
        presentation["pnl_hints"] = {**_PNL_HINTS, "projected_net_profit": forecast_hint}
    elif profit_basis == "model":
        payload["meta"]["projection"]["note"] = (
            "历史样本用于估计全损等风险。调整回看天数不会改变 V15 预计最终收支。"
        )
        payload["meta"]["presentation"]["pnl_hints"] = {
            **_PNL_HINTS,
            "current_net_profit": "当前净利润 = 当前净收入（含未结算估算）− 当前采购成本 − 广告消耗",
            "net_profit": "按订单创建日归集已结算实际贡献和未结清 V15 客观预测，再扣除同范围广告消耗。",
            "projected_net_profit": "预计净利润 = 预计净收入 − 预计消耗货本 − 预测口径广告消耗",
            "projected_net_revenue": "按与预计净利润相同的订单和估值汇总，未扣货本和广告消耗。",
            "projected_cogs_total": "各订单估值实际扣除的货本，已计入预计回收。",
            "forecast_ad_spend": (
                "仅扣完整关注清单内商品的广告消耗。未关联广告保留在整店。"
                if report_version and focused
                else "汇总扣除全店广告消耗，商品行仅扣除归属该商品的广告消耗。"
            ),
            "unsettled": "优先使用今日盘中 V15，暂无盘中批次时使用越南昨日正式 V15 批次。两者均缺时暂用昨日最后一次盘中预测。补估单独标明，缺失订单不计入，全部缺失时显示 —。",
        }
    return payload
