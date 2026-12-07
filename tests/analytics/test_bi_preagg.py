"""经营驾驶舱日级预聚合作业（独立 timer）契约测试。

对应完成标准：
* 预聚合结果与源数据一致 —— 与利润引擎逐日净利、驾驶舱事实 SQL 逐日逐店对比；
* 窗口内每天一行（零填充）—— 读侧靠「有没有行」判断覆盖度，没业务数据的日期
  也要有行，并且 has_activity=false；
* 可被打断 —— 写阶段中途失败不留半成品，重跑得到正确结果；
* 可被跳过 —— 抢不到 advisory lock 时正常退出、不报错、不改数据；
* 不进现有调度器 —— tts_erp_v2.sync_worker.registry 里没有本作业。

时钟：引擎的投影样本窗口由 consistent_read_snapshot 的 datetime.now(UTC) 滚动推导，
所以整个模块冻结到 FROZEN_NOW，让作业与期望值落在同一窗口
（先例：tests/api/test_spu_roi_api.py 的 _freeze_projection_clock）。
"""

from __future__ import annotations

import importlib.util
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Engine, inspect, text
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop
from tts_erp_v2.analytics import bi_preagg
from tts_erp_v2.analytics.cockpit import _ad_rows, _order_rows
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    consistent_read_snapshot,
    read_daily_profit_and_roi_in_snapshot,
    reporting_timezone,
)
from tts_erp_v2.analytics.spu_profitability import _snapshot as profitability_snapshot
from tts_erp_v2.db.models import ChannelAccount, ChannelProduct

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_integration]

FROZEN_NOW = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)
SEED_DAYS = (date(2026, 10, 5), date(2026, 10, 6))
LATE_DAY = date(2026, 10, 4)
SELLER = "TEST_BI_PREAGG_SHOP"
STRAY_SELLER = "TEST_BI_PREAGG_STRAY"
SPU_ID = "TEST_BI_PREAGG_SPU"
FX_TS = "2099-10-05T00:00:00+00:00"
_MONEY_Q = Decimal("0.000001")
_ZERO = Decimal("0.000000")


class _FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return FROZEN_NOW.astimezone(tz) if tz else FROZEN_NOW


@pytest.fixture(autouse=True)
def _freeze_clock(monkeypatch):
    monkeypatch.setattr(profitability_snapshot, "datetime", _FrozenDateTime)


# 按天四个 ROI 的分子分母分量列（0102 追加）。
_ROI_COMPONENT_COLUMNS = (
    "roi_nc_prime_cny",
    "roi_spend_cny",
    "roi_cogs_kept_cny",
    "roi_ad_gmv_cny",
    "roi_ad_max_spend_cny",
)


def _apply_migration(connection, filename: str) -> None:
    """Apply one alembic revision file in place."""
    migration_path = Path(__file__).parents[2] / "alembic" / "versions" / filename
    spec = importlib.util.spec_from_file_location(
        f"bi_preagg_migration_{filename}", migration_path
    )
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    migration.__dict__["op"] = Operations(MigrationContext.configure(connection))
    migration.upgrade()


def _ensure_preagg_migration(db_engine: Engine) -> None:
    """Apply 0101 / 0102 in place when the cloned template predates them."""
    with db_engine.connect() as connection:
        # pi-lens-ignore: python-sql-injection
        database = connection.execute(text("SELECT current_database()")).scalar_one()
        assert database.startswith("tts_erp_test_")
        assert database != "tts_erp_test_template"
        has_table = inspect(connection).has_table("bi_shop_daily", schema="analytics")
        if has_table:
            existing = {
                column["name"]
                for column in inspect(connection).get_columns(
                    "bi_shop_daily", schema="analytics"
                )
            }
            if all(column in existing for column in _ROI_COMPONENT_COLUMNS):
                return
    with db_engine.begin() as connection:
        if not has_table:
            _apply_migration(connection, "0101_bi_shop_daily.py")
        _apply_migration(connection, "0102_bi_shop_daily_roi_components.py")


