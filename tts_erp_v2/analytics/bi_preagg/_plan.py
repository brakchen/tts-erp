"""只读快照里的窗口计算与重算计划：店铺事实 → 店铺日行 / SPU 日行、旧版本日修复计划。"""


from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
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
from tts_erp_v2.db.constants import PAID_SALES_ORDER_STATUSES

from ._definitions import (
    _AD_DAILY_ENDPOINT,
    _AD_SQL,
    _JOB_TABLES,
    _ORDERS_SQL,
    _SHOPS_SQL,
    _STALE_DAYS_SQL,
    CALCULATION_VERSION,
    SCOPE_TABLE,
    SPU_CALCULATION_VERSION,
    SPU_TABLE,
    STALE_REPAIR_MAX_PAIRS,
    TABLE,
    PreaggPlan,
    ScopeDayRow,
    ShopDayRow,
    ShopWindow,
    StaleDayRewrite,
    _ResolvedShop,
    _ShopFacts,
    log,
)
from ._journal import _JobContext


def window(today: date, days: int) -> tuple[date, date]:
    """Inclusive local-date window of days days ending today."""
    if days < 1:
        raise ValueError("days must be >= 1")
    return today - timedelta(days=days - 1), today


def _zone_name(zone: Any) -> str:
    return zone.key if isinstance(zone, ZoneInfo) else str(zone)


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
