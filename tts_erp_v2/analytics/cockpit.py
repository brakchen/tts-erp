"""经营驾驶舱 aggregate read model (``GET /v2/bi/cockpit``).

One read-only endpoint feeds the cockpit page:

* window totals and the top-profit SPUs come from the SPU daily pre-aggregation
  tables (``analytics.bi_spu_daily`` / ``analytics.bi_scope_daily``) when they
  cover the window, are on the current version and their snapshot is fresh;
  otherwise they come from the canonical SPU profitability engine
  (``read_overview``).  One window never mixes the two sources;
* the daily series, the shop split and the previous-window comparison come
  either from the shop-day pre-aggregation table
  (``analytics.bi_shop_daily``, written by the independent systemd timer job
  ``tts_erp_v2.analytics.bi_preagg``) or, when that table does not fully cover
  the window or its snapshot is stale, from one facts query over
  ``commerce.sales_orders`` / ``commerce.sales_order_lines`` plus
  ``plugin.ad_daily``;
* every daily point carries the four daily ROI ratios.  They always come from
  the same source as that point's net profit: the pre-aggregation table when
  it covers the window (the table stores the ROI numerators and denominators,
  the reader sums them across shops and divides afterwards), the engine's one
  daily read otherwise.  A point never mixes the two.

No new calculation is introduced: GMV is ``quantity * unit_price`` on paid
orders, ad spend is ``mixed_real_cost`` of the product-level ad endpoint, and
net profit / ROI stay owned by the profitability engine. The pre-aggregated
rows carry the engine's own daily net profit; this module only re-aggregates
them and converts native amounts with the response FX snapshot. The dashboard
can opt into live revenue, ad spend and net profit from the shop comparison
reader. The other statistics retain their established source.
"""

from __future__ import annotations

import logging
import os
import time
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics import bi_preagg, outstanding_profit, shop_comparison
from tts_erp_v2.analytics.spu_profitability import (
    REPORTING_TIMEZONE,
    DailyRoi,
    FxRateUnavailable,
    ProfitScope,
    ReportingTimezoneUnavailable,
    RowView,
    SortDirection,
    SortField,
    SpuDailySums,
    calculate,
    calculate_order_metrics,
    consistent_read_snapshot,
    conversion_rates,
    daily_roi_ratios,
    formula_input_from_sums,
    read_daily_profit_and_roi_in_snapshot,
    read_daily_scope_catalog_in_snapshot,
    read_formula_constants_in_snapshot,
    read_overview,
    read_wide_catalog_in_snapshot,
    reporting_timezone,
    scope_overall_ratios,
)
from tts_erp_v2.analytics.spu_profitability._calendar import history_end
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2._common import error_response, request_id
from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES

log = logging.getLogger("tts_erp_v2.analytics.cockpit")

router = APIRouter(prefix="/v2/bi", tags=["bi"])

# Same product-level endpoint the profitability engine reads; campaign change
# logs must not be summed into spend or it double-counts.
_AD_DAILY_ENDPOINT = "/oec_ads/shopping/v1/oec/stat/post_product_list"
_MONEY_Q = Decimal("0.0001")
_RATE_Q = Decimal("0.00000001")
_TOP_SPU_LIMIT = 10

_ORDERS_SQL = """
WITH paid_orders AS (
    SELECT so.id AS order_pk,
           so.shop_pk,
           (coalesce(so.order_time, so.paid_at) AT TIME ZONE :tz)::date AS report_day
    FROM commerce.sales_orders so
    JOIN commerce.shops s ON s.id = so.shop_pk
    WHERE so.status = ANY(CAST(:paid_statuses AS text[]))
      {window_filter}
      AND {authorized}
      {shop_filter}
),
order_gmv AS (
    SELECT sl.order_pk, sum(sl.quantity * sl.unit_price) AS gmv_vnd
    FROM commerce.sales_order_lines sl
    JOIN paid_orders paid ON paid.order_pk = sl.order_pk
    GROUP BY sl.order_pk
)
SELECT paid.shop_pk,
       paid.report_day,
       count(DISTINCT paid.order_pk) AS order_count,
       coalesce(sum(order_gmv.gmv_vnd), 0) AS gmv_vnd
FROM paid_orders paid
LEFT JOIN order_gmv ON order_gmv.order_pk = paid.order_pk
GROUP BY paid.shop_pk, paid.report_day
ORDER BY paid.report_day, paid.shop_pk
"""

_AD_SQL = """
SELECT s.id AS shop_pk,
       d.day AS report_day,
       coalesce(sum(d.mixed_real_cost), 0) AS spend_usd
FROM plugin.ad_daily d
JOIN commerce.shops s
  ON s.platform = 'tiktok' AND s.shop_id = d.seller_id
WHERE d.endpoint = :endpoint
  {window_filter}
  AND {authorized}
  {shop_filter}
GROUP BY s.id, d.day
ORDER BY d.day, s.id
"""

_SHOPS_SQL = """
SELECT s.id AS shop_pk,
       s.platform,
       s.shop_id,
       s.account_name,
       s.shop_alias,
       s.region
FROM commerce.shops s
WHERE {authorized}
  {shop_filter}
ORDER BY s.id
"""

# ── 店铺日级预聚合读路径（analytics.bi_shop_daily） ─────────────────────────
# 写入方是 tts_erp_v2.analytics.bi_preagg（独立 systemd timer）。窗口内每天
# 一行，所以「某店某天没有行」只表示这一段没被作业覆盖过，读侧据此整窗回退
# 现算；has_activity 用来推导「不传日期 = 全部历史」的有效起止日，并保持
# shops 只列出窗口内有业务的店铺。totals / top_spus 仍由利润引擎现算。
_PREAGG_FRESHNESS = timedelta(minutes=30)
_PREAGG_RECENT_DAYS = 31

# 读侧 SQL 直接 select 迁移 0102 新增的五个分量列。表存在但列缺失时（例如某个
# 环境跳过了 0102 就上了新代码），_preagg_rows 会抛 UndefinedColumn 把接口打成
# 500；所以「表 + 五个列都在」是走预聚合的前提，缺列就整窗回退引擎。
_PREAGG_ROI_COMPONENT_COLUMNS = (
    "roi_nc_prime_cny",
    "roi_spend_cny",
    "roi_cogs_kept_cny",
    "roi_ad_gmv_cny",
    "roi_ad_max_spend_cny",
)