def _seed_fx(db_engine: Engine) -> None:
    with db_engine.begin() as connection:
        # pi-lens-ignore: python-sql-injection
        snapshot_id = connection.execute(
            text(
                "INSERT INTO fx.exchange_rate_snapshots "
                "(base_code, upstream_last_update, next_update_at, fetched_at, rates_count) "
                "VALUES ('USD', :ts, '2099-10-06T00:00:00+00:00', now(), 3) RETURNING id"
            ),
            {"ts": FX_TS},
        ).scalar_one()
        for code, rate in (("USD", "1"), ("VND", "26330"), ("CNY", "6.7686473")):
            # pi-lens-ignore: python-sql-injection
            connection.execute(
                text(
                    "INSERT INTO fx.exchange_rates "
                    "(snapshot_id, base_code, target_code, rate) "
                    "VALUES (:sid, 'USD', :code, :rate)"
                ),
                {"sid": snapshot_id, "code": code, "rate": rate},
            )


def _delete_fx(db_engine: Engine) -> None:
    with db_engine.begin() as connection:
        # pi-lens-ignore: python-sql-injection
        connection.execute(
            text(
                "DELETE FROM fx.exchange_rate_snapshots "
                "WHERE upstream_last_update = :ts"
            ),
            {"ts": FX_TS},
        )


def _seed_shop(session: Session, *, seller: str, authorized: bool) -> int:
    shop = ChannelAccount(
        platform="tiktok",
        shop_id=seller,
        account_name=f"{seller} 店铺",
        region="VN",
        status="active",
    )
    session.add(shop)
    session.flush()
    if authorized:
        authorize_test_shop(session, shop.id, seller)
    return shop.id


def _seed_spu(session: Session, *, shop_pk: int) -> int:
    spu = ChannelProduct(shop_pk=shop_pk, spu_id=SPU_ID, status="ACTIVATE")
    session.add(spu)
    session.flush()
    return spu.id


def _seed_order(
    session: Session, *, shop_pk: int, spu_pk: int, key: str, day: date
) -> None:
    paid_at = f"{day.isoformat()}T08:00:00+00:00"
    # pi-lens-ignore: python-sql-injection
    order_pk = session.execute(
        text(
            "INSERT INTO commerce.sales_orders "
            "(shop_pk, order_id, status, currency, paid_at, order_time) "
            "VALUES (:shop, :order_id, 'DELIVERED', 'VND', "
            "CAST(:paid AS timestamptz), CAST(:paid AS timestamptz)) RETURNING id"
        ),
        {"shop": shop_pk, "order_id": f"TEST_BI_PREAGG_ORDER_{key}", "paid": paid_at},
    ).scalar_one()
    # pi-lens-ignore: python-sql-injection
    session.execute(
        text(
            "INSERT INTO commerce.sales_order_lines "
            "(order_pk, external_line_id, spu_pk, quantity, unit_price, currency) "
            "VALUES (:order_pk, :line_id, :spu_pk, 1, 526600, 'VND')"
        ),
        {
            "order_pk": order_pk,
            "line_id": f"TEST_BI_PREAGG_LINE_{key}",
            "spu_pk": spu_pk,
        },
    )


def _seed_ad(session: Session, *, seller: str, day: date, spend: str = "10") -> None:
    # pi-lens-ignore: python-sql-injection
    session.execute(
        text(
            "INSERT INTO plugin.ad_daily "
            "(seller_id, advertiser_id, campaign_id, product_id, endpoint, day, "
            "mixed_real_cost, onsite_roi2_shopping_sku, onsite_roi2_shopping_value, "
            "onsite_mixed_real_roi2_shopping, metrics_extra, created_at) "
            "VALUES (:seller, 'TEST_BI_PREAGG_ADV', :campaign, :product, "
            "'/oec_ads/shopping/v1/oec/stat/post_product_list', CAST(:day AS date), "
            "CAST(:spend AS NUMERIC), 1, 20, NULL, '{}'::jsonb, now())"
        ),
        {
            "seller": seller,
            "campaign": f"TEST_BI_PREAGG_CAMPAIGN_{day.isoformat()}",
            "product": SPU_ID,
            "day": day,
            "spend": spend,
        },
    )


