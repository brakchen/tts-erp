"""计划落库的删除/插入原语与 advisory lock 连接管理。"""


from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability import (
    SpuDailyFacts,
)

from ._definitions import (
    _DELETE_SQL,
    _INSERT_SQL,
    _SCOPE_DELETE_SQL,
    _SCOPE_FACT_COLUMNS,
    _SCOPE_INSERT_SQL,
    _SPU_DELETE_SQL,
    _SPU_FACT_COLUMNS,
    _SPU_INSERT_SQL,
    CALCULATION_VERSION,
    LOCK_KEY,
    SPU_CALCULATION_VERSION,
    PreaggPlan,
    ScopeDayRow,
    ShopDayRow,
    ShopWindow,
    log,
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