# 一次往返同时判表与列：to_regclass 在表不存在时返回 NULL（不抛错）；列的
# 存在性走 pg_class / pg_namespace / pg_attribute 的目录索引，比
# information_schema.columns 的视图 join 便宜。表不存在时子查询返回 0 行，count 为 0。
_PREAGG_TABLE_SQL = """
SELECT to_regclass('analytics.bi_shop_daily') IS NOT NULL AS table_exists,
       (SELECT count(*)
          FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
         WHERE n.nspname = 'analytics'
           AND c.relname = 'bi_shop_daily'
           AND a.attnum > 0
           AND NOT a.attisdropped
           AND CAST(a.attname AS text) = ANY(CAST(:component_columns AS text[]))
       ) AS component_columns
"""

_PREAGG_FRESHNESS_SQL = """
SELECT count(*) AS shop_count, min(latest) AS oldest_latest
FROM (
    SELECT shop_pk, max(calculated_at) AS latest
    FROM analytics.bi_shop_daily
    WHERE shop_pk = ANY(CAST(:shop_pks AS bigint[]))
      AND report_day >= CAST(:recent_start AS date)
    GROUP BY shop_pk
) recent
"""

_PREAGG_ACTIVE_BOUNDS_SQL = """
SELECT min(report_day) AS first_active, max(report_day) AS last_active
FROM analytics.bi_shop_daily
WHERE shop_pk = ANY(CAST(:shop_pks AS bigint[]))
  AND has_activity
  {window_filter}
"""

_PREAGG_ROWS_SQL = """
SELECT shop_pk,
       report_day,
       gmv_vnd,
       order_count,
       ad_spend_usd,
       net_profit_cny,
       has_activity,
       calculation_version,
       calculated_at,
       roi_nc_prime_cny,
       roi_spend_cny,
       roi_cogs_kept_cny,
       roi_ad_gmv_cny,
       roi_ad_max_spend_cny
FROM analytics.bi_shop_daily
WHERE shop_pk = ANY(CAST(:shop_pks AS bigint[]))
  AND report_day >= CAST(:start AS date)
  AND report_day <= CAST(:end AS date)
ORDER BY report_day, shop_pk
"""


