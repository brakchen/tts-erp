"""指标表与口径常量、查询/写入 SQL 语句、行与计划数据模型。"""


from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from tts_erp_v2.analytics.spu_profitability import (
    SpuDailyFacts,
)
from tts_erp_v2.db.constants import FINANCE_NEXT_READ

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


#: 作业写的三张表。
_JOB_TABLES = (TABLE, SPU_TABLE, SCOPE_TABLE)
