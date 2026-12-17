"""SPU ROI 的 HTTP 路由、请求参数解析与错误响应。"""


from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import (
    FocusedSelection,
    FxRateUnavailable,
    PriceFxUnavailable,
    ProfitScope,
    ProjectionPolicy,
    ReportingTimezoneUnavailable,
    RowView,
    SortDirection,
    SortField,
    is_price_sort_field,
    read_listing,
    read_overview,
    read_report,
)
from tts_erp_v2.analytics.spu_profitability._types import EmptyFocusedOverview
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.query_params import parse_spu_ids
from tts_erp_v2.api.v2._common import error_response, request_id

from ._payloads import (
    _MONEY_Q,
    _PNL_HINTS,
    _SUMMARY_HINTS,
    _fmt,
    _listing_payload,
    _overview_payload,
)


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
