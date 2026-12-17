"""SPU/scope 日级预聚合表（analytics.bi_spu_daily / bi_scope_daily）的目录就绪、窗口、事实与 top-SPU 汇总读取。"""


from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics import bi_preagg
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    SpuDailySums,
    calculate,
    calculate_order_metrics,
    formula_input_from_sums,
    read_daily_scope_catalog_in_snapshot,
    read_formula_constants_in_snapshot,
    read_wide_catalog_in_snapshot,
    scope_overall_ratios,
)
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES

from ._metrics import _as_decimal, _money
from ._shop_preagg import (
    _PREAGG_FRESHNESS,
    _PREAGG_SCHEMA_CACHE_TTL_SECONDS,
    _preagg_read_enabled,
    _recent_report_start,
)

_TOP_SPU_LIMIT = 10


# ── SPU 日级预聚合读路径（analytics.bi_spu_daily / analytics.bi_scope_daily） ──
#
# 写入方同样是 tts_erp_v2.analytics.bi_preagg。totals 与 top_spus 在预聚合可用
# 时读这两张表，不再跑利润引擎的窗口现算；覆盖 / 版本 / 新鲜度 / 开关任一不满足
# 就整窗回退引擎，不做「部分预聚合 + 部分现算」的混合。
#
# 集合语义（与窗口路径逐字对齐）：
# * totals 按**宽集合（大盘）**求和——同店铺、同授权范围、不带任何目录过滤，
#   与窗口 totals 的集合完全一致；宽集合里没有任何事实的 SPU 贡献 0，但要计入
#   row_count。
# * top_spus 只来自**明细集合（在售）**，与 overview.items 同口径；排序键与
#   窗口路径一致（净利降序 → 广告消耗降序 → spu_pk 升序）。
#
# 公式与常量都走引擎自己的实现：成本 / 费率 / 汇率由
# read_formula_constants_in_snapshot 解析，比率由 scope_overall_ratios 计算，
# 每 SPU 的值由 calculate 计算——读侧不另写一份口径。
_SPU_PREAGG_SCHEMA_SQL = """
SELECT to_regclass('analytics.bi_spu_daily') IS NOT NULL AS spu_table,
       to_regclass('analytics.bi_scope_daily') IS NOT NULL AS scope_table
"""


_SPU_PREAGG_FRESHNESS_SQL = """
SELECT count(*) AS shop_count, min(latest) AS oldest_latest
FROM (
    SELECT shop_pk, max(calculated_at) AS latest
    FROM analytics.bi_scope_daily
    WHERE shop_pk = ANY(CAST(:shop_pks AS bigint[]))
      AND report_day >= CAST(:recent_start AS date)
    GROUP BY shop_pk
) recent
"""


_SPU_PREAGG_ACTIVE_BOUNDS_SQL = """
SELECT min(report_day) AS first_active, max(report_day) AS last_active
FROM analytics.bi_scope_daily
WHERE shop_pk = ANY(CAST(:shop_pks AS bigint[]))
  AND has_activity
  {window_filter}
"""


_SCOPE_PREAGG_ROWS_SQL = """
SELECT shop_pk,
       report_day,
       order_count,
       cancelled_order_count,
       domestic_cancelled_order_count,
       overseas_cancelled_order_count,
       refund_order_count,
       current_strict_full_loss_order_count,
       gmv_vnd,
       has_activity,
       calculation_version,
       calculated_at
FROM analytics.bi_scope_daily
WHERE shop_pk = ANY(CAST(:shop_pks AS bigint[]))
  AND report_day >= CAST(:start AS date)
  AND report_day <= CAST(:end AS date)
ORDER BY report_day, shop_pk
"""


# 无界请求的守卫：授权店铺里有没有「已付款但 order_time 与 paid_at 双空」的订单。
# 这种订单没有归属日，装不进按天分桶的预聚合表；引擎在起始日无界时的日期谓词
# 短路（CAST(:ws AS timestamptz) IS NULL OR ...），却会把它们算进 totals，于是
# 全店全历史视图会静默少算。判据与引擎一致：status 在 PAID_SALES_ORDER_
# STATUSES 内（引擎的「已付款」口径），且两个时间戳都为空。
_SPU_PREAGG_UNDATED_ORDERS_SQL = """
SELECT EXISTS (
    SELECT 1
    FROM commerce.sales_orders so
    WHERE so.shop_pk = ANY(CAST(:shop_pks AS bigint[]))
      AND so.status = ANY(CAST(:paid_statuses AS text[]))
      AND so.order_time IS NULL
      AND so.paid_at IS NULL
) AS has_undated_paid_orders
"""