def _cleanup(db_engine: Engine, *shop_pks: int) -> None:
    with db_engine.begin() as connection:
        for shop_pk in shop_pks:
            # pi-lens-ignore: python-sql-injection
            connection.execute(
                text("DELETE FROM analytics.bi_shop_daily WHERE shop_pk = :shop"),
                {"shop": shop_pk},
            )
        for seller in (SELLER, STRAY_SELLER):
            # pi-lens-ignore: python-sql-injection
            connection.execute(
                text("DELETE FROM plugin.ad_daily WHERE seller_id = :seller"),
                {"seller": seller},
            )
        for shop_pk in shop_pks:
            # pi-lens-ignore: python-sql-injection
            connection.execute(
                text(
                    "DELETE FROM commerce.sales_order_lines WHERE order_pk IN "
                    "(SELECT id FROM commerce.sales_orders WHERE shop_pk = :shop)"
                ),
                {"shop": shop_pk},
            )
            # pi-lens-ignore: python-sql-injection
            connection.execute(
                text("DELETE FROM commerce.sales_orders WHERE shop_pk = :shop"),
                {"shop": shop_pk},
            )
            # pi-lens-ignore: python-sql-injection
            connection.execute(
                text("DELETE FROM commerce.products_spu WHERE shop_pk = :shop"),
                {"shop": shop_pk},
            )
            # pi-lens-ignore: python-sql-injection
            connection.execute(
                text("DELETE FROM commerce.shops WHERE id = :shop"),
                {"shop": shop_pk},
            )
    _delete_fx(db_engine)


@pytest.fixture
def preagg_env(db_engine: Engine) -> Iterator[tuple[int, int]]:
    """Seeded authorized shop plus one unauthorized shop; yields both pks."""
    _ensure_preagg_migration(db_engine)
    _seed_fx(db_engine)
    with Session(db_engine) as session:
        shop_pk = _seed_shop(session, seller=SELLER, authorized=True)
        stray_pk = _seed_shop(session, seller=STRAY_SELLER, authorized=False)
        spu_pk = _seed_spu(session, shop_pk=shop_pk)
        for index, day in enumerate(SEED_DAYS):
            _seed_order(session, shop_pk=shop_pk, spu_pk=spu_pk, key=str(index), day=day)
            _seed_ad(session, seller=SELLER, day=day)
        session.commit()
    try:
        yield shop_pk, stray_pk
    finally:
        _cleanup(db_engine, shop_pk, stray_pk)


def _factory(db_engine: Engine):
    return lambda: Session(db_engine)


def _stored_rows(db_engine: Engine, shop_pk: int) -> list[tuple]:
    with Session(db_engine) as session:
        # pi-lens-ignore: python-sql-injection
        rows = session.execute(
            text(
                "SELECT report_day, gmv_vnd, order_count, ad_spend_usd, net_profit_cny, "
                "has_activity, roi_nc_prime_cny, roi_spend_cny, roi_cogs_kept_cny, "
                "roi_ad_gmv_cny, roi_ad_max_spend_cny "
                "FROM analytics.bi_shop_daily "
                "WHERE shop_pk = :shop ORDER BY report_day"
            ),
            {"shop": shop_pk},
        ).mappings()
        return [
            (
                row["report_day"],
                Decimal(row["gmv_vnd"]),
                int(row["order_count"]),
                Decimal(row["ad_spend_usd"]),
                Decimal(row["net_profit_cny"]),
                bool(row["has_activity"]),
                Decimal(row["roi_nc_prime_cny"]),
                Decimal(row["roi_spend_cny"]),
                Decimal(row["roi_cogs_kept_cny"]),
                Decimal(row["roi_ad_gmv_cny"]),
                Decimal(row["roi_ad_max_spend_cny"]),
            )
            for row in rows
        ]


def _money(value: object) -> Decimal:
    return Decimal(str(value or 0)).quantize(_MONEY_Q, rounding=ROUND_HALF_UP)