def _preagg_read_enabled() -> bool:
    """Kill switch: ``TTS_ERP_BI_PREAGG_READ=0`` forces the engine-only path."""
    return os.environ.get("TTS_ERP_BI_PREAGG_READ", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


# 目录查询的进程内缓存：表结构只随迁移变化（部署流水线重启前跑 alembic upgrade
# head），每个请求都发一遍目录查询没有必要。缓存 60 秒，稳态请求零额外 SQL。
# 只缓存「就绪」这一种结果：不就绪时不缓存，所以迁移补上列之后下一个请求立刻
# 生效（也不给测试里临时建表的场景留陈旧状态）。
_PREAGG_SCHEMA_CACHE_TTL_SECONDS = 60.0
_preagg_schema_cache: tuple[float, bool] | None = None


def _preagg_table_ready(session: Session) -> bool:
    """表与 0102 的五个分量列都在，才允许走预聚合读路径。

    缺列时返回 False（整窗回退引擎），而不是让 _preagg_rows 抛
    UndefinedColumn 把接口打成 500。
    """
    global _preagg_schema_cache
    if not _preagg_read_enabled():
        return False
    cached = _preagg_schema_cache
    now = time.monotonic()
    if cached is not None and now - cached[0] < _PREAGG_SCHEMA_CACHE_TTL_SECONDS:
        return cached[1]
    row = (
        session.execute(
            text(_PREAGG_TABLE_SQL),
            {"component_columns": list(_PREAGG_ROI_COMPONENT_COLUMNS)},
        )
        .mappings()
        .one()
    )
    ready = bool(row["table_exists"]) and int(row["component_columns"] or 0) == len(
        _PREAGG_ROI_COMPONENT_COLUMNS
    )
    if ready:
        _preagg_schema_cache = (now, True)
    else:
        _preagg_schema_cache = None
    return ready


def _recent_report_start(now: datetime) -> date:
    """report_day uses Vietnam calendar dates, while freshness age uses instants."""
    return now.astimezone(REPORTING_TIMEZONE).date() - timedelta(days=_PREAGG_RECENT_DAYS)


def _preagg_shops_fresh(
    session: Session, *, shop_pks: list[int], now: datetime
) -> bool:
    """Every authorized shop must have a recent successful job run."""
    row = (
        session.execute(
            text(_PREAGG_FRESHNESS_SQL),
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


def _preagg_effective_window(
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
                _PREAGG_ACTIVE_BOUNDS_SQL.format(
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


def _preagg_rows(
    session: Session, *, shop_pks: list[int], start: date, end: date
) -> list[dict[str, Any]]:
    """Raw metric rows for ``[start, end]``; coverage is judged separately.

    取数与覆盖判定分开，是因为相邻的两个窗口可以共用一次取数：合并读回的行按
    report_day 切回各自窗口后，覆盖判定仍然逐窗口做。
    """
    return [
        dict(row)
        for row in session.execute(
            text(_PREAGG_ROWS_SQL),
            {"shop_pks": shop_pks, "start": start, "end": end},
        ).mappings()
    ]


def _preagg_covers(
    rows: list[dict[str, Any]], *, shop_pks: list[int], start: date, end: date
) -> bool:
    """Every shop x day of ``[start, end]`` is present and on this version."""
    days = (end - start).days + 1
    if len(rows) != len(shop_pks) * days:
        return False
    return not any(
        row["calculation_version"] != bi_preagg.CALCULATION_VERSION for row in rows
    )


@dataclass(frozen=True, slots=True)
class _PreaggFacts:
    """Pre-aggregated replacement for the facts queries of one window."""

    start: date
    end: date
    order_rows: list[dict[str, Any]]
    ad_rows: list[dict[str, Any]]
    profit_by_day: dict[date, Decimal]
    roi_by_day: dict[date, DailyRoi]
    active_shop_pks: frozenset[int]
    previous_facts: dict[str, Any] | None
    previous_start: date | None
    previous_end: date | None
    calculated_at: datetime


def _preagg_facts(
    session: Session,
    *,
    shop_pks: list[int],
    start_date: date | None,
    end_date: date | None,
    now: datetime,
    usd_cny: Decimal,
    vnd_per_cny: Decimal,
    include_previous: bool = True,
) -> _PreaggFacts | None:
    """Read one window from ``bi_shop_daily``; ``None`` means fall back."""
    if not _preagg_shops_fresh(session, shop_pks=shop_pks, now=now):
        return None
    window = _preagg_effective_window(
        session, shop_pks=shop_pks, start_date=start_date, end_date=end_date
    )
    if window is None:
        return None
    start, end = window

    # 上一个窗口与当前窗口在日期上首尾相接（上窗口最后一天就是当前窗口的前一天），
    # 所以一次查询就能覆盖两段：按 [previous.start, end] 取回后，按 report_day 切回
    # 各自的窗口。覆盖判定仍然逐窗口做——任一段缺行或版本不符就整窗回退引擎。
    previous: _Window | None = None
    if include_previous and start_date is not None and end_date is not None:
        previous = _Window(
            start=start, end=end, zone=REPORTING_TIMEZONE, zone_name=REPORTING_TIMEZONE.key
        ).previous()
    read_start = previous.start if previous is not None else start
    all_rows = _preagg_rows(session, shop_pks=shop_pks, start=read_start, end=end)

    previous_facts: dict[str, Any] | None = None
    previous_start: date | None = None
    previous_end: date | None = None
    if previous is None:
        rows = all_rows
        if not _preagg_covers(rows, shop_pks=shop_pks, start=start, end=end):
            return None
    else:
        rows = [row for row in all_rows if row["report_day"] >= start]
        previous_rows = [row for row in all_rows if row["report_day"] < start]
        if not _preagg_covers(rows, shop_pks=shop_pks, start=start, end=end):
            return None
        if not _preagg_covers(
            previous_rows, shop_pks=shop_pks, start=previous.start, end=previous.end
        ):
            return None
        previous_facts = _window_facts(
            _preagg_order_rows(previous_rows),
            _preagg_ad_rows(previous_rows),
            usd_cny=usd_cny,
            vnd_per_cny=vnd_per_cny,
        )
        previous_start = previous.start
        previous_end = previous.end

    profit_by_day: dict[date, Decimal] = defaultdict(Decimal)
    nc_prime_by_day: dict[date, Decimal] = defaultdict(Decimal)
    spend_by_day: dict[date, Decimal] = defaultdict(Decimal)
    cogs_kept_by_day: dict[date, Decimal] = defaultdict(Decimal)
    ad_gmv_by_day: dict[date, Decimal] = defaultdict(Decimal)
    ad_max_spend_by_day: dict[date, Decimal] = defaultdict(Decimal)
    for row in rows:
        day = row["report_day"]
        profit_by_day[day] += _as_decimal(row["net_profit_cny"])
        nc_prime_by_day[day] += _as_decimal(row["roi_nc_prime_cny"])
        spend_by_day[day] += _as_decimal(row["roi_spend_cny"])
        cogs_kept_by_day[day] += _as_decimal(row["roi_cogs_kept_cny"])
        ad_gmv_by_day[day] += _as_decimal(row["roi_ad_gmv_cny"])
        ad_max_spend_by_day[day] += _as_decimal(row["roi_ad_max_spend_cny"])
    # 跨店先对分量求和再相除；不对各店比值求平均。
    roi_by_day: dict[date, DailyRoi] = {}
    for day in sorted(profit_by_day):
        roi_by_day[day] = _roi_from_components(
            day=day,
            nc_prime_cny=nc_prime_by_day[day],
            spend_cny=spend_by_day[day],
            cogs_kept_cny=cogs_kept_by_day[day],
            ad_gmv_cny=ad_gmv_by_day[day],
            ad_max_spend_cny=ad_max_spend_by_day[day],
        )
    return _PreaggFacts(
        start=start,
        end=end,
        order_rows=_preagg_order_rows(rows),
        ad_rows=_preagg_ad_rows(rows),
        profit_by_day=dict(profit_by_day),
        roi_by_day=roi_by_day,
        active_shop_pks=frozenset(
            int(row["shop_pk"]) for row in rows if row["has_activity"]
        ),
        previous_facts=previous_facts,
        previous_start=previous_start,
        previous_end=previous_end,
        calculated_at=max(row["calculated_at"] for row in rows),
    )


def _preagg_order_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "shop_pk": int(row["shop_pk"]),
            "report_day": row["report_day"],
            "gmv_vnd": row["gmv_vnd"],
            "order_count": int(row["order_count"] or 0),
        }
        for row in rows
    ]


def _preagg_ad_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "shop_pk": int(row["shop_pk"]),
            "report_day": row["report_day"],
            "spend_usd": row["ad_spend_usd"],
        }
        for row in rows
    ]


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


@dataclass(frozen=True, slots=True)
class _Window:
    start: date  # inclusive local date
    end: date  # inclusive local date
    zone: tzinfo
    zone_name: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def previous(self) -> _Window:
        end = self.start - timedelta(days=1)
        return _Window(
            start=end - timedelta(days=self.days - 1),
            end=end,
            zone=self.zone,
            zone_name=self.zone_name,
        )


def _money(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value.quantize(_MONEY_Q, rounding=ROUND_HALF_UP), "f")


def _roi_from_components(
    *,
    day: date,
    nc_prime_cny: Decimal,
    spend_cny: Decimal,
    cogs_kept_cny: Decimal,
    ad_gmv_cny: Decimal,
    ad_max_spend_cny: Decimal,
) -> DailyRoi:
    """One day's four ROI ratios from that day's summed components.

    The metric table stores the numerators and denominators, not the
    ratios: a ratio cannot be summed across shops, but its components
    can.  The reader sums them first and divides afterwards, using the
    same helper as the engine, so the two paths cannot drift apart.
    """
    (
        roi_real,
        roi_breakeven,
        ad_system_actual_roi,
        ad_system_breakeven_roi,
    ) = daily_roi_ratios(
        nc_prime_cny=nc_prime_cny,
        spend_cny=spend_cny,
        cogs_kept_cny=cogs_kept_cny,
        ad_gmv_cny=ad_gmv_cny,
        ad_max_spend_cny=ad_max_spend_cny,
    )
    return DailyRoi(
        day=day,
        roi_real=roi_real,
        roi_breakeven=roi_breakeven,
        ad_system_actual_roi=ad_system_actual_roi,
        ad_system_breakeven_roi=ad_system_breakeven_roi,
    )


def _roi_payload(roi: DailyRoi | None) -> dict[str, str | None]:
    """One day's four ROI ratios; a missing day means no sample.

    The engine owns the ratios; the cockpit only serializes them with the
    endpoint's money convention: four decimals, or ``null`` when the day has
    no ad spend or the denominator has no solution.
    """
    if roi is None:
        return {
            "roi_real": None,
            "roi_breakeven": None,
            "ad_system_actual_roi": None,
            "ad_system_breakeven_roi": None,
        }
    return {
        "roi_real": _money(roi.roi_real),
        "roi_breakeven": _money(roi.roi_breakeven),
        "ad_system_actual_roi": _money(roi.ad_system_actual_roi),
        "ad_system_breakeven_roi": _money(roi.ad_system_breakeven_roi),
    }


def _as_decimal(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value or 0))