# SPU 日级事实的可加列（与 bi_spu_daily 的列名一一对应）。读侧在数据库里
# GROUP BY spu_pk 聚合，不把日级事实行拉回 Python。
_SPU_PREAGG_SUM_COLUMNS = (
    "spend_usd",
    "ad_gmv_usd",
    "ad_orders",
    "order_count",
    "settled_order_count",
    "cancelled_orders",
    "domestic_cancelled_orders",
    "overseas_cancelled_orders",
    "units_sold",
    "strict_full_loss_cancelled_qty",
    "strict_full_loss_qty",
    "strict_full_loss_order_count",
    "refund_order_count",
    "refund_only_qty",
    "refund_return_qty",
    "refund_cancelled_qty",
    "refund_cancelled_missing_lines",
    "sales_vnd",
    "settled_net_vnd",
    "settled_sales_vnd",
    "unsettled_sales_vnd",
    "confirmed_unsettled_refund_vnd",
    "refund_only_vnd",
    "refund_return_vnd",
    "refund_cancelled_vnd",
    "cancelled_sales_vnd",
)


# 四个事实来源的存在标记：窗口路径按「有没有事实」决定行归属，读侧用同一组
# 标记还原这个判断（bool_or 聚合后等价于窗口内任一天有该来源的事实）。
_SPU_PREAGG_FLAG_COLUMNS = (
    "has_ad_facts",
    "has_sales_facts",
    "has_row_status_facts",
    "has_refund_facts",
)


_SPU_PREAGG_SUMS_SQL = (
    "SELECT spu_pk,\n"
    + ",\n".join(f"       sum({column}) AS {column}" for column in _SPU_PREAGG_SUM_COLUMNS)
    + ",\n"
    + ",\n".join(f"       bool_or({column}) AS {column}" for column in _SPU_PREAGG_FLAG_COLUMNS)
    # 版本判定必须覆盖该 SPU 窗口内的每一行：max() 在混版本时可能仍等于当前
    # 版本而漏判，bool_and 不会漏。
    + ",\n       bool_and(calculation_version = CAST(:expected_version AS text)) AS version_ok\n"
    "FROM analytics.bi_spu_daily\n"
    "WHERE shop_pk = ANY(CAST(:shop_pks AS bigint[]))\n"
    "  AND report_day >= CAST(:start AS date)\n"
    "  AND report_day <= CAST(:end AS date)\n"
    "GROUP BY spu_pk"
)


# 两张新表的目录就绪状态缓存（与店铺日级表同一套 TTL 规则）。
_spu_preagg_schema_cache: tuple[float, bool] | None = None


def _spu_preagg_table_ready(session: Session) -> bool:
    """Both new tables must exist before the reader may use them."""
    global _spu_preagg_schema_cache
    if not _preagg_read_enabled():
        return False
    cached = _spu_preagg_schema_cache
    now = time.monotonic()
    if cached is not None and now - cached[0] < _PREAGG_SCHEMA_CACHE_TTL_SECONDS:
        return cached[1]
    row = session.execute(text(_SPU_PREAGG_SCHEMA_SQL), {}).mappings().one()
    ready = bool(row["spu_table"]) and bool(row["scope_table"])
    if ready:
        _spu_preagg_schema_cache = (now, True)
    else:
        _spu_preagg_schema_cache = None
    return ready


def _spu_preagg_fresh(
    session: Session, *, shop_pks: list[int], now: datetime
) -> bool:
    """Every authorized shop must have a recent successful job run."""
    row = (
        session.execute(
            text(_SPU_PREAGG_FRESHNESS_SQL),
            {
                "shop_pks": shop_pks,
                "recent_start": _recent_report_start(now),
            },
        )
        .mappings()
        .one()
    )
    if int(row["shop_count"]) != len(shop_pks):
        return False
    oldest = row["oldest_latest"]
    return oldest is not None and oldest >= now - _PREAGG_FRESHNESS


def _spu_preagg_has_undated_paid_orders(
    session: Session, *, shop_pks: list[int]
) -> bool:
    """Whether an authorized shop holds a paid order with no attributable day.

    The engine drops an order whose order_time and paid_at are both null as
    soon as the window has a start, and keeps it when the start is unbounded.
    The daily pre-aggregation table has no bucket for such an order, so an
    unbounded request would silently under-count.  One EXISTS query answers
    it; the read side then falls back to the engine instead of mixing the two.
    """
    row = session.execute(
        text(_SPU_PREAGG_UNDATED_ORDERS_SQL),
        {
            "shop_pks": shop_pks,
            "paid_statuses": list(PAID_SALES_ORDER_STATUSES),
        },
    ).mappings().one()
    return bool(row["has_undated_paid_orders"])


