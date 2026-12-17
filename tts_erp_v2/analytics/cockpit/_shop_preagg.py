"""店铺日级预聚合表（analytics.bi_shop_daily）的目录就绪、窗口与事实读取。"""


from __future__ import annotations

import os
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics import bi_preagg
from tts_erp_v2.analytics.spu_profitability import (
    REPORTING_TIMEZONE,
    DailyRoi,
)

from ._metrics import _as_decimal, _roi_from_components, _Window, _window_facts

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
