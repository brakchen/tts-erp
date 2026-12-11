"""Daily fact readers and aggregates for SPU profitability.

日维度事实读取（cockpit 日预聚合表的取数侧）：公式引擎仍是唯一所有者，
这里输出可加总的原生事实，并在读取侧对同一 SPU 的日事实求和后调用
``calculate()``。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import _daily, _query_reader
from tts_erp_v2.analytics.spu_profitability._assembly import (
    row_int as _row_int,
)
from tts_erp_v2.analytics.spu_profitability._assembly import (
    spu_window_facts_from_rows,
)
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.analytics.spu_profitability._context import (
    _TRACK_ACTION_CODE_OVERSEAS,
    K1_DEFAULT_CNY,
    MAX_ESTIMATE_AGE_DAYS,
    _load_shop_fee_estimates,
    _resolve_costs_batch,
    _resolve_fx_basis,
    _resolve_shop_fee,
)
from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
    calculate,
    daily_roi_ratios,
)
from tts_erp_v2.analytics.spu_profitability._query_reader import ReadQuery
from tts_erp_v2.analytics.spu_profitability._selection import wide_spu_query
from tts_erp_v2.analytics.spu_profitability._sql import (
    _SQL_ROI_AD_DAILY,
    _SQL_ROI_ORDER_SCOPE_DAILY,
    _SQL_ROI_PROJECTION_DAILY,
    _SQL_ROI_PROJECTION_SCOPE_COUNTS_DAILY,
    _SQL_ROI_REFUND_SCOPE_DAILY,
    _SQL_ROI_REFUNDS_DAILY,
    _SQL_ROI_ROW_STATUS_DAILY,
    _SQL_ROI_SALES_DAILY,
)
from tts_erp_v2.analytics.spu_profitability._types import (
    DailyNetProfit,
    DailyProfitAndRoi,
    DailyRoi,
    DailyRoiComponents,
    FormulaConstants,
    ProfitScope,
    ShopDailyScopeCounts,
    ShopFeeRateEntry,
    SpuDailyFacts,
    SpuFormulaConstants,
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

    return tuple(_daily.daily_scope_catalog(sess, scope))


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
    counting_pks = _daily.counting_scope_pks(sess, scope)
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
            _daily.wide_scope_catalog(sess, scope)
            if wide
            else _daily.daily_scope_catalog(sess, scope)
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