def _spu_preagg_window(
    session: Session,
    *,
    shop_pks: list[int],
    start_date: date | None,
    end_date: date | None,
) -> tuple[date, date] | None:
    """Bounded requests keep their window; open ends follow the active days."""
    if start_date is not None and end_date is not None:
        return start_date, end_date
    conditions: list[str] = []
    params: dict[str, Any] = {"shop_pks": shop_pks}
    if start_date is not None:
        conditions.append("AND report_day >= CAST(:start AS date)")
        params["start"] = start_date
    if end_date is not None:
        conditions.append("AND report_day <= CAST(:end AS date)")
        params["end"] = end_date
    row = (
        session.execute(
            text(
                _SPU_PREAGG_ACTIVE_BOUNDS_SQL.format(
                    window_filter="\n  ".join(conditions)
                )
            ),
            params,
        )
        .mappings()
        .one()
    )
    first_active = row["first_active"]
    last_active = row["last_active"]
    if first_active is None or last_active is None:
        return None
    return start_date or first_active, end_date or last_active


def _scope_preagg_covers(
    rows: list[dict[str, Any]], *, shop_pks: list[int], start: date, end: date
) -> bool:
    """Every shop x day of ``[start, end]`` is present and on this version."""
    days = (end - start).days + 1
    if len(rows) != len(shop_pks) * days:
        return False
    return not any(
        row["calculation_version"] != bi_preagg.SPU_CALCULATION_VERSION
        for row in rows
    )


@dataclass(frozen=True, slots=True)
class _SpuPreaggOverview:
    """The pre-aggregated replacement for the engine's totals and top SPUs."""

    start: date
    end: date
    totals: dict[str, Any]
    top_spus: list[dict[str, Any]]
    display_currency: str
    fx_as_of: datetime
    calculated_at: datetime


@dataclass(frozen=True, slots=True)
class _SpuRow:
    """One SPU rebuilt from its summed daily facts."""

    spu_pk: int
    catalog: Mapping[str, Any]
    spend: Decimal
    sales: Decimal
    effective_sales: Decimal
    refund_net: Decimal
    strict_full_loss_cost: Decimal
    net_revenue: Decimal
    net_profit: Decimal
    cogs_total: Decimal
    cogs_kept: Decimal
    gmv_ad: Decimal
    gmv_sales: Decimal
    roi_real: Decimal | None
    refund_rate: Decimal | None
    order_count: int
    has_activity: bool


def _spu_preagg_sums(
    session: Session, *, shop_pks: list[int], start: date, end: date
) -> list[dict[str, Any]]:
    """The window-level sums of every SPU, aggregated by the database."""
    return [
        dict(row)
        for row in session.execute(
            text(_SPU_PREAGG_SUMS_SQL),
            {
                "shop_pks": shop_pks,
                "start": start,
                "end": end,
                "expected_version": bi_preagg.SPU_CALCULATION_VERSION,
            },
        ).mappings()
    ]


def _spu_preagg_rows(
    session: Session, *, shop_pks: list[int], start: date, end: date
) -> list[dict[str, Any]]:
    """The scope-level count rows of one window (one row per shop x day)."""
    return [
        dict(row)
        for row in session.execute(
            text(_SCOPE_PREAGG_ROWS_SQL),
            {"shop_pks": shop_pks, "start": start, "end": end},
        ).mappings()
    ]


def _spu_row_has_activity(row: Mapping[str, Any]) -> bool:
    """Whether one SPU keeps a row in the window path's detail set.

    Same predicate as the window path: an ad / sales / row-status / refund
    fact, or a strict full-loss order.  The four flags are bool_or over the
    window, so they answer "did any day of the window have this source".
    """
    if any(bool(row[column]) for column in _SPU_PREAGG_FLAG_COLUMNS):
        return True
    return int(row["strict_full_loss_order_count"] or 0) > 0