def _expected_rows(db_engine: Engine, shop_pk: int) -> list[tuple]:
    """Recompute the same zero-filled day rows straight from engine and facts."""
    with Session(db_engine) as session:
        zone = reporting_timezone(session, shop_pk=shop_pk)
        zone_name = zone.key if isinstance(zone, ZoneInfo) else str(zone)
        start, end = bi_preagg.window(
            FROZEN_NOW.astimezone(zone).date(), bi_preagg.DEFAULT_WINDOW_DAYS
        )
        session.rollback()
        with consistent_read_snapshot(session) as calculated_at:
            daily = read_daily_profit_and_roi_in_snapshot(
                session,
                scope=ProfitScope(shop_pk=shop_pk, start_date=start, end_date=end),
                calculated_at=calculated_at,
            )
        profit = {item.day: item.net_profit_cny for item in daily.net_profit}
        components = {item.day: item for item in daily.components}
        orders = _order_rows(
            session,
            zone=zone,
            zone_name=zone_name,
            start=start,
            end=end,
            shop_pk=shop_pk,
            authorized="TRUE",
            shop_filter="AND s.id = :shop_pk",
        )
        ads = _ad_rows(
            session,
            start=start,
            end=end,
            shop_pk=shop_pk,
            authorized="TRUE",
            shop_filter="AND s.id = :shop_pk",
        )
    gmv = {row["report_day"]: _money(row["gmv_vnd"]) for row in orders}
    count = {row["report_day"]: int(row["order_count"] or 0) for row in orders}
    spend = {row["report_day"]: _money(row["spend_usd"]) for row in ads}
    active = set(gmv) | set(count) | set(spend) | set(profit)
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    return [
        (
            day,
            gmv.get(day, _ZERO),
            count.get(day, 0),
            spend.get(day, _ZERO),
            _money(profit.get(day, Decimal(0))),
            day in active,
            _money(components[day].nc_prime_cny) if day in components else _ZERO,
            _money(components[day].spend_cny) if day in components else _ZERO,
            _money(components[day].cogs_kept_cny) if day in components else _ZERO,
            _money(components[day].ad_gmv_cny) if day in components else _ZERO,
            _money(components[day].ad_max_spend_cny) if day in components else _ZERO,
        )
        for day in days
    ]


def test_window_is_inclusive_and_ends_today() -> None:
    assert bi_preagg.window(date(2026, 10, 6), 30) == (
        date(2026, 9, 7),
        date(2026, 10, 6),
    )
    assert bi_preagg.window(date(2026, 10, 6), 1) == (
        date(2026, 10, 6),
        date(2026, 10, 6),
    )
    with pytest.raises(ValueError, match="days"):
        bi_preagg.window(date(2026, 10, 6), 0)


def test_main_rejects_windows_outside_the_allowed_range() -> None:
    """越界参数在碰数据库之前就退出；回填允许到 MAX_WINDOW_DAYS。"""
    for bad in ("0", str(bi_preagg.MAX_WINDOW_DAYS + 1)):
        with pytest.raises(SystemExit):
            bi_preagg.main(["--days", bad])


def test_preagg_is_not_registered_in_the_sync_worker_registry() -> None:
    from tts_erp_v2.sync_worker.registry import JOBS

    assert all(not name.startswith("bi.") for name in JOBS)
    assert "analytics.bi_preagg" not in JOBS


def test_preaggregated_rows_match_engine_and_cockpit_facts(
    db_engine: Engine, preagg_env: tuple[int, int]
) -> None:
    shop_pk, stray_pk = preagg_env
    result = bi_preagg.run(
        _factory(db_engine), days=bi_preagg.DEFAULT_WINDOW_DAYS, now=FROZEN_NOW
    )
    assert result.skipped is False
    assert result.rows >= bi_preagg.DEFAULT_WINDOW_DAYS

    stored = _stored_rows(db_engine, shop_pk)
    expected = _expected_rows(db_engine, shop_pk)
    assert stored == expected

    # 零填充：窗口内每天一行，连续且以今天结尾。
    assert len(stored) == bi_preagg.DEFAULT_WINDOW_DAYS
    assert [row[0] for row in stored] == [
        stored[0][0] + timedelta(days=offset)
        for offset in range(bi_preagg.DEFAULT_WINDOW_DAYS)
    ]

    active = [row for row in stored if row[5]]
    assert [row[0] for row in active] == sorted(SEED_DAYS)
    assert all(row[2] == 1 for row in active)  # 每天一笔已付款订单
    assert all(row[1] == Decimal("526600.000000") for row in active)

    inactive = [row for row in stored if not row[5]]
    assert inactive, "夹具必须留下至少一个没有业务数据的日期"
    assert all(
        row[1] == _ZERO and row[2] == 0 and row[3] == _ZERO and row[4] == _ZERO
        for row in inactive
    )

    # 未授权店铺不进指标表（驾驶舱也看不到它）。
    assert _stored_rows(db_engine, stray_pk) == []


