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
    EvidenceKind,
    EvidenceRequest,
    FocusedSelection,
    FxRateUnavailable,
    PriceCoverage,
    PriceFxUnavailable,
    PriceMetric,
    PriceStatsOverview,
    ProfitScope,
    ProjectionPolicy,
    ReportingTimezoneUnavailable,
    RowView,
    SortDirection,
    SortField,
    SpuEvidenceRead,
    SpuNotFound,
    SpuPriceStats,
    is_price_sort_field,
    read_evidence,
)
from tts_erp_v2.analytics.spu_profitability._compat import read_legacy_overview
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
    result, scope: ProfitScope, fee_rate: Decimal | None
) -> dict[str, Any]:
    basis = result.basis
    if scope.start_date is None and scope.end_date is None:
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
            "as_of": basis.fx.as_of.date().isoformat(),
            "as_of_at": _iso_utc(basis.fx.as_of),
            "snapshot_id": basis.fx.snapshot_id,
            "source": "fx-cache",
        },
        "cost_assumption": _COST_ASSUMPTION,
        "fee": {
            # Stable-contract compatibility: pre shop-estimate clients consume
            # ``mode`` ∈ {override, baseline}.  Keep it as a deprecated alias;
            # ``source`` carries the richer per-shop semantics.
            "mode": ("override" if basis.fee_source == "user_override" else "baseline"),
            "source": basis.fee_source,
            "rate": _fmt_rate(basis.fee_rate),
            "override": _fmt_rate(fee_rate) if fee_rate is not None else None,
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
        "projection": {
            "status": (
                basis.projection.status.value
                if basis.projection is not None
                else None
            ),
            "warnings": (
                list(basis.projection.warnings)
                if basis.projection is not None
                else []
            ),
            "as_of": (
                basis.projection.as_of.isoformat()
                if basis.projection is not None
                else None
            ),
            "lookback_days": (
                basis.projection.lookback_days
                if basis.projection is not None
                else 30
            ),
            "maturity_lag_days": (
                basis.projection.maturity_lag_days
                if basis.projection is not None
                else 7
            ),
            "sample_start": (
                basis.projection.sample_start.isoformat()
                if basis.projection is not None
                else None
            ),
            "sample_end": (
                basis.projection.sample_end.isoformat()
                if basis.projection is not None
                else None
            ),
            "basis_order_count": (
                basis.projection.basis_order_count
                if basis.projection is not None
                else 0
            ),
            "basis_full_loss_order_count": (
                basis.projection.basis_full_loss_order_count
                if basis.projection is not None
                else 0
            ),
            "completed_full_loss_rate": (
                _fmt_rate(basis.projection.completed_full_loss_rate)
                if basis.projection is not None
                and basis.projection.completed_full_loss_rate is not None
                else None
            ),
            "delivered_full_loss_rate": (
                _fmt_rate(basis.projection.delivered_full_loss_rate)
                if basis.projection is not None
                and basis.projection.delivered_full_loss_rate is not None
                else None
            ),
            "scope": (
                basis.projection.scope_description
                if basis.projection is not None
                else "shop_pk scope"
            ),
            "calculated_at": (
                _iso_utc(basis.projection.calculated_at)
                if basis.projection is not None
                else _iso_utc(basis.calculated_at)
            ),
            "note": _PROJECTION_NOTE,
            "date_attribution": "COALESCE(order_time, paid_at)",
            "refund_sample": (
                "已送达样本订单：有送达/签收证据的已付款订单，"
                "包含已结算和已送达未结算"
            ),
            "full_loss_sample": (
                "同一送达样本中的终局物流全损、商品到达海外/已送达后"
                "最终全额退款，或完结退货退款（RETURN_AND_REFUND）的订单"
            ),
            "refund_amount_rate_source": (
                "兼容诊断字段：旧物流终态金额率，不参与当前预测"
            ),
            "completed_full_loss_rate_source": (
                "兼容字段：旧已完结口径全损订单数 ÷ 已完结订单数，"
                "不参与当前预测"
            ),
            "full_loss_rate_source": (
                "全损订单数（已送达全损+退货退款） ÷ 已送达样本订单数"
            ),
            "target": "店铺及已应用 SPU 范围内，截至本地 as-of 尚未送达的未结算风险订单，已确认结果只扣一次",
            "refund_target": "待完结风险订单费后收入 × 已送达订单全损率",
            "full_loss_target": (
                "尚未送达的未结算订单；订单状态 DELIVERED/COMPLETED，或物流状态、"
                "delivered_at、50101 事件任一确认已送达时排除；80101 退回卖家证据视为终局全损"
            ),
            "status_labels": {
                "available": "可预测",
                "no_unsettled_orders": "无未结算订单",
                "insufficient_sample": "样本不足",
            },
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


def _overview_payload(
    result, scope: ProfitScope, fee_rate: Decimal | None, price_sort: str | None = None
) -> dict:
    price_stats: PriceStatsOverview | None = result.price_stats
    items: list[dict[str, Any]] = []
    for row in result.items:
        payload = _row_payload(row)
        if price_stats is not None:
            stats = price_stats.by_spu.get(row.spu_pk)
            if stats is not None:
                payload["priceStats"] = _price_stats_payload(stats)
                payload["priceCoverage"] = _price_coverage_payload(stats.coverage)
        items.append(payload)
    totals = _totals_payload(result.totals)
    meta = _meta_payload(result, scope, fee_rate)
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


def _parse_fee_rate(raw: str | None) -> Decimal | None:
    if raw is None or not raw.strip():
        return None
    try:
        value = Decimal(raw.strip())
    except Exception as exc:
        raise HTTPException(
            status_code=422, detail="fee_rate must be a decimal"
        ) from exc
    if not value.is_finite():
        raise HTTPException(status_code=422, detail="fee_rate must be a finite decimal")
    if value.copy_abs() > Decimal("1e6"):
        raise HTTPException(
            status_code=422,
            detail="fee_rate out of reasonable range (|fee_rate| <= 1e6)",
        )
    if value < 0:
        raise HTTPException(status_code=422, detail="fee_rate must be >= 0")
    return value


def _scope(
    shop_pk,
    include_all,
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
            # ``include_all`` only adds the catalog rows without activity; the
            # catalog stays ACTIVATE-only, the same SPU set the cockpit reads.
            include_inactive=False,
            include_without_activity=include_all,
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
    scope: Literal["focused"] | None = Query(default=None),
    sort: str = Query(default="roi_real"),
    order: str = Query(default="asc"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    include_all: bool = Query(default=False),
    listed_only: bool = Query(default=False),
    delisted_only: bool = Query(default=False),
    shop_pk: int | None = Query(default=None, ge=1),
    fee_rate: str | None = Query(default=None, max_length=20),
    w_start: date | None = Query(default=None),  # noqa: B008
    w_end: date | None = Query(default=None),  # noqa: B008
    projection_lookback_days: int = Query(default=30),
) -> Any:
    if listed_only and delisted_only:
        raise HTTPException(
            status_code=422, detail="listed_only and delisted_only cannot be combined"
        )
    try:
        sort_field = SortField(sort)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"sort must be one of {tuple(field.value for field in SortField)}",
        ) from exc
    try:
        ProjectionPolicy(lookback_days=projection_lookback_days)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    fee_value = _parse_fee_rate(fee_rate)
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
        include_all,
        w_start,
        w_end,
        parsed_spu_ids,
        focused=scope == "focused",
    )
    view = RowView(
        search=q or None,
        sort=sort_field,
        direction=SortDirection.DESC if order == "desc" else SortDirection.ASC,
        limit=limit,
        offset=offset,
    )
    try:
        result = read_legacy_overview(
            sess,
            scope=profit_scope,
            view=view,
            fee_rate=fee_value,
            listed_only=listed_only,
            delisted_only=delisted_only,
            projection_lookback_days=projection_lookback_days,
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
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _overview_payload(
        result,
        profit_scope,
        fee_value,
        sort_field.value if is_price_sort_field(sort_field.value) else None,
    )


drilldown_router = APIRouter(prefix="/v2/analytics/spu-roi", tags=["analytics"])


def _evidence_payload(
    result: SpuEvidenceRead, kind: EvidenceKind, scope: ProfitScope
) -> dict:
    rows = result.evidence.rows.get(kind, ())
    payload = {
        "spu_pk": result.spu_pk,
        kind.value: [_wire_value(kind.value, dict(row)) for row in rows],
        "meta": {
            "rubric_version": result.rubric_version,
            "computed_at": result.calculated_at.isoformat(),
            "currency": {
                "display": result.display_currency,
                "native": {"ad": "USD", "sales_refund": "VND", "cost": "CNY"},
            },
        },
    }
    if kind is EvidenceKind.ORDERS:
        payload.update(
            {
                "spu_id": result.spu_id,
                "window": {
                    "w_start": scope.start_date.isoformat()
                    if scope.start_date
                    else None,
                    "w_end": scope.end_date.isoformat() if scope.end_date else None,
                },
            }
        )
        payload["meta"]["orders_truncated"] = len(rows) >= 500
    if kind is EvidenceKind.ADS:
        payload["meta"]["note"] = "广告域与日期窗口同语义裁剪"
    return payload


def _read_evidence(
    request: Request,
    sess: Session,
    spu_pk: int,
    kind: EvidenceKind,
    w_start: date | None,
    w_end: date | None,
) -> dict | JSONResponse:
    scope = _scope(None, True, w_start, w_end)
    try:
        result = read_evidence(
            sess,
            spu_pk=spu_pk,
            evidence=EvidenceRequest(frozenset({kind})),
            start_date=scope.start_date,
            end_date=scope.end_date,
        )
    except FxRateUnavailable:
        return _fx_error(request)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SpuNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _evidence_payload(result, kind, scope)


@drilldown_router.get("/{spu_pk:int}/orders")
def list_orders(
    request: Request,
    spu_pk: int,
    sess: Session = Depends(get_session),  # noqa: B008
    w_start: date | None = Query(default=None),  # noqa: B008
    w_end: date | None = Query(default=None),  # noqa: B008
) -> Any:
    return _read_evidence(request, sess, spu_pk, EvidenceKind.ORDERS, w_start, w_end)


@drilldown_router.get("/{spu_pk:int}/settlements")
def list_settlements(
    request: Request,
    spu_pk: int,
    sess: Session = Depends(get_session),  # noqa: B008
    w_start: date | None = Query(default=None),  # noqa: B008
    w_end: date | None = Query(default=None),  # noqa: B008
) -> Any:
    return _read_evidence(
        request, sess, spu_pk, EvidenceKind.SETTLEMENTS, w_start, w_end
    )


@drilldown_router.get("/{spu_pk:int}/cases")
def list_cases(
    request: Request,
    spu_pk: int,
    sess: Session = Depends(get_session),  # noqa: B008
    w_start: date | None = Query(default=None),  # noqa: B008
    w_end: date | None = Query(default=None),  # noqa: B008
) -> Any:
    return _read_evidence(request, sess, spu_pk, EvidenceKind.CASES, w_start, w_end)


@drilldown_router.get("/{spu_pk:int}/ads")
def list_ads(
    request: Request,
    spu_pk: int,
    sess: Session = Depends(get_session),  # noqa: B008
    w_start: date | None = Query(default=None),  # noqa: B008
    w_end: date | None = Query(default=None),  # noqa: B008
) -> Any:
    return _read_evidence(request, sess, spu_pk, EvidenceKind.ADS, w_start, w_end)