def _reporting_zone(session: Session, *, shop_pk: int | None) -> tuple[tzinfo, str]:
    if shop_pk is None:
        return REPORTING_TIMEZONE, REPORTING_TIMEZONE.key
    try:
        zone = reporting_timezone(session, shop_pk=shop_pk)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return zone, zone.key if isinstance(zone, ZoneInfo) else str(zone)


def _shop_rows(
    session: Session, *, shop_pk: int | None, authorized: str
) -> list[dict[str, Any]]:
    shop_filter = "AND s.id = :shop_pk" if shop_pk is not None else ""
    rows = session.execute(
        text(_SHOPS_SQL.format(authorized=authorized, shop_filter=shop_filter)),
        {"shop_pk": shop_pk} if shop_pk is not None else {},
    ).mappings()
    return [dict(row) for row in rows]


def _order_rows(
    session: Session,
    *,
    zone: tzinfo,
    zone_name: str,
    start: date | None,
    end: date | None,
    shop_pk: int | None,
    authorized: str,
    shop_filter: str,
) -> list[dict[str, Any]]:
    conditions: list[str] = []
    params: dict[str, Any] = {
        "tz": zone_name,
        "paid_statuses": sorted(PAID_SALES_ORDER_STATUSES),
    }
    if start is not None:
        conditions.append(
            "AND coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz)"
        )
        params["ws"] = datetime.combine(
            start, datetime.min.time(), tzinfo=zone
        ).astimezone(UTC)
    if end is not None:
        conditions.append(
            "AND coalesce(so.order_time, so.paid_at) < CAST(:we AS timestamptz)"
        )
        params["we"] = datetime.combine(
            end + timedelta(days=1), datetime.min.time(), tzinfo=zone
        ).astimezone(UTC)
    if shop_pk is not None:
        params["shop_pk"] = shop_pk
    rows = session.execute(
        text(
            _ORDERS_SQL.format(
                authorized=authorized,
                shop_filter=shop_filter,
                window_filter="\n      ".join(conditions),
            )
        ),
        params,
    ).mappings()
    return [dict(row) for row in rows]


def _ad_rows(
    session: Session,
    *,
    start: date | None,
    end: date | None,
    shop_pk: int | None,
    authorized: str,
    shop_filter: str,
) -> list[dict[str, Any]]:
    conditions: list[str] = []
    params: dict[str, Any] = {"endpoint": _AD_DAILY_ENDPOINT}
    if start is not None:
        conditions.append("AND d.day >= CAST(:ad_start AS date)")
        params["ad_start"] = start
    if end is not None:
        conditions.append("AND d.day < CAST(:ad_end AS date)")
        params["ad_end"] = end + timedelta(days=1)
    if shop_pk is not None:
        params["shop_pk"] = shop_pk
    rows = session.execute(
        text(
            _AD_SQL.format(
                authorized=authorized,
                shop_filter=shop_filter,
                window_filter="\n  ".join(conditions),
            )
        ),
        params,
    ).mappings()
    return [dict(row) for row in rows]


def _daily_series(
    *,
    window: _Window,
    order_rows: list[dict[str, Any]],
    ad_rows: list[dict[str, Any]],
    profit_by_day: dict[date, Decimal | None],
    roi_by_day: dict[date, DailyRoi],
    usd_cny: Decimal,
    vnd_per_cny: Decimal,
) -> list[dict[str, Any]]:
    days = [window.start + timedelta(days=offset) for offset in range(window.days)]
    gmv_by_day: dict[date, Decimal] = {day: Decimal(0) for day in days}
    orders_by_day: dict[date, int] = {day: 0 for day in days}
    spend_by_day: dict[date, Decimal] = {day: Decimal(0) for day in days}
    for row in order_rows:
        day = row["report_day"]
        if day not in gmv_by_day:
            continue
        gmv_by_day[day] += _as_decimal(row["gmv_vnd"])
        orders_by_day[day] += int(row["order_count"] or 0)
    for row in ad_rows:
        day = row["report_day"]
        if day in spend_by_day:
            spend_by_day[day] += _as_decimal(row["spend_usd"])
    return [
        {
            "date": day.isoformat(),
            "gmv": _money(gmv_by_day[day] / vnd_per_cny),
            "order_count": orders_by_day[day],
            "ad_spend": _money(spend_by_day[day] * usd_cny),
            "net_profit": _money(profit_by_day.get(day, Decimal(0))),
            **_roi_payload(roi_by_day.get(day)),
        }
        for day in days
    ]


