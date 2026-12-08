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
  日界按店铺本地时区，广告 day 与驾驶舱一样不做时区换算。
* 只物化驾驶舱可见的授权店铺（复用 authorized_shop_clause）。
* 读侧只读本表的 series / shops / previous；窗口覆盖不全或快照过旧时回退现算。
"""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Callable, Sequence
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
    consistent_read_snapshot,
    conversion_rates,
    read_daily_profit_and_roi_in_snapshot,
    reporting_timezone,
)
from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES

log = logging.getLogger("tts_erp_v2.analytics.bi_preagg")

#: 指标表（alembic 0101_bi_shop_daily）。
TABLE = "analytics.bi_shop_daily"
#: 口径版本；读侧据此判断快照是否可用。
CALCULATION_VERSION = "bi-preagg-v2"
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
class ShopWindow:
    """One shop window; the write phase replaces exactly this range."""

    shop_pk: int
    start: date
    end: date
    rows: tuple[ShopDayRow, ...]


@dataclass(frozen=True, slots=True)
class PreaggPlan:
    """Everything the read phase produced, ready for one write transaction."""

    calculated_at: datetime
    usd_cny: Decimal
    vnd_per_cny: Decimal
    windows: tuple[ShopWindow, ...]
    skipped_shops: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class PreaggResult:
    """Outcome of one run; skipped is a normal, non-error state."""

    skipped: bool
    shops: int
    rows: int
    skipped_shops: tuple[int, ...]
    calculated_at: datetime | None = None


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


def _read_plan(session: Session, *, days: int, now: datetime) -> PreaggPlan:
    """Read every authorized shop window in one read-only snapshot."""
    with consistent_read_snapshot(session) as calculated_at:
        usd_cny, vnd_per_cny = conversion_rates(session)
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
                )
            )
    # 结束只读事务，写阶段才能开自己的读写事务。
    session.rollback()
    return PreaggPlan(
        calculated_at=calculated_at,
        usd_cny=usd_cny,
        vnd_per_cny=vnd_per_cny,
        windows=tuple(windows),
        skipped_shops=tuple(skipped),
    )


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


def _write_plan(session: Session, plan: PreaggPlan) -> int:
    """Replace every processed shop window in ONE transaction."""
    written = 0
    with session.begin():
        for shop_window in plan.windows:
            _delete_window(session, shop_window)
            _insert_rows(session, shop_window.rows, plan=plan)
            written += len(shop_window.rows)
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
) -> PreaggResult:
    """Recompute and replace the last days days for every authorized shop."""
    moment = now or datetime.now(UTC)
    with session_factory() as session:
        lock_connection, owned = _lock_connection(session)
        try:
            if not _try_lock(lock_connection):
                log.info("bi pre-aggregation skipped: another run holds the lock")
                return PreaggResult(skipped=True, shops=0, rows=0, skipped_shops=())
            try:
                plan = _read_plan(session, days=days, now=moment)
                written = _write_plan(session, plan)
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

    from tts_erp_v2.db.base import get_session_factory

    try:
        result = run(get_session_factory(), days=args.days)
    except Exception as error:  # noqa: BLE001 - 不把 SQL/连接串写进 journal
        print(
            json.dumps(
                {
                    "event": "bi_preagg",
                    "status": "failed",
                    "error": type(error).__name__,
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
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