def test_interrupted_write_leaves_no_partial_rows_and_rerun_recovers(
    db_engine: Engine, preagg_env: tuple[int, int], monkeypatch
) -> None:
    shop_pk, _stray_pk = preagg_env
    factory = _factory(db_engine)
    first = bi_preagg.run(factory, days=bi_preagg.DEFAULT_WINDOW_DAYS, now=FROZEN_NOW)
    assert first.skipped is False
    before = _stored_rows(db_engine, shop_pk)
    assert before == _expected_rows(db_engine, shop_pk)

    # 新增一天源数据，让正确结果与上一轮不同。
    with Session(db_engine) as session:
        spu_pk = session.execute(
            text("SELECT id FROM commerce.products_spu WHERE shop_pk = :shop"),
            {"shop": shop_pk},
        ).scalar_one()
        _seed_order(session, shop_pk=shop_pk, spu_pk=spu_pk, key="late", day=LATE_DAY)
        session.commit()

    original_insert = bi_preagg._insert_rows

    def interrupted(*args, **kwargs):
        original_insert(*args, **kwargs)
        raise RuntimeError("interrupted before commit")

    monkeypatch.setattr(bi_preagg, "_insert_rows", interrupted)
    with pytest.raises(RuntimeError, match="interrupted before commit"):
        bi_preagg.run(factory, days=bi_preagg.DEFAULT_WINDOW_DAYS, now=FROZEN_NOW)
    # 写阶段整体回滚：既没有半成品，也没有把旧行删掉。
    assert _stored_rows(db_engine, shop_pk) == before

    monkeypatch.setattr(bi_preagg, "_insert_rows", original_insert)
    recovered = bi_preagg.run(factory, days=bi_preagg.DEFAULT_WINDOW_DAYS, now=FROZEN_NOW)
    assert recovered.skipped is False
    after = _stored_rows(db_engine, shop_pk)
    assert after != before
    assert after == _expected_rows(db_engine, shop_pk)


def test_concurrent_run_is_skipped_without_error(
    db_engine: Engine, preagg_env: tuple[int, int]
) -> None:
    shop_pk, _stray_pk = preagg_env
    factory = _factory(db_engine)
    bi_preagg.run(factory, days=bi_preagg.DEFAULT_WINDOW_DAYS, now=FROZEN_NOW)
    before = _stored_rows(db_engine, shop_pk)
    assert before

    with db_engine.connect() as holder:
        # pi-lens-ignore: python-sql-injection
        holder.execute(
            text("SELECT pg_advisory_lock(:key)"), {"key": bi_preagg.LOCK_KEY}
        )
        try:
            result = bi_preagg.run(
                factory, days=bi_preagg.DEFAULT_WINDOW_DAYS, now=FROZEN_NOW
            )
        finally:
            # pi-lens-ignore: python-sql-injection
            holder.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": bi_preagg.LOCK_KEY}
            )

    assert result.skipped is True
    assert result.rows == 0
    assert _stored_rows(db_engine, shop_pk) == before


def test_rerun_over_the_same_window_is_idempotent(
    db_engine: Engine, preagg_env: tuple[int, int]
) -> None:
    shop_pk, _stray_pk = preagg_env
    factory = _factory(db_engine)
    bi_preagg.run(factory, days=bi_preagg.DEFAULT_WINDOW_DAYS, now=FROZEN_NOW)
    first = _stored_rows(db_engine, shop_pk)
    second_run = bi_preagg.run(
        factory, days=bi_preagg.DEFAULT_WINDOW_DAYS, now=FROZEN_NOW
    )
    assert second_run.skipped is False
    assert _stored_rows(db_engine, shop_pk) == first
    assert first == _expected_rows(db_engine, shop_pk)
