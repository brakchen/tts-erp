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
import sys
from collections.abc import Callable

from tts_erp_v2.analytics import business_history

from ._definitions import _AD_DAILY_ENDPOINT as _AD_DAILY_ENDPOINT
from ._definitions import _AD_SQL as _AD_SQL
from ._definitions import _DAY_DELETE_SQL as _DAY_DELETE_SQL
from ._definitions import _DELETE_SQL as _DELETE_SQL
from ._definitions import _INSERT_SQL as _INSERT_SQL
from ._definitions import _JOB_TABLES as _JOB_TABLES
from ._definitions import _ORDERS_SQL as _ORDERS_SQL
from ._definitions import _SCOPE_DELETE_SQL as _SCOPE_DELETE_SQL
from ._definitions import _SCOPE_FACT_COLUMNS as _SCOPE_FACT_COLUMNS
from ._definitions import _SCOPE_INSERT_SQL as _SCOPE_INSERT_SQL
from ._definitions import _SHOPS_SQL as _SHOPS_SQL
from ._definitions import _SPU_DELETE_SQL as _SPU_DELETE_SQL
from ._definitions import _SPU_FACT_COLUMNS as _SPU_FACT_COLUMNS
from ._definitions import _SPU_INSERT_SQL as _SPU_INSERT_SQL
from ._definitions import _STALE_DAYS_SQL as _STALE_DAYS_SQL
from ._definitions import CALCULATION_VERSION as CALCULATION_VERSION
from ._definitions import DEFAULT_WINDOW_DAYS as DEFAULT_WINDOW_DAYS
from ._definitions import FINANCE_NEXT_READ as FINANCE_NEXT_READ
from ._definitions import LOCK_KEY as LOCK_KEY
from ._definitions import MAX_WINDOW_DAYS as MAX_WINDOW_DAYS
from ._definitions import SCOPE_TABLE as SCOPE_TABLE
from ._definitions import SPU_CALCULATION_VERSION as SPU_CALCULATION_VERSION
from ._definitions import SPU_TABLE as SPU_TABLE
from ._definitions import STALE_REPAIR_MAX_PAIRS as STALE_REPAIR_MAX_PAIRS
from ._definitions import TABLE as TABLE
from ._definitions import Any as Any
from ._definitions import Decimal as Decimal
from ._definitions import PreaggPlan as PreaggPlan
from ._definitions import PreaggResult as PreaggResult
from ._definitions import ScopeDayRow as ScopeDayRow
from ._definitions import ShopDayRow as ShopDayRow
from ._definitions import ShopWindow as ShopWindow
from ._definitions import SpuDailyFacts as SpuDailyFacts
from ._definitions import StaleDayRewrite as StaleDayRewrite
from ._definitions import _ResolvedShop as _ResolvedShop
from ._definitions import _ShopFacts as _ShopFacts
from ._definitions import annotations as annotations
from ._definitions import dataclass as dataclass
from ._definitions import date as date
from ._definitions import datetime as datetime
from ._definitions import field as field
from ._definitions import log as log
from ._definitions import logging as logging
from ._journal import _MAX_MESSAGE_CHARS as _MAX_MESSAGE_CHARS
from ._journal import _MAX_TRACEBACK_CHARS as _MAX_TRACEBACK_CHARS
from ._journal import _PARAMS_RE as _PARAMS_RE
from ._journal import _SECRET_RE as _SECRET_RE
from ._journal import _URL_RE as _URL_RE
from ._journal import _format_traceback as _format_traceback
from ._journal import _JobContext as _JobContext
from ._journal import _sanitize as _sanitize
from ._journal import re as re
from ._journal import traceback as traceback
from ._plan import PAID_SALES_ORDER_STATUSES as PAID_SALES_ORDER_STATUSES
from ._plan import UTC as UTC
from ._plan import DailyProfitAndRoi as DailyProfitAndRoi
from ._plan import Mapping as Mapping
from ._plan import ProfitScope as ProfitScope
from ._plan import ReportingTimezoneUnavailable as ReportingTimezoneUnavailable
from ._plan import Sequence as Sequence
from ._plan import Session as Session
from ._plan import ShopDailyScopeCounts as ShopDailyScopeCounts
from ._plan import ZoneInfo as ZoneInfo
from ._plan import _available_tables as _available_tables
from ._plan import _build_scope_rows as _build_scope_rows
from ._plan import _build_shop_rows as _build_shop_rows
from ._plan import _read_plan as _read_plan
from ._plan import _shop_day_rows as _shop_day_rows
from ._plan import _shop_facts as _shop_facts
from ._plan import _shop_spu_scope_rows as _shop_spu_scope_rows
from ._plan import _stale_days as _stale_days
from ._plan import _stale_rewrites as _stale_rewrites
from ._plan import _zone_name as _zone_name
from ._plan import authorized_shop_clause as authorized_shop_clause
from ._plan import consistent_read_snapshot as consistent_read_snapshot
from ._plan import conversion_rates as conversion_rates
from ._plan import (
    read_daily_profit_and_roi_in_snapshot as read_daily_profit_and_roi_in_snapshot,
)
from ._plan import (
    read_shop_daily_scope_counts_in_snapshot as read_shop_daily_scope_counts_in_snapshot,
)
from ._plan import read_spu_daily_facts_in_snapshot as read_spu_daily_facts_in_snapshot
from ._plan import reporting_timezone as reporting_timezone
from ._plan import text as text
from ._plan import timedelta as timedelta
from ._plan import window as window
from ._write import Connection as Connection
from ._write import Engine as Engine
from ._write import _delete_scope_window as _delete_scope_window
from ._write import _delete_spu_window as _delete_spu_window
from ._write import _delete_window as _delete_window
from ._write import _insert_rows as _insert_rows
from ._write import _insert_scope_rows as _insert_scope_rows
from ._write import _insert_spu_rows as _insert_spu_rows
from ._write import _lock_connection as _lock_connection
from ._write import _try_lock as _try_lock
from ._write import _unlock as _unlock

# 拆分前本模块与 business_history 同在 tts_erp_v2.analytics 层级，main() 里的
# 延迟导入仍按该层级书写；搬进 bi_preagg 子包后把规范模块登记回本包名下。
sys.modules[__name__ + ".business_history"] = business_history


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