def _window_facts(
    order_rows: list[dict[str, Any]],
    ad_rows: list[dict[str, Any]],
    *,
    usd_cny: Decimal,
    vnd_per_cny: Decimal,
) -> dict[str, Any]:
    gmv_vnd = sum(
        (_as_decimal(row["gmv_vnd"]) for row in order_rows), Decimal(0)
    )
    spend_usd = sum(
        (_as_decimal(row["spend_usd"]) for row in ad_rows), Decimal(0)
    )
    return {
        "gmv": _money(gmv_vnd / vnd_per_cny),
        "order_count": sum(int(row["order_count"] or 0) for row in order_rows),
        "ad_spend": _money(spend_usd * usd_cny),
    }


def _shops_breakdown(
    *,
    shop_meta: list[dict[str, Any]],
    order_rows: list[dict[str, Any]],
    ad_rows: list[dict[str, Any]],
    usd_cny: Decimal,
    vnd_per_cny: Decimal,
) -> list[dict[str, Any]]:
    gmv_vnd: dict[int, Decimal] = defaultdict(Decimal)
    orders: dict[int, int] = defaultdict(int)
    spend_usd: dict[int, Decimal] = defaultdict(Decimal)
    for row in order_rows:
        key = int(row["shop_pk"])
        gmv_vnd[key] += _as_decimal(row["gmv_vnd"])
        orders[key] += int(row["order_count"] or 0)
    for row in ad_rows:
        spend_usd[int(row["shop_pk"])] += _as_decimal(row["spend_usd"])
    ranked: list[tuple[Decimal, int, dict[str, Any]]] = []
    for shop in shop_meta:
        key = int(shop["shop_pk"])
        if key not in gmv_vnd and key not in spend_usd:
            continue
        gmv_cny = gmv_vnd[key] / vnd_per_cny
        ranked.append(
            (
                gmv_cny,
                key,
                {
                    "shop_pk": key,
                    "shop_id": shop["shop_id"],
                    "account_name": shop["account_name"],
                    "shop_alias": shop["shop_alias"],
                    "region": shop["region"],
                    "gmv": _money(gmv_cny),
                    "order_count": orders[key],
                    "ad_spend": _money(spend_usd[key] * usd_cny),
                },
            )
        )
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in ranked]


def _totals_payload(totals: Any) -> dict[str, Any]:
    return {
        "gmv": _money(totals.gmv),
        "sales": _money(totals.sales),
        "net_revenue": _money(totals.net_revenue),
        "net_profit": _money(totals.net_profit),
        "ad_spend": _money(totals.spend),
        "roi_real": _money(totals.roi_real),
        "order_count": totals.order_count,
        "refund_rate": _money(totals.refund_rate),
        "spu_count": totals.row_count,
    }


def _top_spus_payload(
    rows: tuple[Any, ...], shop_pk_by_external: dict[str, int]
) -> list[dict[str, Any]]:
    return [
        {
            "spu_pk": row.spu_pk,
            "spu_id": row.spu_id,
            "title": row.title,
            "shop_pk": shop_pk_by_external.get(row.shop_id) if row.shop_id else None,
            "shop_id": row.shop_id,
            "shop_name": row.shop_name,
            "net_profit": _money(row.net_profit),
            "gmv": _money(row.gmv_sales),
            "ad_spend": _money(row.spend),
            "roi_real": _money(row.roi_real),
            "refund_rate": _money(row.refund_rate),
            "order_count": row.order_count,
        }
        for row in rows
    ]


def _fx_error(request: Request):
    return error_response(
        status=503,
        code="FX_RATE_UNAVAILABLE",
        message="汇率数据缺失，无法计算结果",
        request_id=request_id(request),
        retryable=True,
    )


@router.get("/outstanding-profit")
def get_outstanding_profit(
    session: Annotated[Session, Depends(get_session)],
    as_of_date: Annotated[date | None, Query()] = None,
    shop_pk: Annotated[int | None, Query(ge=1)] = None,
    run_id: Annotated[UUID | None, Query()] = None,
) -> dict[str, Any]:
    """Frozen Vietnam-close contributions before ads, with same-order reconciliation."""
    with consistent_read_snapshot(session) as known_at:
        shops = _shop_rows(
            session,
            shop_pk=shop_pk,
            authorized=f"s.platform = 'tiktok' AND {authorized_shop_clause('s')}",
        )
        if shop_pk is not None and not shops:
            raise HTTPException(status_code=404, detail="shop not found or not authorized")
        try:
            return outstanding_profit.read_snapshot(
                session, shops, as_of_date=as_of_date, run_id=run_id, known_at=known_at
            )
        except outstanding_profit.RunNotFound as exc:
            raise HTTPException(status_code=404, detail="forecast run not found") from exc


@router.get("/shop-comparison")
def get_shop_comparison(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    period: shop_comparison.Period = "week",
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    through_yesterday: bool = False,
) -> Any:
    """Preset windows, or one explicitly chosen range.

    ``start_date`` and ``end_date`` must be sent together; they replace
    ``period`` with an absolute window shared by every shop.
    """
    if (start_date is None) != (end_date is None):
        raise HTTPException(
            status_code=422,
            detail="start_date and end_date must be provided together",
        )
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date must be <= end_date")
    try:
        with consistent_read_snapshot(session) as calculated_at:
            end_date = history_end(calculated_at, start_date, end_date, legacy=through_yesterday and period == "all")
            shops = _shop_rows(session, shop_pk=None,
                               authorized=f"s.platform = 'tiktok' AND {authorized_shop_clause('s')}")
            return shop_comparison.read_matrix(
                session,
                shops,
                period,
                calculated_at,
                start_date=start_date,
                end_date=end_date,
            )
    except FxRateUnavailable:
        return _fx_error(request)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/cockpit")