def _spu_preagg_overview(
    session: Session,
    *,
    shop_pks: list[int],
    start_date: date | None,
    end_date: date | None,
    now: datetime,
    scope: ProfitScope,
    calculated_at: datetime,
    shop_pk_by_external: dict[str, int],
    window: tuple[date, date] | None = None,
) -> _SpuPreaggOverview | None:
    """Read one window's totals and top SPUs from the daily pre-aggregation.

    ``None`` means fall back to the engine: the caller must not mix the two
    sources inside one window.
    """
    if not _spu_preagg_fresh(session, shop_pks=shop_pks, now=now):
        return None
    if start_date is None and _spu_preagg_has_undated_paid_orders(
        session, shop_pks=shop_pks
    ):
        # 起始日无界：引擎会把「已付款但两个时间戳都为空」的订单算进 totals，
        # 预聚合表按天分桶装不下它们。整窗回退引擎，不做混合。
        return None
    if window is None:
        window = _spu_preagg_window(
            session, shop_pks=shop_pks, start_date=start_date, end_date=end_date
        )
    if window is None:
        return None
    start, end = window

    scope_rows = _spu_preagg_rows(
        session, shop_pks=shop_pks, start=start, end=end
    )
    if not _scope_preagg_covers(scope_rows, shop_pks=shop_pks, start=start, end=end):
        return None

    # 宽集合目录既是 row_count 的来源，也供常量解析复用（省掉一次目录查询）。
    wide_catalog = read_wide_catalog_in_snapshot(session, shop_pk=scope.shop_pk)
    detail_catalog = read_daily_scope_catalog_in_snapshot(session, scope=scope)
    constants = read_formula_constants_in_snapshot(
        session,
        scope=scope,
        calculated_at=calculated_at,
        wide=True,
        catalog=wide_catalog,
    )
    sums_rows = _spu_preagg_sums(
        session, shop_pks=shop_pks, start=start, end=end
    )
    # 混版本（同一 SPU 的窗口里既有当前版本又有旧版本）必须整窗回退；
    # version_ok 是 bool_and 聚合，逐行判定，不会漏。
    if any(not row["version_ok"] for row in sums_rows):
        return None

    catalog_by_spu = {int(cat["spu_pk"]): cat for cat in wide_catalog}
    detail_pks = {int(cat["spu_pk"]) for cat in detail_catalog}
    rows: list[_SpuRow] = []
    for row in sums_rows:
        spu_pk = int(row["spu_pk"])
        catalog = catalog_by_spu.get(spu_pk)
        if catalog is None:
            # 已从目录里消失的 SPU：窗口路径也不会把它算进 totals。
            continue
        entry = constants.for_spu(spu_pk)
        if entry is None:
            continue
        sums = SpuDailySums(
        spend_usd=_as_decimal(row["spend_usd"]),
        ad_gmv_usd=_as_decimal(row["ad_gmv_usd"]),
        ad_orders=int(row["ad_orders"] or 0),
        order_count=int(row["order_count"] or 0),
        settled_order_count=int(row["settled_order_count"] or 0),
        cancelled_orders=int(row["cancelled_orders"] or 0),
        domestic_cancelled_orders=int(row["domestic_cancelled_orders"] or 0),
        overseas_cancelled_orders=int(row["overseas_cancelled_orders"] or 0),
        units_sold=int(row["units_sold"] or 0),
        strict_full_loss_cancelled_qty=int(
            row["strict_full_loss_cancelled_qty"] or 0
        ),
        strict_full_loss_qty=int(row["strict_full_loss_qty"] or 0),
        strict_full_loss_order_count=int(
            row["strict_full_loss_order_count"] or 0
        ),
        refund_order_count=int(row["refund_order_count"] or 0),
        refund_only_qty=int(row["refund_only_qty"] or 0),
        refund_return_qty=int(row["refund_return_qty"] or 0),
        refund_cancelled_qty=int(row["refund_cancelled_qty"] or 0),
        refund_cancelled_missing_lines=int(
            row["refund_cancelled_missing_lines"] or 0
        ),
        sales_vnd=_as_decimal(row["sales_vnd"]),
        settled_net_vnd=_as_decimal(row["settled_net_vnd"]),
        settled_sales_vnd=_as_decimal(row["settled_sales_vnd"]),
        unsettled_sales_vnd=_as_decimal(row["unsettled_sales_vnd"]),
        confirmed_unsettled_refund_vnd=_as_decimal(
            row["confirmed_unsettled_refund_vnd"]
        ),
        refund_only_vnd=_as_decimal(row["refund_only_vnd"]),
        refund_return_vnd=_as_decimal(row["refund_return_vnd"]),
        refund_cancelled_vnd=_as_decimal(row["refund_cancelled_vnd"]),
        cancelled_sales_vnd=_as_decimal(row["cancelled_sales_vnd"]),
    )
        output = calculate(
            formula_input_from_sums(sums, constants=entry, fx=constants.fx)
        )
        rows.append(
            _SpuRow(
                spu_pk=spu_pk,
                catalog=catalog,
                spend=output.spend_cny,
                sales=output.sales_cny,
                effective_sales=output.effective_sales_cny,
                refund_net=output.refund_net_cny,
                strict_full_loss_cost=output.strict_full_loss_cost_cny,
                net_revenue=output.net_revenue_cny,
                net_profit=output.net_profit_cny,
                cogs_total=output.cogs_all_cny,
                cogs_kept=output.cogs_kept_cny,
                gmv_ad=output.ad_gmv_cny,
                gmv_sales=output.gmv_sales_cny,
                roi_real=output.roi_real,
                refund_rate=output.refund_rate,
                order_count=sums.order_count,
                has_activity=_spu_row_has_activity(row),
            )
        )

    money_total = {
        "spend": sum((item.spend for item in rows), Decimal(0)),
        "sales": sum((item.sales for item in rows), Decimal(0)),
        "effective_sales": sum((item.effective_sales for item in rows), Decimal(0)),
        "refund_net_amount": sum((item.refund_net for item in rows), Decimal(0)),
        "strict_full_loss_cost": sum(
            (item.strict_full_loss_cost for item in rows), Decimal(0)
        ),
        "net_profit": sum((item.net_profit for item in rows), Decimal(0)),
        "gmv_ad": sum((item.gmv_ad for item in rows), Decimal(0)),
        "net_revenue": sum((item.net_revenue for item in rows), Decimal(0)),
        "cogs_total": sum((item.cogs_total for item in rows), Decimal(0)),
    }
    # 订单类计数用 scope 级的全局去重事实（一个订单跨多个 SPU 只算一次）。
    order_count = sum(int(row["order_count"] or 0) for row in scope_rows)
    cancelled = sum(int(row["cancelled_order_count"] or 0) for row in scope_rows)
    domestic = sum(
        int(row["domestic_cancelled_order_count"] or 0) for row in scope_rows
    )
    refund = sum(int(row["refund_order_count"] or 0) for row in scope_rows)
    full_loss = sum(
        int(row["current_strict_full_loss_order_count"] or 0) for row in scope_rows
    )
    gmv_vnd = sum((_as_decimal(row["gmv_vnd"]) for row in scope_rows), Decimal(0))
    order_metrics = calculate_order_metrics(
        order_count=order_count,
        cancelled_orders=cancelled,
        domestic_cancelled_orders=domestic,
        strict_full_loss_order_count=full_loss,
        refund_order_count=refund,
    )
    fx = constants.fx
    vnd_per_cny = fx.usd_vnd / fx.usd_cny
    gmv = gmv_vnd / vnd_per_cny
    # 比率的唯一 owner 是引擎的 scope_overall_ratios：无解条件与窗口 totals 相同。
    ratios = scope_overall_ratios(
        net_revenue_cny=money_total["net_revenue"],
        strict_full_loss_cost_cny=money_total["strict_full_loss_cost"],
        spend_cny=money_total["spend"],
        cogs_kept_cny=sum((item.cogs_kept for item in rows), Decimal(0)),
        cogs_total_cny=money_total["cogs_total"],
        gmv_ad_cny=money_total["gmv_ad"],
    )
    totals = {
        "gmv": _money(gmv),
        "sales": _money(money_total["sales"]),
        "net_revenue": _money(money_total["net_revenue"]),
        "net_profit": _money(money_total["net_profit"]),
        "ad_spend": _money(money_total["spend"]),
        "roi_real": _money(ratios.roi_real),
        "order_count": order_count,
        "refund_rate": _money(order_metrics.refund_rate),
        "spu_count": len(wide_catalog),
    }
    # top_spus 只来自明细集合（在售），排序键与窗口路径一致。
    candidates = [
        item
        for item in rows
        if item.has_activity and item.spu_pk in detail_pks
    ]
    candidates.sort(key=lambda item: (-item.net_profit, item.spend, item.spu_pk))
    top_spus = [
        {
            "spu_pk": item.spu_pk,
            "spu_id": item.catalog.get("spu_id"),
            "title": item.catalog.get("title"),
            "shop_pk": (
                shop_pk_by_external.get(item.catalog.get("shop_id"))
                if item.catalog.get("shop_id")
                else None
            ),
            "shop_id": item.catalog.get("shop_id"),
            "shop_name": item.catalog.get("shop_name"),
            "net_profit": _money(item.net_profit),
            "gmv": _money(item.gmv_sales),
            "ad_spend": _money(item.spend),
            "roi_real": _money(item.roi_real),
            "refund_rate": _money(item.refund_rate),
            "order_count": item.order_count,
        }
        for item in candidates[:_TOP_SPU_LIMIT]
    ]
    return _SpuPreaggOverview(
        start=start,
        end=end,
        totals=totals,
        top_spus=top_spus,
        display_currency="CNY",
        fx_as_of=fx.as_of,
        calculated_at=max(row["calculated_at"] for row in scope_rows),
    )
