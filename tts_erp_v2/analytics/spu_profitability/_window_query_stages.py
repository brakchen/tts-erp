"""Preflight, parameter and fact-query stages extracted verbatim from _window_query._query_spu_roi.

Each function owns one contiguous block of the original body. The block is
moved unchanged; values the block read from the enclosing scope are passed as
parameters and values it produced are returned, so the order of database
reads, exceptions, logging and callbacks is identical to the original
_query_spu_roi body.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import (
    _context,
    _query_reader,
    _sql,
)
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.analytics.spu_profitability._context import (
    _CASE_COMPLETED_STATUSES,
    _DELIVERY_TERMINAL_ORDER_STATUSES,
    _DELIVERY_TERMINAL_SHIPMENT_STATUSES,
    _TRACK_ACTION_CODE_DELIVERED,
    _TRACK_ACTION_CODE_OVERSEAS,
    _TRACK_ACTION_CODE_RETURNED_TO_SELLER,
    FEE_RATE_BASELINE,
    K1_DEFAULT_CNY,
    MAX_ESTIMATE_AGE_DAYS,
    _ad_window_dates,
    _costs_from_prices,
    _fee_estimates_from_rows,
    _window_dates,
)
from tts_erp_v2.analytics.spu_profitability._price_stats import (
    PriceStatsBasis,
    PriceStatsOverview,
    PriceStatsRequest,
    build_price_stats,
    price_stats_capability_query,
    price_stats_query,
    split_price_rows,
)
from tts_erp_v2.analytics.spu_profitability._projection import ProjectionPolicy
from tts_erp_v2.analytics.spu_profitability._projection_scope import (
    _projection_scope_counts,
)
from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery
from tts_erp_v2.analytics.spu_profitability._selection import (
    selected_spu_query,
    wide_spu_query,
)
from tts_erp_v2.analytics.spu_profitability._sql import (
    _RESOLVED_SHOP_FACTS,
    _SQL_ROI_AD,
    _SQL_ROI_AD_STATUS,
    _SQL_ROI_PROJECTION,
    _SQL_ROI_REFUNDS,
    _SQL_ROI_ROW_STATUS,
    _SQL_SHOP_FEE_RATES,
    _SQL_SHOP_FEE_TABLE_EXISTS,
)
from tts_erp_v2.analytics.spu_profitability._types import (
    FocusedSelection,
    ShopFeeRateEntry,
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
from tts_erp_v2.plugin.ads.campaign_status import spu_ad_delivery_view
from tts_erp_v2.reporting.purchase_cost import (
    cny_positive_prices_query,
    open_row_prices_query,
    purchase_prices_from_rows,
)


def _resolve_window_preflight(
    sess: Session,
    *,
    q: str | None,
    shop_pk: int | None,
    selection: SpuSelection,
    active_only: bool,
    delisted_only: bool,
    tiktok_only: bool,
    wide_totals: bool,
    only_spu_pk: int | None,
    model_projection: bool,
    calculated_at: datetime,
) -> tuple:
    # 逐店使用未过期实测费率，无可用快照时回退全局基线。
    fee_fresh_before = (
        calculated_at.astimezone(REPORTING_TIMEZONE).date()
        - timedelta(days=MAX_ESTIMATE_AGE_DAYS)
    )
    # 2026-12-18 固定 V2 契约（#14）：报告查询一律走 V2 语义，不再有 report_v2 开关。
    # model_projection 保留旧关注页的整店预测语义（仅替换预计净利润），
    # 因此不进入关注大盘（focus_mode）分支。
    focus_mode = isinstance(selection, FocusedSelection) and not model_projection
    preflight_queries = {
        "fee_table": ReadQuery(_SQL_SHOP_FEE_TABLE_EXISTS, {}),
        "catalog": selected_spu_query(
            selection=selection,
            shop_pk=shop_pk,
            catalog_search=None,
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
    # An unfiltered focused detail query already reads the complete membership.
    reuse_focus = focus_mode and not active_only and not delisted_only
    if not reuse_focus:
        preflight_queries["focus_catalog"] = selected_spu_query(
            selection=FocusedSelection(), shop_pk=shop_pk, catalog_search=None,
            active_only=False, delisted_only=False, platform="tiktok",
        )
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
    focus_catalog = preflight["catalog"] if reuse_focus else preflight.get("focus_catalog", [])
    focused_pks = frozenset(int(row["spu_pk"]) for row in focus_catalog)
    return fee_fresh_before, focus_mode, preflight, focus_catalog, focused_pks


def _resolve_window_bounds(
    sess: Session,
    *,
    preflight: dict,
    shop_pk: int | None,
    w_start: date | None,
    w_end: date | None,
    projection_lookback_days: int,
    calculated_at: datetime,
    log: logging.Logger,
) -> tuple:
    fx_basis = _context._resolve_fx_basis(sess)
    fx_usd_cny = fx_basis.usd_cny
    fx_usd_vnd = fx_basis.usd_vnd
    vnd_per_cny = fx_usd_vnd / fx_usd_cny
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
    return (
        fx_basis, fx_usd_cny, fx_usd_vnd, vnd_per_cny, reporting_timezone,
        fee_table_available, price_table_available, ws_dt, we_dt,
        projection_sample_start, projection_sample_end, projection_as_of_end,
        ad_start, ad_end, paid_statuses, st0, st1,
    )


def _select_window_catalogs(
    *,
    preflight: dict,
    only_spu_pk: int | None,
    wide_totals: bool,
    focus_catalog: list,
    focus_mode: bool,
    focused_pks: frozenset[int],
) -> tuple:
    cats = preflight["catalog"]
    if only_spu_pk is not None:
        cats = [cat for cat in cats if int(cat["spu_pk"]) == only_spu_pk]
    # The complete catalog remains available for order-level model evidence.
    model_catalog = preflight["wide_catalog"] if wide_totals else cats
    wide_cats = focus_catalog if focus_mode else model_catalog
    if focus_mode:
        cats = [row for row in cats if int(row["spu_pk"]) in focused_pks]
    active_pks: set[int] = set()
    return cats, model_catalog, wide_cats, active_pks


def _build_fact_params(
    *,
    cats: list,
    wide_cats: list,
    ws_dt: datetime,
    we_dt: datetime,
    paid_statuses: list,
    st0: str,
    st1: str,
    projection_sample_start: datetime,
    projection_sample_end: datetime,
    projection_as_of_end: datetime,
) -> tuple:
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
    return (
        detail_pks, selected_pks, common_fact_params,
        paid_fact_params, projection_params,
    )


def _build_fact_queries_and_read(
    sess: Session,
    *,
    selected_pks: list,
    ad_start: datetime,
    ad_end: datetime,
    common_fact_params: dict,
    paid_fact_params: dict,
    projection_params: dict,
    resolve_shop_lines: bool,
    shop_pk: int | None,
    fee_table_available: bool,
    manual_costs_only: bool,
    ws_dt: datetime,
    we_dt: datetime,
    price_table_available: bool,
) -> tuple:
    # Selection and date/FX validation are complete. These facts are independent;
    # send them together on the same read-only snapshot before doing any math.
    fact_queries = (
        {
            "ads": ReadQuery(
                _SQL_ROI_AD,
                {**common_fact_params, "ad_start": ad_start, "ad_end": ad_end},
            ),
            "ad_status": ReadQuery(_SQL_ROI_AD_STATUS, common_fact_params),
            "sales": ReadQuery(_sql._SQL_ROI_SALES, paid_fact_params),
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
            *(
                cny_positive_prices_query(selected_pks)
                if manual_costs_only
                else open_row_prices_query(selected_pks)
            )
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
    return facts, price_request


def _map_window_fact_rows(
    *,
    facts: dict,
    cats: list,
    wide_cats: list,
    selected_pks: list,
    fee_fresh_before: date,
    calculated_at: datetime,
    fx_basis,
    price_request,
    price_table_available: bool,
) -> tuple:
    shop_fee_estimates = _fee_estimates_from_rows(facts.get("fees", []))
    # 店铺费率解析（覆写 > 实测快照 > 基线）按 shop_pk 一次性算好，行级与
    # meta 共用同一份结果，避免两处各自推导出不一致口径。
    shop_fee: dict[int, ShopFeeRateEntry] = {}
    for cat in [*cats, *wide_cats]:
        spk = cat["shop_pk"]
        if spk in shop_fee:
            continue
        shop_fee[spk] = _context._resolve_shop_fee(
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
                "source_kind": r.get("source_kind"),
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
    return (
        shop_fee, ad_map, ad_delivery_map, sales_map, rs_map, refund_map,
        projection_map, projection_scope_counts_row, cost_map, price_stats,
    )