def get_cockpit(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    shop_pk: Annotated[int | None, Query(ge=1)] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    profit_basis: Literal["shop_comparison"] | None = None,
    through_yesterday: bool = False,
) -> Any:
    """One cockpit payload: window totals, daily series, shop split, top SPUs."""
    try:
        with consistent_read_snapshot(session) as calculated_at:
            end_date = history_end(calculated_at, start_date, end_date, legacy=through_yesterday)
            return _cockpit_payload(
                session,
                calculated_at=calculated_at,
                shop_pk=shop_pk,
                start_date=start_date,
                end_date=end_date,
                profit_basis=profit_basis,
            )
    except FxRateUnavailable:
        return _fx_error(request)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _cockpit_payload(
    session: Session,
    *,
    calculated_at: datetime,
    shop_pk: int | None,
    start_date: date | None,
    end_date: date | None,
    profit_basis: Literal["shop_comparison"] | None = None,
) -> Any:
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date must be <= end_date")
    authorized = authorized_shop_clause("s")
    shop_filter = "AND s.id = :shop_pk" if shop_pk is not None else ""
    shop_meta = _shop_rows(session, shop_pk=shop_pk, authorized=authorized)
    if shop_pk is not None and not shop_meta:
        raise HTTPException(status_code=404, detail="shop not found or not authorized")
    zone, zone_name = _reporting_zone(session, shop_pk=shop_pk)
    # 上一个窗口与当前窗口首尾相接（上窗口最后一天 = 当前窗口的前一天），两条事实
    # 查询各扫一遍连续区间就够：先按 [previous.start, end] 一次取完，再按 report_day
    # 切回两个窗口。事实 SQL 的分组粒度是 (shop_pk, report_day)，与窗口边界对齐，
    # 切出来的两组行与分两次查逐行相同。
    previous_window: _Window | None = None
    if start_date is not None and end_date is not None:
        previous_window = _Window(
            start=start_date, end=end_date, zone=zone, zone_name=zone_name
        ).previous()

    usd_cny, vnd_per_cny = conversion_rates(session)

    fact_kwargs = {
        "shop_pk": shop_pk,
        "authorized": authorized,
        "shop_filter": shop_filter,
    }
    scope = ProfitScope(
        shop_pk=shop_pk,
        start_date=start_date,
        end_date=end_date,
    )
    view = RowView(
        sort=SortField.NET_PROFIT,
        direction=SortDirection.DESC,
        limit=_TOP_SPU_LIMIT,
        offset=0,
    )

    # 店铺日级预聚合可用时，series / shops / previous 读指标表；窗口覆盖不全或
    # 快照过旧就整窗回退现算，不做「部分预聚合 + 部分现算」的混合。
    shop_pks = [int(shop["shop_pk"]) for shop in shop_meta]
    preagg = (
        _preagg_facts(
            session,
            shop_pks=shop_pks,
            start_date=start_date,
            end_date=end_date,
            now=calculated_at,
            usd_cny=usd_cny,
            vnd_per_cny=vnd_per_cny,
        )
        if shop_pks and _preagg_table_ready(session)
        else None
    )

    previous_order_rows: list[dict[str, Any]] = []
    previous_ad_rows: list[dict[str, Any]] = []
    if preagg is not None:
        order_rows = preagg.order_rows
        ad_rows = preagg.ad_rows
    else:
        # 当前窗口与上一个窗口合成一次取数，再按 report_day 切回两段。
        fact_start = (
            previous_window.start if previous_window is not None else start_date
        )
        fact_order_rows = _order_rows(
            session,
            zone=zone,
            zone_name=zone_name,
            start=fact_start,
            end=end_date,
            **fact_kwargs,
        )
        fact_ad_rows = _ad_rows(
            session, start=fact_start, end=end_date, **fact_kwargs
        )
        if previous_window is None:
            order_rows = fact_order_rows
            ad_rows = fact_ad_rows
        else:
            boundary = previous_window.end
            order_rows = [
                row for row in fact_order_rows if row["report_day"] > boundary
            ]
            previous_order_rows = [
                row for row in fact_order_rows if row["report_day"] <= boundary
            ]
            ad_rows = [row for row in fact_ad_rows if row["report_day"] > boundary]
            previous_ad_rows = [
                row for row in fact_ad_rows if row["report_day"] <= boundary
            ]

    # totals / top_spus：SPU 日级预聚合可用时读两张新表，否则跑利润引擎现算。
    # 两者不混合：一个窗口要么整窗走预聚合，要么整窗走引擎。
    shop_pk_by_external = {
        str(shop["shop_id"]): int(shop["shop_pk"]) for shop in shop_meta
    }
    spu_preagg = (
        _spu_preagg_overview(
            session,
            shop_pks=shop_pks,
            start_date=start_date,
            end_date=end_date,
            now=calculated_at,
            scope=scope,
            calculated_at=calculated_at,
            shop_pk_by_external=shop_pk_by_external,
            window=(preagg.start, preagg.end) if preagg is not None else None,
        )
        if shop_pks and _spu_preagg_table_ready(session)
        else None
    )
    if spu_preagg is not None:
        totals_payload = spu_preagg.totals
        top_spus_payload = spu_preagg.top_spus
        display_currency = spu_preagg.display_currency
        fx_as_of = spu_preagg.fx_as_of
    else:
        overview = read_overview(session, scope=scope, view=view)
        totals_payload = _totals_payload(overview.totals)
        top_spus_payload = _top_spus_payload(overview.items, shop_pk_by_external)
        display_currency = overview.basis.display_currency
        fx_as_of = overview.basis.fx.as_of

    if preagg is not None:
        # 预聚合可用时：net_profit 与四个 ROI 都来自指标表，同一套各店本地日界。
        profit_by_day = preagg.profit_by_day
        roi_by_day = preagg.roi_by_day
    else:
        # 回退时：两者都来自同一次引擎日读；一个走预聚合、一个走引擎的混合不允许。
        daily = read_daily_profit_and_roi_in_snapshot(
            session, scope=scope, calculated_at=calculated_at
        )
        profit_by_day = {item.day: item.net_profit_cny for item in daily.net_profit}
        roi_by_day = {item.day: item for item in daily.roi}

    aligned_days: dict[date | None, shop_comparison.Facts] | None = None
    forecast_days: dict[date, shop_comparison.Facts] = defaultdict(shop_comparison.Facts)
    forecast_scope = False
    if profit_basis == "shop_comparison":
        aligned_days = defaultdict(shop_comparison.Facts)
        aligned_start = previous_window.start if previous_window else start_date
        for shop in shop_meta:
            include_forecast = shop_pk is not None or shop_comparison.comparison_number(shop) is not None
            forecast_scope |= include_forecast
            try:
                shop_zone = reporting_timezone(session, shop_pk=int(shop["shop_pk"]))
            except ReportingTimezoneUnavailable:
                if shop_pk is not None:
                    raise
                shop_zone = zone
            for day, fact in shop_comparison.read_shop_days(
                session, shop, start=aligned_start, end=end_date, zone=shop_zone,
                now=calculated_at, rates=(usd_cny, vnd_per_cny),
                include_forecast=include_forecast, forecast_start=start_date,
            ).items():
                aligned_days[day].add(fact)
                if include_forecast and day is not None:
                    forecast_days[day].add(fact)
        financials = shop_comparison.window_totals(aligned_days, start_date, end_date)
        totals_payload.update(
            net_revenue=_money(financials.revenue if financials.has_revenue_inputs else None),
            net_profit=_money(financials.net_profit),
            ad_spend=_money(financials.ads),
        )
        profit_by_day = {
            day: fact.net_profit
            for day, fact in aligned_days.items()
            if day is not None and (start_date is None or day >= start_date)
        }

    effective_start: date | None
    effective_end: date | None
    if preagg is not None and aligned_days is None:
        effective_start = preagg.start
        effective_end = preagg.end
    else:
        # Unbounded totals may include undated orders; they cannot establish
        # the first/last day of a trend or be compared with calendar dates.
        fact_days = [
            row["report_day"] for row in (*order_rows, *ad_rows)
            if row["report_day"] is not None
        ]
        fact_days += list(profit_by_day)
        effective_start = (
            start_date
            if start_date is not None
            else (min(fact_days) if fact_days else None)
        )
        effective_end = (
            end_date if end_date is not None else (max(fact_days) if fact_days else None)
        )

    previous_facts: dict[str, Any] | None = None
    previous_start: date | None = None
    previous_end: date | None = None
    if previous_window is not None:
        if preagg is not None:
            previous_facts = preagg.previous_facts
            previous_start = preagg.previous_start
            previous_end = preagg.previous_end
        else:
            previous_facts = _window_facts(
                previous_order_rows,
                previous_ad_rows,
                usd_cny=usd_cny,
                vnd_per_cny=vnd_per_cny,
            )
            previous_start = previous_window.start
            previous_end = previous_window.end

    if aligned_days is not None and previous_facts is not None:
        previous_facts["ad_spend"] = _money(
            shop_comparison.window_totals(aligned_days, previous_start, previous_end).ads
        )

    days = 0
    series: list[dict[str, Any]] = []
    if (
        effective_start is not None
        and effective_end is not None
        and effective_start <= effective_end
    ):
        effective = _Window(
            start=effective_start, end=effective_end, zone=zone, zone_name=zone_name
        )
        days = effective.days
        series = _daily_series(
            window=effective,
            order_rows=order_rows,
            ad_rows=ad_rows,
            profit_by_day=profit_by_day,
            roi_by_day=roi_by_day,
            usd_cny=usd_cny,
            vnd_per_cny=vnd_per_cny,
        )
        if aligned_days is not None:
            for row in series:
                day = date.fromisoformat(row["date"])
                fact = aligned_days.get(day)
                row["ad_spend"] = _money(fact.ads if fact else Decimal(0))
                row["forecast_profit"] = _money(
                    forecast_days[day].forecast_profit if forecast_scope else None
                )
                row["forecast_quality"] = forecast_days[day].forecast.quality()

    # Preaggregated and live profitability share the Vietnam calendar.
    totals_source = "preagg" if spu_preagg is not None else "engine"
    timezone_source = "vietnam"
    zone_name = REPORTING_TIMEZONE.key
    breakdown_meta = (
        [
            shop
            for shop in shop_meta
            if int(shop["shop_pk"]) in preagg.active_shop_pks
        ]
        if preagg is not None
        else shop_meta
    )

    status = {}
    if profit_basis == "shop_comparison":
        from .forecast_audit.freshness import source_status

        status = {
            "sources": source_status(session, shop_pk, calculated_at, start_date, end_date),
            "forecast_quality": shop_comparison.window_totals(
                forecast_days, start_date, end_date
            ).forecast.quality(),
        }
    return {
        **status,
        "range": {
            "start": effective_start.isoformat() if effective_start else None,
            "end": effective_end.isoformat() if effective_end else None,
            "days": days,
            "preset": "custom" if (start_date is not None or end_date is not None) else "all",
            "timezone": zone_name,
            "timezone_source": timezone_source,
            "previous_start": previous_start.isoformat() if previous_start else None,
            "previous_end": previous_end.isoformat() if previous_end else None,
        },
        "scope": {"shop_pk": shop_pk, "shop_count": len(shop_meta)},
        "currency": {
            "display": display_currency,
            "usd_cny": format(usd_cny, "f"),
            "vnd_cny": format(
                (Decimal(1) / vnd_per_cny).quantize(
                    _RATE_Q, rounding=ROUND_HALF_UP
                ),
                "f",
            ),
            "as_of": fx_as_of.isoformat(),
        },
        "totals": totals_payload,
        "previous": previous_facts,
        "series": series,
        "shops": _shops_breakdown(
            shop_meta=breakdown_meta,
            order_rows=order_rows,
            ad_rows=ad_rows,
            usd_cny=usd_cny,
            vnd_per_cny=vnd_per_cny,
        ),
        "top_spus": top_spus_payload,
        "data_source": "preagg" if preagg is not None else "engine",
        # totals / top_spus 的来源标记：预聚合可用时是 preagg，否则是引擎现算。
        "totals_source": totals_source,
        "profit_basis": profit_basis,
        "snapshot": (
            {
                "calculated_at": preagg.calculated_at.isoformat(),
                "calculation_version": bi_preagg.CALCULATION_VERSION,
            }
            if preagg is not None
            else None
        ),
    }


