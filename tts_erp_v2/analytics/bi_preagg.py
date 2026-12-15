"""经营驾驶舱日级预聚合作业（独立 systemd timer，不进 sync_worker 调度器）。

为什么走独立 timer（用户 2026-12-07 拍板）
--------------------------------------------
现有 APScheduler 的 default 执行槽只有 1 个 worker、11 个作业在抢，24 小时内
有 208 次调度被跳过。把每 10 分钟一次的预聚合塞进去只会让挤压更严重，所以本
作业不注册进 tts_erp_v2.sync_worker.registry，改由独立 systemd timer 触发：
scripts/systemd/tts-erp-bi-preagg.service 与 tts-erp-bi-preagg.timer，安装用
scripts/envsetup/install-bi-preagg.py。本模块不改调度器，也不改任何既有作业。

可被打断 / 可被跳过
--------------------
* 读阶段在只读 REPEATABLE READ 快照里完成（复用 consistent_read_snapshot），
  不写任何数据；读失败或进程被杀都不留痕迹。
* 写阶段是单个事务：按店删除窗口内旧行 + 插入重算行，最后一次 COMMIT。
  中途异常或被 SIGTERM/SIGKILL 时 PostgreSQL 回滚，指标表保持上一轮完整状态，
  不存在半成品数据。
* 并发/重入：进入前 pg_try_advisory_lock 抢锁，抢不到就记 skipped 并以 exit 0
  正常结束（不是错误）；systemd 也不会在服务仍运行时重复拉起它。
* 幂等：每轮按窗口全量重算，不依赖上一轮状态；整轮被跳过（停机、部署）时，
  下一轮按同一窗口补齐。

三张表，一次事务
----------------
每个店铺窗口在**同一个写事务**里写三张表：

* ``analytics.bi_shop_daily``：店铺日级指标（阶段一）。
* ``analytics.bi_spu_daily``：SPU 日级**可加事实**（阶段二 PR2b）。按**宽集合
  （大盘）**落库——窗口 totals 是宽集合求和，按在售集合落库会漏掉仍有订单的
  非在售 SPU。只存有事实的 (店, SPU, 天)，不做零填充。
* ``analytics.bi_scope_daily``：scope 级日级全局去重计数。**窗口内每店每天
  一行（零填充）**，它同时是两张新表的覆盖度标记。

行语义：窗口内每天一行（零填充）
--------------------------------
每个授权店铺在窗口内的**每一天**都写一行，没有业务数据的日期写零值并把
``has_activity`` 置 false。这样「某店某天没有行」只可能表示这一段还没被作业
覆盖，读侧（tts_erp_v2.analytics.cockpit）据此判断回退现算，而不会把没算过
的日子静默当成 0。``has_activity`` 记录当天是否真的有已付款订单 / 产品级广告
/ 引擎逐日净利，读侧用它推导「不传日期 = 全部历史」的有效起止日。

口径
----
* 净利与按天 ROI 的唯一 owner 仍是 analytics.spu_profitability：逐日净利与
  ROI 的分子分母走公共接口 read_daily_profit_and_roi_in_snapshot（同一次取数、
  同一套公式），本模块不写第二套公式。
* 四个按天 ROI 落库的是**分子分母分量**，不是比值：比值不能跨店相加，读侧
  必须先对分量求和再相除。分量全为 0 时读侧按引擎的无解条件产出 null，写入侧
  不塞 0 伪造有解。
* GMV / 订单数 / 广告花费的取数语义与 tts_erp_v2.analytics.cockpit 一致：
  已付款订单、quantity * unit_price、产品级广告端点的 mixed_real_cost；
  日界统一按越南时间，广告 day 与驾驶舱一样作为报表日期标签使用。
* 只物化驾驶舱可见的授权店铺（复用 authorized_shop_clause）。
* 读侧只读本表的 series / shops / previous；窗口覆盖不全或快照过旧时回退现算。

旧版本日修复
------------
版本升级后，旧口径的行可能落在滚动窗口之外，**没有任何其他路径能合规地清掉
它们**（窗口到不了那一天）。作业因此在读阶段找出**版本不符的那些 (店, 天)**，
单独重算并重写三张表里对应的那一天：单轮有上限（STALE_REPAIR_MAX_PAIRS），
重算后版本变当前值，下一轮不再命中，因此幂等。

失败信息
--------
失败时 journal 事件除 event / status / error 外，还带脱敏后的 message 与
traceback，以及失败时的阶段、店铺与窗口：连接串（任何 scheme://... 形式）、
SQLAlchemy 的参数回显与凭据都不进 journal。
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import traceback
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import (
    DailyProfitAndRoi,
    ProfitScope,
    ReportingTimezoneUnavailable,
    ShopDailyScopeCounts,
    SpuDailyFacts,
    consistent_read_snapshot,
    conversion_rates,
    read_daily_profit_and_roi_in_snapshot,
    read_shop_daily_scope_counts_in_snapshot,
    read_spu_daily_facts_in_snapshot,
    reporting_timezone,
)
from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.constants import FINANCE_NEXT_READ, PAID_SALES_ORDER_STATUSES

log = logging.getLogger("tts_erp_v2.analytics.bi_preagg")

#: 指标表（alembic 0101_bi_shop_daily）。
TABLE = "analytics.bi_shop_daily"
#: SPU 日级事实表（alembic 0104_bi_spu_daily）。
SPU_TABLE = "analytics.bi_spu_daily"
#: scope 级日级计数表（alembic 0104_bi_spu_daily）。
SCOPE_TABLE = "analytics.bi_scope_daily"
#: 口径版本；读侧据此判断快照是否可用。
CALCULATION_VERSION = "bi-next-v1" if FINANCE_NEXT_READ else "bi-preagg-v3-vietnam"
#: SPU / scope 日级预聚合的口径版本；读侧据此判断快照是否可用。
#: 与店铺日级的 CALCULATION_VERSION 分开：两张表的版本互不牵连。
SPU_CALCULATION_VERSION = "spu-next-v1" if FINANCE_NEXT_READ else "bi-spu-preagg-v2-vietnam"
#: 单轮旧版本日修复的上限（(店, 天) 对）。有界，避免每 10 分钟重算全历史。
STALE_REPAIR_MAX_PAIRS = 64
#: 重算窗口（天，含今天）。方案决策：30 天。
DEFAULT_WINDOW_DAYS = 30
#: 一次性回填允许的最大窗口（10 年）。回填只跑一次，之后由 30 天滚动窗口维护。
MAX_WINDOW_DAYS = 3660
#: 本作业的 advisory lock key（固定 bigint），只用于互斥。
LOCK_KEY = 2026120701
#: 与驾驶舱一致的产品级广告端点。
_AD_DAILY_ENDPOINT = "/oec_ads/shopping/v1/oec/stat/post_product_list"

_SHOPS_SQL = """
SELECT s.id AS shop_pk, s.shop_id, s.platform
FROM commerce.shops s
WHERE {authorized}
ORDER BY s.id
"""

# 与 cockpit._ORDERS_SQL 同语义；不需要授权 join（店铺已在 _SHOPS_SQL 过滤）。
# 一次查询覆盖同一时区的一组店铺：分组粒度是 (shop_pk, report_day)，与单店查询
# 的 (report_day) 分组在单个店铺上完全等价。
_ORDERS_SQL = """
WITH paid_orders AS (
    SELECT so.id AS order_pk,
           so.shop_pk,
           (coalesce(so.order_time, so.paid_at) AT TIME ZONE :tz)::date AS report_day
    FROM commerce.sales_orders so
    WHERE so.shop_pk = ANY(CAST(:shop_pks AS bigint[]))
      AND so.status = ANY(CAST(:paid_statuses AS text[]))
      AND coalesce(so.order_time, so.paid_at) >= CAST(:ws AS timestamptz)
      AND coalesce(so.order_time, so.paid_at) < CAST(:we AS timestamptz)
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
ORDER BY paid.shop_pk, paid.report_day
"""

# 与 cockpit._AD_SQL 同语义；广告 day 不做时区换算。
# 一次查询覆盖同一时区的一组店铺：分组粒度是 (seller_id, day)，与单店查询的
# (day) 分组在单个 seller 上完全等价。
_AD_SQL = """
SELECT d.seller_id,
       d.day AS report_day,
       coalesce(sum(d.mixed_real_cost), 0) AS spend_usd
FROM plugin.ad_daily d
WHERE d.seller_id = ANY(CAST(:seller_ids AS text[]))
  AND d.endpoint = :endpoint
  AND d.day >= CAST(:ad_start AS date)
  AND d.day < CAST(:ad_end AS date)
GROUP BY d.seller_id, d.day
ORDER BY d.seller_id, d.day
"""

_DELETE_SQL = (
    f"DELETE FROM {TABLE} "
    "WHERE shop_pk = :shop_pk AND report_day >= :start AND report_day <= :end"
)

_INSERT_SQL = f"""
INSERT INTO {TABLE} (
    shop_pk, report_day, gmv_vnd, order_count, ad_spend_usd, net_profit_cny,
    usd_cny, vnd_per_cny, has_activity, calculation_version, calculated_at,
    roi_nc_prime_cny, roi_spend_cny, roi_cogs_kept_cny, roi_ad_gmv_cny,
    roi_ad_max_spend_cny
) VALUES (
    :shop_pk, :report_day, :gmv_vnd, :order_count, :ad_spend_usd, :net_profit_cny,
    :usd_cny, :vnd_per_cny, :has_activity, :calculation_version, :calculated_at,
    :roi_nc_prime_cny, :roi_spend_cny, :roi_cogs_kept_cny, :roi_ad_gmv_cny,
    :roi_ad_max_spend_cny
)
"""

# SPU 日级事实的可加列（alembic 0104_bi_spu_daily）。列名与 SpuDailyFacts 的
# 字段一一对应，读侧按同一组列名做 GROUP BY spu_pk 的服务端聚合。
_SPU_FACT_COLUMNS = (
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
    "has_ad_facts",
    "has_sales_facts",
    "has_row_status_facts",
    "has_refund_facts",
)

# scope 级日级计数的列（alembic 0104_bi_scope_daily）。has_activity 记录当天
# 是否真的有业务事实，读侧用它推导「不传日期 = 全部历史」的有效起止日。
_SCOPE_FACT_COLUMNS = (
    "order_count",
    "cancelled_order_count",
    "domestic_cancelled_order_count",
    "overseas_cancelled_order_count",
    "refund_order_count",
    "current_strict_full_loss_order_count",
    "gmv_vnd",
    "has_activity",
)

_SPU_INSERT_SQL = (
    f"INSERT INTO {SPU_TABLE} (shop_pk, spu_pk, report_day, "
    + ", ".join(_SPU_FACT_COLUMNS)
    + ", calculation_version, calculated_at) VALUES ("
    + ":shop_pk, :spu_pk, :report_day"
    + ", " + ", ".join(f":{column}" for column in _SPU_FACT_COLUMNS)
    + ", :calculation_version, :calculated_at)"
)

_SCOPE_INSERT_SQL = (
    f"INSERT INTO {SCOPE_TABLE} (shop_pk, report_day, "
    + ", ".join(_SCOPE_FACT_COLUMNS)
    + ", calculation_version, calculated_at) VALUES ("
    + ":shop_pk, :report_day"
    + ", " + ", ".join(f":{column}" for column in _SCOPE_FACT_COLUMNS)
    + ", :calculation_version, :calculated_at)"
)

_SPU_DELETE_SQL = (
    f"DELETE FROM {SPU_TABLE} "
    "WHERE shop_pk = :shop_pk AND report_day >= :start AND report_day <= :end"
)

_SCOPE_DELETE_SQL = (
    f"DELETE FROM {SCOPE_TABLE} "
    "WHERE shop_pk = :shop_pk AND report_day >= :start AND report_day <= :end"
)

# 旧版本日修复：只找版本不符的 (店, 天)，单轮有上限。
_STALE_DAYS_SQL = """
SELECT DISTINCT shop_pk, report_day
FROM {table}
WHERE calculation_version <> :version
ORDER BY report_day, shop_pk
LIMIT :limit
"""

_DAY_DELETE_SQL = (
    "DELETE FROM {table} WHERE shop_pk = :shop_pk AND report_day = :report_day"
)


@dataclass(frozen=True, slots=True)
class ShopDayRow:
    """One shop x local-day metric row."""

    shop_pk: int
    report_day: date
    gmv_vnd: Decimal
    order_count: int
    ad_spend_usd: Decimal
    net_profit_cny: Decimal
    has_activity: bool
    # The four daily ROI ratios are quotients of these components, so the
    # components are stored instead of the ratios: a reader that sums them
    # across shops and divides afterwards gets the same ratio the engine
    # would compute for that shop set on that day.
    roi_nc_prime_cny: Decimal
    roi_spend_cny: Decimal
    roi_cogs_kept_cny: Decimal
    roi_ad_gmv_cny: Decimal
    roi_ad_max_spend_cny: Decimal


@dataclass(frozen=True, slots=True)
class ScopeDayRow:
    """One (shop, day) slice of the scope-level counts plus its activity flag."""

    shop_pk: int
    report_day: date
    order_count: int
    cancelled_order_count: int
    domestic_cancelled_order_count: int
    overseas_cancelled_order_count: int
    refund_order_count: int
    current_strict_full_loss_order_count: int
    gmv_vnd: Decimal
    has_activity: bool


@dataclass(frozen=True, slots=True)
class ShopWindow:
    """One shop window; the write phase replaces exactly this range."""

    shop_pk: int
    start: date
    end: date
    rows: tuple[ShopDayRow, ...]
    # SPU 日级事实：宽集合（大盘）口径，只存有事实的 (店, SPU, 天)。
    spu_rows: tuple[SpuDailyFacts, ...] = ()
    # scope 级日级计数：窗口内每店每天一行（零填充）。
    scope_rows: tuple[ScopeDayRow, ...] = ()


@dataclass(frozen=True, slots=True)
class StaleDayRewrite:
    """One (shop, day) whose stored rows carry an out-of-date version.

    The rolling window never reaches these days, so no other path could
    ever recompute them; the job repairs them explicitly and boundedly.
    """

    shop_pk: int
    report_day: date
    shop_rows: tuple[ShopDayRow, ...]
    spu_rows: tuple[SpuDailyFacts, ...]
    scope_rows: tuple[ScopeDayRow, ...]


@dataclass(frozen=True, slots=True)
class PreaggPlan:
    """Everything the read phase produced, ready for one write transaction."""

    calculated_at: datetime
    usd_cny: Decimal
    vnd_per_cny: Decimal
    windows: tuple[ShopWindow, ...]
    skipped_shops: tuple[int, ...]
    stale_rewrites: tuple[StaleDayRewrite, ...] = ()
    # 本部署实际存在的指标表；迁移与新代码之间存在部署期，只写已存在的表。
    tables: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class PreaggResult:
    """Outcome of one run; skipped is a normal, non-error state."""

    skipped: bool
    shops: int
    rows: int
    skipped_shops: tuple[int, ...]
    calculated_at: datetime | None = None
    # 本轮重算掉的旧版本 (店, 天) 对数。
    stale_days: int = 0


@dataclass(slots=True)
class _JobContext:
    """Where the job was when it failed, so the journal can point at it.

    The failure output carries this context: the stage says which phase ran
    (lock / read / write / stale repair) and the shop and window say which
    unit of work was in flight.
    """

    stage: str = "start"
    shop_pk: int | None = None
    start: date | None = None
    end: date | None = None


#: 连接串（任何 scheme://... 形式）与凭据不进 journal。
_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s'\"<>]+")
#: SQLAlchemy 的参数回显整体丢弃：参数里可能有凭据。
_PARAMS_RE = re.compile(r"\[parameters:[^\]]*\]")
#: 形如 password=... / token: ... 的键值对。
#: 值必须整段吃掉，否则凭据会残留在 journal 里。三种形态都要覆盖：引号成对的
#: 值（值里可能有空格）、带认证方案的值（Authorization: Bearer <token>）、
#: 以及不含空白的裸值。键后面的引号（JSON 形状的 "password": "..."）也一并吃掉。
_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|authorization)\b"
    r"['\"]?\s*[:=]\s*"
    r"(?:"
    r'"[^"]*"'                             # 双引号值（可能有空格）
    r"|'[^']*'"                             # 单引号值（可能有空格）
    r"|(?:bearer|basic|digest|token)\s+\S+"  # 认证方案 + 空格 + 凭据
    r"|\S+"                                   # 裸值（不含空白）
    r")"
)
#: 单条 journal 事件的 traceback 长度上限。
_MAX_TRACEBACK_CHARS = 4000
#: 单条 journal 事件的异常消息长度上限。
_MAX_MESSAGE_CHARS = 1000


def _sanitize(value: str) -> str:
    """Strip connection strings and credentials out of a journal message."""
    text = _URL_RE.sub("<redacted-url>", value)
    text = _PARAMS_RE.sub("[parameters redacted]", text)
    text = _SECRET_RE.sub(lambda m: f"{m.group(1)}=<redacted>", text)
    return text


def _format_traceback(error: BaseException) -> str:
    """The traceback of one failure, sanitized and length-capped."""
    rendered = "".join(
        traceback.format_exception(type(error), error, error.__traceback__)
    )
    return _sanitize(rendered)[:_MAX_TRACEBACK_CHARS]


def window(today: date, days: int) -> tuple[date, date]:
    """Inclusive local-date window of days days ending today."""
    if days < 1:
        raise ValueError("days must be >= 1")
    return today - timedelta(days=days - 1), today


def _zone_name(zone: Any) -> str:
    return zone.key if isinstance(zone, ZoneInfo) else str(zone)


@dataclass(frozen=True, slots=True)
class _ResolvedShop:
    """一个店铺的上报窗口与取数参数。"""

    shop_pk: int
    seller_id: str
    platform: str
    zone: Any
    start: date
    end: date


@dataclass(slots=True)
class _ShopFacts:
    """一个店铺的订单与广告事实（按本地日）。"""

    gmv: dict[date, Decimal] = field(default_factory=dict)
    order_count: dict[date, int] = field(default_factory=dict)
    spend_usd: dict[date, Decimal] = field(default_factory=dict)


def _shop_facts(
    session: Session, shops: Sequence[_ResolvedShop]
) -> dict[int, _ShopFacts]:
    """取订单与广告事实：同一上报表时区的店铺合并成一条 SQL。

    同一时区的店铺共享时区与窗口，所以它们的订单查询（同一个 :tz、同一对时间
    边界）与广告查询（同一个日期区间）可以各用一条 SQL 取完，再按店铺拆开。
    拆开后的每个店铺分组与它单独查询时的分组逐行相同：订单按 (shop_pk, report_day)
    分组，广告按 (seller_id, day) 分组，两者的分组粒度都比窗口边界细。
    """
    facts = {item.shop_pk: _ShopFacts() for item in shops}
    groups: dict[str, list[_ResolvedShop]] = {}
    for item in shops:
        groups.setdefault(_zone_name(item.zone), []).append(item)
    for group in groups.values():
        first = group[0]
        zone = first.zone
        start = first.start
        end = first.end
        for row in session.execute(
            text(_ORDERS_SQL),
            {
                "shop_pks": [item.shop_pk for item in group],
                "tz": _zone_name(zone),
                "paid_statuses": sorted(PAID_SALES_ORDER_STATUSES),
                "ws": datetime.combine(start, datetime.min.time(), tzinfo=zone)
                .astimezone(UTC),
                "we": datetime.combine(
                    end + timedelta(days=1), datetime.min.time(), tzinfo=zone
                ).astimezone(UTC),
            },
        ).mappings():
            shop_facts = facts[row["shop_pk"]]
            day = row["report_day"]
            shop_facts.gmv[day] = Decimal(row["gmv_vnd"] or 0)
            shop_facts.order_count[day] = int(row["order_count"] or 0)
        # 只有 tiktok 店铺有产品级广告；seller_id 在 tiktok 店铺之间唯一。
        seller_to_shop = {
            item.seller_id: item.shop_pk
            for item in group
            if item.platform == "tiktok"
        }
        if not seller_to_shop:
            continue
        for row in session.execute(
            text(_AD_SQL),
            {
                "seller_ids": sorted(seller_to_shop),
                "endpoint": _AD_DAILY_ENDPOINT,
                "ad_start": start,
                "ad_end": end + timedelta(days=1),
            },
        ).mappings():
            shop_pk = seller_to_shop.get(row["seller_id"])
            if shop_pk is None:
                continue
            facts[shop_pk].spend_usd[row["report_day"]] = Decimal(
                row["spend_usd"] or 0
            )
    return facts


def _build_shop_rows(
    *,
    shop_pk: int,
    start: date,
    end: date,
    daily: DailyProfitAndRoi,
    facts: _ShopFacts,
) -> tuple[ShopDayRow, ...]:
    """把引擎日读与事实行合成窗口内的零填充日行。"""
    profit = {item.day: item.net_profit_cny for item in daily.net_profit}
    nc_prime = {item.day: item.nc_prime_cny for item in daily.components}
    roi_spend = {item.day: item.spend_cny for item in daily.components}
    roi_cogs_kept = {item.day: item.cogs_kept_cny for item in daily.components}
    roi_ad_gmv = {item.day: item.ad_gmv_cny for item in daily.components}
    roi_ad_max_spend = {item.day: item.ad_max_spend_cny for item in daily.components}
    gmv = facts.gmv
    count = facts.order_count
    spend = facts.spend_usd
    active = set(gmv) | set(count) | set(spend) | set(profit)
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    return tuple(
        ShopDayRow(
            shop_pk=shop_pk,
            report_day=day,
            gmv_vnd=gmv.get(day, Decimal(0)),
            order_count=count.get(day, 0),
            ad_spend_usd=spend.get(day, Decimal(0)),
            net_profit_cny=profit.get(day, Decimal(0)),
            has_activity=day in active,
            roi_nc_prime_cny=nc_prime.get(day, Decimal(0)),
            roi_spend_cny=roi_spend.get(day, Decimal(0)),
            roi_cogs_kept_cny=roi_cogs_kept.get(day, Decimal(0)),
            roi_ad_gmv_cny=roi_ad_gmv.get(day, Decimal(0)),
            roi_ad_max_spend_cny=roi_ad_max_spend.get(day, Decimal(0)),
        )
        for day in days
    )


def _build_scope_rows(
    *,
    shop_pk: int,
    start: date,
    end: date,
    counts: Sequence[ShopDailyScopeCounts],
    facts: Sequence[SpuDailyFacts],
) -> tuple[ScopeDayRow, ...]:
    """把 scope 计数与广告事实合成窗口内每店每天一行的零填充行。

    计数来自 scope 级全局去重事实（一个订单跨多个 SPU 只算一次），广告事实
    来自同一批 SPU 日级事实；任一非零就是「这天有业务」。
    """
    by_day = {row.report_day: row for row in counts}
    ad_days = {
        row.report_day
        for row in facts
        if row.shop_pk == shop_pk and row.has_ad_facts
    }
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    rows: list[ScopeDayRow] = []
    for day in days:
        count = by_day.get(day)
        order_count = count.order_count if count else 0
        cancelled = count.cancelled_order_count if count else 0
        domestic = count.domestic_cancelled_order_count if count else 0
        overseas = count.overseas_cancelled_order_count if count else 0
        refund = count.refund_order_count if count else 0
        full_loss = count.current_strict_full_loss_order_count if count else 0
        gmv = count.gmv_vnd if count else Decimal(0)
        has_activity = (
            order_count != 0
            or cancelled != 0
            or domestic != 0
            or overseas != 0
            or refund != 0
            or full_loss != 0
            or gmv != 0
            or day in ad_days
        )
        rows.append(
            ScopeDayRow(
                shop_pk=shop_pk,
                report_day=day,
                order_count=order_count,
                cancelled_order_count=cancelled,
                domestic_cancelled_order_count=domestic,
                overseas_cancelled_order_count=overseas,
                refund_order_count=refund,
                current_strict_full_loss_order_count=full_loss,
                gmv_vnd=gmv,
                has_activity=has_activity,
            )
        )
    return tuple(rows)


def _shop_spu_scope_rows(
    session: Session,
    *,
    shop_pk: int,
    start: date,
    end: date,
    calculated_at: datetime,
) -> tuple[tuple[SpuDailyFacts, ...], tuple[ScopeDayRow, ...]]:
    """Read one shop's SPU daily facts and scope counts in the read snapshot.

    SPU 日级事实按**宽集合（大盘）**读：窗口 totals 是宽集合求和，若按在售集合
    落库，非在售但仍有订单的 SPU 就会从 totals 里漏掉。
    """
    scope = ProfitScope(shop_pk=shop_pk, start_date=start, end_date=end)
    facts = read_spu_daily_facts_in_snapshot(
        session,
        scope=scope,
        calculated_at=calculated_at,
        wide=True,
    )
    counts = read_shop_daily_scope_counts_in_snapshot(
        session, scope=scope, calculated_at=calculated_at
    )
    return facts, _build_scope_rows(
        shop_pk=shop_pk,
        start=start,
        end=end,
        counts=counts,
        facts=facts,
    )


def _shop_day_rows(
    session: Session,
    *,
    shop_pk: int,
    seller_id: str,
    platform: str,
    zone: Any,
    start: date,
    end: date,
    calculated_at: datetime,
) -> tuple[ShopDayRow, ...]:
    """Recompute one shop day rows inside the caller read snapshot."""
    # One engine daily read serves both the daily net profit and the daily
    # ROI components: the facts query runs once, not twice.
    daily = read_daily_profit_and_roi_in_snapshot(
        session,
        scope=ProfitScope(shop_pk=shop_pk, start_date=start, end_date=end),
        calculated_at=calculated_at,
    )
    facts = _shop_facts(
        session,
        [
            _ResolvedShop(
                shop_pk=shop_pk,
                seller_id=seller_id,
                platform=platform,
                zone=zone,
                start=start,
                end=end,
            )
        ],
    )[shop_pk]
    return _build_shop_rows(
        shop_pk=shop_pk, start=start, end=end, daily=daily, facts=facts
    )


def _read_plan(
    session: Session,
    *,
    days: int,
    now: datetime,
    context: _JobContext | None = None,
) -> PreaggPlan:
    """Read every authorized shop window in one read-only snapshot."""
    ctx = context if context is not None else _JobContext()
    ctx.stage = "read"
    with consistent_read_snapshot(session) as calculated_at:
        usd_cny, vnd_per_cny = conversion_rates(session)
        tables = _available_tables(session)
        if tables != frozenset(_JOB_TABLES):
            log.warning(
                "bi pre-aggregation missing metric tables; writing only %s",
                sorted(tables),
            )
        shops = (
            session.execute(
                text(_SHOPS_SQL.format(authorized=authorized_shop_clause("s")))
            )
            .mappings()
            .all()
        )
        resolved: list[_ResolvedShop] = []
        skipped: list[int] = []
        for shop in shops:
            shop_pk = int(shop["shop_pk"])
            try:
                zone = reporting_timezone(session, shop_pk=shop_pk)
            except ReportingTimezoneUnavailable:
                # 保留该店上一轮的完整行；本轮不写它，下一轮重试。
                log.warning("bi pre-aggregation skipped shop_pk=%s", shop_pk)
                skipped.append(shop_pk)
                continue
            start, end = window(now.astimezone(zone).date(), days)
            resolved.append(
                _ResolvedShop(
                    shop_pk=shop_pk,
                    seller_id=str(shop["shop_id"]),
                    platform=str(shop["platform"]),
                    zone=zone,
                    start=start,
                    end=end,
                )
            )
        # 订单与广告事实按时区分组合并取数：原来每店两条 SQL，现在每个时区两条。
        facts = _shop_facts(session, resolved)
        windows: list[ShopWindow] = []
        for item in resolved:
            # One engine daily read serves both the daily net profit and the
            # daily ROI components: the facts query runs once, not twice.
            daily = read_daily_profit_and_roi_in_snapshot(
                session,
                scope=ProfitScope(
                    shop_pk=item.shop_pk, start_date=item.start, end_date=item.end
                ),
                calculated_at=calculated_at,
            )
            ctx.shop_pk = item.shop_pk
            ctx.start = item.start
            ctx.end = item.end
            spu_rows, scope_rows = _shop_spu_scope_rows(
                session,
                shop_pk=item.shop_pk,
                start=item.start,
                end=item.end,
                calculated_at=calculated_at,
            )
            windows.append(
                ShopWindow(
                    shop_pk=item.shop_pk,
                    start=item.start,
                    end=item.end,
                    rows=_build_shop_rows(
                        shop_pk=item.shop_pk,
                        start=item.start,
                        end=item.end,
                        daily=daily,
                        facts=facts[item.shop_pk],
                    ),
                    spu_rows=spu_rows,
                    scope_rows=scope_rows,
                )
            )
        # 旧版本日修复：版本不符的那些天单独重算（有界、幂等）。
        stale_rewrites = _stale_rewrites(
            session,
            stale_days=_stale_days(session, tables=tables),
            shops={item.shop_pk: item for item in resolved},
            calculated_at=calculated_at,
            context=ctx,
        )
    # 结束只读事务，写阶段才能开自己的读写事务。
    session.rollback()
    return PreaggPlan(
        calculated_at=calculated_at,
        usd_cny=usd_cny,
        vnd_per_cny=vnd_per_cny,
        windows=tuple(windows),
        skipped_shops=tuple(skipped),
        stale_rewrites=stale_rewrites,
        tables=tables,
    )


#: 作业写的三张表。
_JOB_TABLES = (TABLE, SPU_TABLE, SCOPE_TABLE)


def _available_tables(session: Session) -> frozenset[str]:
    """The metric tables this deployment actually has.

    The migration runs before the new code starts, but the systemd timer is
    independent: a run that fires in between must keep the rolling window
    alive instead of crashing the whole job.
    """
    rows = session.execute(
        text(
            "SELECT name FROM (VALUES (:a), (:b), (:c)) AS t(name) "
            "WHERE to_regclass(name) IS NOT NULL"
        ),
        {"a": TABLE, "b": SPU_TABLE, "c": SCOPE_TABLE},
    ).mappings()
    return frozenset(str(row["name"]) for row in rows)


def _stale_days(session: Session, *, tables: frozenset[str]) -> list[tuple[int, date]]:
    """The (shop, day) pairs whose stored rows carry an out-of-date version.

    The rolling window never reaches these days, so no other path could ever
    recompute them; the job repairs them explicitly and boundedly.
    """
    versions = {
        TABLE: CALCULATION_VERSION,
        SPU_TABLE: SPU_CALCULATION_VERSION,
        SCOPE_TABLE: SPU_CALCULATION_VERSION,
    }
    found: dict[tuple[int, date], None] = {}
    for table in tables:
        rows = session.execute(
            text(_STALE_DAYS_SQL.format(table=table)),
            {"version": versions[table], "limit": STALE_REPAIR_MAX_PAIRS},
        ).mappings()
        for row in rows:
            found[(int(row["shop_pk"]), row["report_day"])] = None
    return sorted(found, key=lambda pair: (pair[1], pair[0]))[:STALE_REPAIR_MAX_PAIRS]


def _stale_rewrites(
    session: Session,
    *,
    stale_days: Sequence[tuple[int, date]],
    shops: Mapping[int, _ResolvedShop],
    calculated_at: datetime,
    context: _JobContext | None = None,
) -> tuple[StaleDayRewrite, ...]:
    """Recompute the out-of-date days, one (shop, day) at a time.

    Each day is recomputed on its own window, so the cost is one day of
    facts per stale day and the rolling window is never widened.
    """
    ctx = context if context is not None else _JobContext()
    ctx.stage = "stale-repair"
    rewrites: list[StaleDayRewrite] = []
    for shop_pk, day in stale_days:
        resolved = shops.get(shop_pk)
        if resolved is None:
            # 店铺不在本轮授权集合里：不动它的历史行，留给下一轮。
            log.warning(
                "bi pre-aggregation stale day skipped: shop_pk=%s is not authorized",
                shop_pk,
            )
            continue
        ctx.shop_pk = shop_pk
        ctx.start = day
        ctx.end = day
        shop_rows = _shop_day_rows(
            session,
            shop_pk=shop_pk,
            seller_id=resolved.seller_id,
            platform=resolved.platform,
            zone=resolved.zone,
            start=day,
            end=day,
            calculated_at=calculated_at,
        )
        spu_rows, scope_rows = _shop_spu_scope_rows(
            session,
            shop_pk=shop_pk,
            start=day,
            end=day,
            calculated_at=calculated_at,
        )
        rewrites.append(
            StaleDayRewrite(
                shop_pk=shop_pk,
                report_day=day,
                shop_rows=shop_rows,
                spu_rows=spu_rows,
                scope_rows=scope_rows,
            )
        )
    return tuple(rewrites)


def _delete_window(session: Session, shop_window: ShopWindow) -> None:
    session.execute(
        text(_DELETE_SQL),
        {
            "shop_pk": shop_window.shop_pk,
            "start": shop_window.start,
            "end": shop_window.end,
        },
    )


def _insert_rows(
    session: Session, rows: Sequence[ShopDayRow], *, plan: PreaggPlan
) -> None:
    if not rows:
        return
    session.execute(
        text(_INSERT_SQL),
        [
            {
                "shop_pk": row.shop_pk,
                "report_day": row.report_day,
                "gmv_vnd": row.gmv_vnd,
                "order_count": row.order_count,
                "ad_spend_usd": row.ad_spend_usd,
                "net_profit_cny": row.net_profit_cny,
                "usd_cny": plan.usd_cny,
                "vnd_per_cny": plan.vnd_per_cny,
                "has_activity": row.has_activity,
                "calculation_version": CALCULATION_VERSION,
                "calculated_at": plan.calculated_at,
                "roi_nc_prime_cny": row.roi_nc_prime_cny,
                "roi_spend_cny": row.roi_spend_cny,
                "roi_cogs_kept_cny": row.roi_cogs_kept_cny,
                "roi_ad_gmv_cny": row.roi_ad_gmv_cny,
                "roi_ad_max_spend_cny": row.roi_ad_max_spend_cny,
            }
            for row in rows
        ],
    )


def _insert_spu_rows(
    session: Session, rows: Sequence[SpuDailyFacts], *, plan: PreaggPlan
) -> None:
    if not rows:
        return
    session.execute(
        text(_SPU_INSERT_SQL),
        [
            {
                **{
                    column: getattr(row, column)
                    for column in _SPU_FACT_COLUMNS
                },
                "shop_pk": row.shop_pk,
                "spu_pk": row.spu_pk,
                "report_day": row.report_day,
                "calculation_version": SPU_CALCULATION_VERSION,
                "calculated_at": plan.calculated_at,
            }
            for row in rows
        ],
    )


def _insert_scope_rows(
    session: Session, rows: Sequence[ScopeDayRow], *, plan: PreaggPlan
) -> None:
    if not rows:
        return
    session.execute(
        text(_SCOPE_INSERT_SQL),
        [
            {
                **{
                    column: getattr(row, column)
                    for column in _SCOPE_FACT_COLUMNS
                },
                "shop_pk": row.shop_pk,
                "report_day": row.report_day,
                "calculation_version": SPU_CALCULATION_VERSION,
                "calculated_at": plan.calculated_at,
            }
            for row in rows
        ],
    )


def _delete_spu_window(session: Session, shop_window: ShopWindow) -> None:
    session.execute(
        text(_SPU_DELETE_SQL),
        {
            "shop_pk": shop_window.shop_pk,
            "start": shop_window.start,
            "end": shop_window.end,
        },
    )


def _delete_scope_window(session: Session, shop_window: ShopWindow) -> None:
    session.execute(
        text(_SCOPE_DELETE_SQL),
        {
            "shop_pk": shop_window.shop_pk,
            "start": shop_window.start,
            "end": shop_window.end,
        },
    )


def _rewrite_stale_day(
    session: Session, rewrite: StaleDayRewrite, *, plan: PreaggPlan
) -> None:
    """Replace one out-of-date day in every table the job owns."""
    for table in plan.tables:
        session.execute(
            text(_DAY_DELETE_SQL.format(table=table)),
            {
                "shop_pk": rewrite.shop_pk,
                "report_day": rewrite.report_day,
            },
        )
    # 插入的守卫必须与上面的删除同形：表不存在时既不删也不插，否则会往一张
    # 缺失的表里写（部署期迁移与新代码并存的窗口）。
    if TABLE in plan.tables:
        _insert_rows(session, rewrite.shop_rows, plan=plan)
    if SPU_TABLE in plan.tables:
        _insert_spu_rows(session, rewrite.spu_rows, plan=plan)
    if SCOPE_TABLE in plan.tables:
        _insert_scope_rows(session, rewrite.scope_rows, plan=plan)


def _write_plan(
    session: Session, plan: PreaggPlan, *, context: _JobContext | None = None
) -> int:
    """Replace every processed shop window in ONE transaction."""
    ctx = context if context is not None else _JobContext()
    ctx.stage = "write"
    written = 0
    with session.begin():
        for shop_window in plan.windows:
            ctx.shop_pk = shop_window.shop_pk
            ctx.start = shop_window.start
            ctx.end = shop_window.end
            _delete_window(session, shop_window)
            if SPU_TABLE in plan.tables:
                _delete_spu_window(session, shop_window)
            if SCOPE_TABLE in plan.tables:
                _delete_scope_window(session, shop_window)
            _insert_rows(session, shop_window.rows, plan=plan)
            if SPU_TABLE in plan.tables:
                _insert_spu_rows(session, shop_window.spu_rows, plan=plan)
            if SCOPE_TABLE in plan.tables:
                _insert_scope_rows(session, shop_window.scope_rows, plan=plan)
            written += len(shop_window.rows)
        # 旧版本日修复：窗口到不了的那些天，只有这里能合规地重算掉。
        for rewrite in plan.stale_rewrites:
            _rewrite_stale_day(session, rewrite, plan=plan)
    return written


def _lock_connection(session: Session) -> tuple[Connection, bool]:
    """One connection dedicated to the advisory lock.

    会话级 advisory lock 只属于拿锁的那条连接，而一次 run 里 session 自己的连接并不
    稳定：consistent_read_snapshot 要开只读 repeatable-read 事务，_write_plan 要开
    读写事务，中间还可能把连接还回池子。经 session 拿锁、解锁就可能落在两条不同的
    连接上——解锁的那条其实没持锁，原连接带着锁回到池里，下一轮 run 抢锁失败被跳过。
    """
    bind = session.get_bind()
    if isinstance(bind, Engine):
        return bind.connect(), True
    return bind, False


def _try_lock(connection: Connection) -> bool:
    locked = connection.execute(
        text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY}
    ).scalar_one()
    # 会话级锁跨事务保留；结束这条连接的隐式事务。
    connection.rollback()
    return bool(locked)


def _unlock(connection: Connection) -> None:
    try:
        released = connection.execute(
            text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY}
        ).scalar_one()
        connection.rollback()
    except Exception:  # noqa: BLE001 - 解锁失败不能盖掉主流程异常
        log.warning("bi pre-aggregation lock release failed; dropping the connection")
        try:
            connection.invalidate()
        except Exception:  # noqa: BLE001 - 连接已不可用时忽略
            log.warning("bi pre-aggregation connection invalidate failed")
        return
    if not released:
        log.warning("bi pre-aggregation advisory lock was not held by this connection")


def run(
    session_factory: Callable[[], Session],
    *,
    days: int = DEFAULT_WINDOW_DAYS,
    now: datetime | None = None,
    context: _JobContext | None = None,
) -> PreaggResult:
    """Recompute and replace the last days days for every authorized shop."""
    moment = now or datetime.now(UTC)
    ctx = context if context is not None else _JobContext()
    ctx.stage = "lock"
    with session_factory() as session:
        lock_connection, owned = _lock_connection(session)
        try:
            if not _try_lock(lock_connection):
                log.info("bi pre-aggregation skipped: another run holds the lock")
                return PreaggResult(skipped=True, shops=0, rows=0, skipped_shops=())
            try:
                plan = _read_plan(session, days=days, now=moment, context=ctx)
                ctx.stage = "write"
                ctx.shop_pk = None
                ctx.start = None
                ctx.end = None
                written = _write_plan(session, plan, context=ctx)
            finally:
                _unlock(lock_connection)
        finally:
            if owned:
                lock_connection.close()
    return PreaggResult(
        skipped=False,
        shops=len(plan.windows),
        rows=written,
        skipped_shops=plan.skipped_shops,
        calculated_at=plan.calculated_at,
        stale_days=len(plan.stale_rewrites),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """One-shot entrypoint for the independent systemd timer."""
    parser = argparse.ArgumentParser(
        description="bi-cockpit daily pre-aggregation (one-shot, independent timer)"
    )
    parser.add_argument("--days", type=int, default=DEFAULT_WINDOW_DAYS)
    args = parser.parse_args(argv)
    if not 1 <= args.days <= MAX_WINDOW_DAYS:
        parser.error(f"--days must be between 1 and {MAX_WINDOW_DAYS}")

    context = _JobContext()
    try:
        from tts_erp_v2.db.base import get_session_factory

        result = run(get_session_factory(), days=args.days, context=context)
        if not result.skipped:
            from .business_history import refresh

            context.stage = "business_history"
            refresh(get_session_factory())
    except Exception as error:  # noqa: BLE001 - 不把 SQL/连接串写进 journal
        print(
            json.dumps(
                {
                    "event": "bi_preagg",
                    "status": "failed",
                    "error": type(error).__name__,
                    "message": _sanitize(str(error))[:_MAX_MESSAGE_CHARS],
                    "traceback": _format_traceback(error),
                    "stage": context.stage,
                    "shopPk": context.shop_pk,
                    "windowStart": (
                        context.start.isoformat() if context.start else None
                    ),
                    "windowEnd": context.end.isoformat() if context.end else None,
                }
            ),
            flush=True,
        )
        return 1
    print(
        json.dumps(
            {
                "event": "bi_preagg",
                "status": "skipped" if result.skipped else "ok",
                "shops": result.shops,
                "rows": result.rows,
                "skippedShops": list(result.skipped_shops),
                "staleDays": result.stale_days,
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