def _panel_range(start, end, points):
    first = start or min(points, default=None)
    last = end or max(points, default=None)
    size = (last - first).days + 1 if first and last else 0
    return {
        "start": first, "end": last, "days": size, "timezone": REPORTING_TIMEZONE.key,
        "timezone_source": "vietnam", "preset": "custom" if start else "all",
    }, [first + timedelta(days=i) for i in range(size)]


def _business(session, shops, shop_pk, start, end, now, rates):
    from . import business_history as history
    from .forecast_audit.freshness import source_status

    sc = shop_comparison
    today = now.astimezone(REPORTING_TIMEZONE).date()
    window = sc.ComparisonWindow(start, end)
    targets = [s for s in shops if shop_pk is None or s["shop_pk"] == shop_pk
               or sc.comparison_number(s) is not None]
    pks = [int(shop["shop_pk"]) for shop in targets]
    cached, stamp = {}, None
    # Comparison includes cancellations as well as paid orders. Undated
    # losses belong in all-time totals but cannot occupy a calendar bucket.
    if _preagg_read_enabled() and (start or not session.scalar(
        text(_SPU_PREAGG_UNDATED_ORDERS_SQL),
        {"shop_pks": pks, "paid_statuses": [*PAID_SALES_ORDER_STATUSES, "CANCELLED"]},
    )):
        cached, stamp = history.load(session, pks, now, rates, start, end)
    periods = []
    daily = defaultdict(sc.Facts)
    forecast = defaultdict(sc.Facts)
    has_forecast = False
    for shop in targets:
        pk = int(shop["shop_pk"])
        number = sc.comparison_number(shop)
        days = cached.get(pk, {})
        if not stamp or not end or end >= today:
            days.update(sc.read_shop_days(
                session, shop, start=today if stamp else start, end=end,
                zone=reporting_timezone(session, shop_pk=pk), now=now, rates=rates,
            ))
        if number is not None:
            periods.append((number, pk, sc.ShopPeriod(
                pk, shop["shop_alias"] or shop["account_name"], window, {},
                sc.window_totals(days, start, end),
            )))
        if shop_pk is not None and shop_pk != pk:
            continue
        include = shop_pk is not None or number is not None
        has_forecast |= include
        for day, fact in days.items():
            if day is not None:
                daily[day].add(fact)
                if include:
                    forecast[day].add(fact)
    bounds, dates = _panel_range(start, end, daily)
    series = []
    for day in dates:
        fact = daily[day]
        series.append({
            "date": day, "gmv": _money(fact.gmv) if not fact.missing_sales else None,
            "order_count": fact.orders, "ad_spend": _money(fact.ads), "net_profit": _money(fact.net_profit),
            "forecast_profit": _money(forecast[day].forecast_profit) if has_forecast else None,
            "forecast_quality": forecast[day].forecast.quality(),
        })
    return {
        "range": bounds, "series": series, "history_at": stamp, "calculated_at": now,
        "comparison": sc.matrix([p for _, _, p in sorted(periods)], include_days=False),
        "forecast_quality": sc.window_totals(forecast, start, end).forecast.quality(),
        "sources": source_status(session, shop_pk, now, start, end),
        "empty": not any(f.orders or f.ads or f.forecast.quality()["total_count"] for f in daily.values()),
    }


def _roi_panel(session, shops, shop_pk, start, end, now, rates):
    pks = [int(s["shop_pk"]) for s in shops if shop_pk is None or s["shop_pk"] == shop_pk]
    agg = None
    if pks and _preagg_table_ready(session):
        agg = _preagg_facts(session, shop_pks=pks, start_date=start, end_date=end, now=now,
                             usd_cny=rates[0], vnd_per_cny=rates[1], include_previous=False)
    if agg and session.scalar(text("""
        SELECT EXISTS (
            SELECT 1 FROM plugin.ad_daily a
            JOIN commerce.shops s ON s.shop_id = a.seller_id
            LEFT JOIN analytics.bi_shop_daily d ON d.shop_pk = s.id AND d.report_day = a.day
            WHERE s.id = ANY(CAST(:pks AS bigint[])) AND a.endpoint = :endpoint
              AND (CAST(:start AS date) IS NULL OR a.day BETWEEN CAST(:start AS date) AND CAST(:end AS date))
              AND (d.calculated_at IS NULL OR a.updated_at > d.calculated_at)
        )
    """), {"pks": pks, "endpoint": _AD_DAILY_ENDPOINT, "start": start, "end": end}):
        agg = None
    if agg:
        points = agg.roi_by_day
    elif pks:
        data = read_daily_profit_and_roi_in_snapshot(
            session, scope=ProfitScope(shop_pk=shop_pk, start_date=start, end_date=end),
            calculated_at=now,
        )
        points = {item.day: item for item in data.roi}
    else:
        points = {}
    bounds, dates = _panel_range(start, end, points)
    return {"range": bounds, "calculated_at": agg.calculated_at if agg else now,
                "data_source": "preagg" if agg else "engine",
                "series": [{"date": d, **_roi_payload(points.get(d))} for d in dates]}


def _panel(request, session, shop_pk, start, end, build):
    if (start is None) != (end is None) or (start and end and start > end):
        raise HTTPException(status_code=422, detail="invalid date range")
    try:
        with consistent_read_snapshot(session) as now:
            shops = _shop_rows(session, shop_pk=None, authorized=authorized_shop_clause("s"))
            if shop_pk is not None and not any(s["shop_pk"] == shop_pk for s in shops):
                raise HTTPException(status_code=404, detail="shop not found or not authorized")
            return build(session, shops, shop_pk, start, end, now, conversion_rates(session))
    except FxRateUnavailable:
        return _fx_error(request)
    except ReportingTimezoneUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/business")
def get_business(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    shop_pk: Annotated[int | None, Query(ge=1)] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
) -> Any:
    """Shop comparison and operating trend from shared daily facts."""
    return _panel(request, session, shop_pk, start_date, end_date, _business)


@router.get("/roi-daily")
def get_roi_daily(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    shop_pk: Annotated[int | None, Query(ge=1)] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
) -> Any:
    """Four daily ROI ratios for the selected window."""
    return _panel(request, session, shop_pk, start_date, end_date, _roi_panel)
