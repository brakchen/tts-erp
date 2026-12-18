"""驾驶舱预聚合读侧测试共享夹具与助手 — 由 test_cockpit_preagg_read.py 无损拆分而来。"""


from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tests.analytics.test_bi_preagg import (
    _delete_fx,
    _ensure_preagg_migration,
    _seed_fx,
    _seed_shop,
    _seed_spu,
)
from tts_erp_v2.analytics import bi_preagg
from tts_erp_v2.analytics import cockpit as cockpit_mod
from tts_erp_v2.analytics.spu_profitability import _snapshot, consistent_read_snapshot

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_integration]


FROZEN_NOW = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)


SELLER = "TEST_COCKPIT_PREAGG_SHOP"


IDLE_SELLER = "TEST_COCKPIT_PREAGG_IDLE"


DAY_A = date(2026, 10, 5)


DAY_B = date(2026, 10, 6)


# 20:00Z 在 Asia/Ho_Chi_Minh（UTC+7）已经是第二天 03:00。
LATE_AT = datetime(2026, 10, 5, 20, 0, tzinfo=UTC)


MORNING_AT = datetime(2026, 10, 5, 8, 0, tzinfo=UTC)


# 18:00Z 在 Asia/Ho_Chi_Minh（UTC+7）是 DAY_A 当天的 01:00：它落在店铺本地日的
# 窗口里，却落在 UTC 日界的窗口之外（UTC 窗口从 2026-10-05T00:00Z 起）。
EARLY_AT = datetime(2026, 10, 4, 18, 0, tzinfo=UTC)


def _freeze(monkeypatch, moment: datetime) -> None:
    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment

    monkeypatch.setattr(_snapshot, "datetime", _FrozenDateTime)


def _engine_only(monkeypatch) -> None:
    """Treat the pre-aggregation tables as unavailable: the reader falls back."""
    # 拆分后读路径在 _aggregation 模块内直接引用就绪检查，patch 到实际调用点。
    monkeypatch.setattr(cockpit_mod._aggregation, "_preagg_table_ready", lambda session: False)
    monkeypatch.setattr(cockpit_mod._aggregation, "_spu_preagg_table_ready", lambda session: False)


def _seed_order_at(
    session: Session,
    *,
    shop_pk: int,
    spu_pk: int,
    key: str,
    at: datetime,
    quantity: int = 1,
    unit_price: str = "526600",
) -> None:
    # pi-lens-ignore: python-sql-injection
    order_pk = session.execute(
        text(
            "INSERT INTO commerce.sales_orders "
            "(shop_pk, order_id, status, currency, paid_at, order_time) "
            "VALUES (:shop, :order_id, 'DELIVERED', 'VND', :at, :at) RETURNING id"
        ),
        {"shop": shop_pk, "order_id": f"TEST_COCKPIT_PREAGG_ORDER_{key}", "at": at},
    ).scalar_one()
    # pi-lens-ignore: python-sql-injection
    session.execute(
        text(
            "INSERT INTO commerce.sales_order_lines "
            "(order_pk, external_line_id, spu_pk, quantity, unit_price, currency) "
            "VALUES (:order_pk, :line_id, :spu_pk, :qty, :price, 'VND')"
        ),
        {
            "order_pk": order_pk,
            "line_id": f"TEST_COCKPIT_PREAGG_LINE_{key}",
            "spu_pk": spu_pk,
            "qty": quantity,
            "price": unit_price,
        },
    )


def _cleanup(db_engine: Engine, *shop_pks: int) -> None:
    with db_engine.begin() as connection:
        for shop_pk in shop_pks:
            # pi-lens-ignore: python-sql-injection
            for table in (
                "analytics.bi_shop_daily",
                "analytics.bi_spu_daily",
                "analytics.bi_scope_daily",
            ):
                connection.execute(
                    text(f"DELETE FROM {table} WHERE shop_pk = :shop"),
                    {"shop": shop_pk},
                )
        for seller in (SELLER, IDLE_SELLER):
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
def env(db_engine: Engine):
    """One authorized shop with an SPU plus a second authorized shop with no data."""
    _ensure_preagg_migration(db_engine)
    _seed_fx(db_engine)
    with Session(db_engine) as session:
        shop_pk = _seed_shop(session, seller=SELLER, authorized=True)
        idle_pk = _seed_shop(session, seller=IDLE_SELLER, authorized=True)
        spu_pk = _seed_spu(session, shop_pk=shop_pk)
        session.commit()
    try:
        yield {"shop_pk": shop_pk, "idle_pk": idle_pk, "spu_pk": spu_pk}
    finally:
        _cleanup(db_engine, shop_pk, idle_pk)


def _run_job(db_engine: Engine, *, days: int = bi_preagg.DEFAULT_WINDOW_DAYS):
    return bi_preagg.run(
        lambda: Session(db_engine), days=days, now=FROZEN_NOW
    )


def _payload(
    db_engine: Engine,
    *,
    shop_pk: int | None,
    start_date: date | None,
    end_date: date | None,
) -> dict:
    with (
        Session(db_engine) as session,
        consistent_read_snapshot(session) as calculated_at,
    ):
        return cockpit_mod._cockpit_payload(
            session,
            calculated_at=calculated_at,
            shop_pk=shop_pk,
            start_date=start_date,
            end_date=end_date,
        )


# 驾驶舱 series 每点的四个按天 ROI（字段名与格式由前端契约锁定）。
_ROI_KEYS = (
    "roi_real",
    "roi_breakeven",
    "ad_system_actual_roi",
    "ad_system_breakeven_roi",
)


def _assert_same_ratio(served: str | None, engine: str | None) -> None:
    """同一个 ROI：要么都是 null，要么 4 位小数相等。"""
    if served is None or engine is None:
        assert served is None and engine is None
        return
    assert abs(Decimal(served) - Decimal(engine)) <= Decimal("0.0001")


def _authorized_shop_pks(env: dict) -> list[int]:
    """夹具里被授权的店铺：读侧只对授权店铺求和。"""
    return [env["shop_pk"], env["idle_pk"]]


def _stored_day(
    db_engine: Engine, shop_pks: list[int], day: date
) -> dict[str, Decimal]:
    """指标表里这一天、这些店铺的分量与净利合计。

    只统计授权店铺：读侧只对授权店铺求和，全表求和会在共享测试库里残留别的
    店铺的行时误报（口径与同文件的 _stored_shop_day 对齐）。
    """
    with Session(db_engine) as session:
        row = session.execute(
            text(
                "SELECT coalesce(sum(net_profit_cny), 0) AS net_profit, "
                "coalesce(sum(roi_nc_prime_cny), 0) AS nc_prime, "
                "coalesce(sum(roi_spend_cny), 0) AS spend, "
                "coalesce(sum(roi_cogs_kept_cny), 0) AS cogs_kept, "
                "coalesce(sum(roi_ad_gmv_cny), 0) AS ad_gmv, "
                "coalesce(sum(roi_ad_max_spend_cny), 0) AS ad_max_spend "
                "FROM analytics.bi_shop_daily "
                "WHERE shop_pk = ANY(CAST(:shops AS bigint[])) "
                "AND report_day = :day"
            ),
            {"shops": shop_pks, "day": day},
        ).mappings().one()
    return {key: Decimal(value) for key, value in row.items()}


def _stored_shop_day(
    db_engine: Engine, shop_pk: int, day: date
) -> dict[str, Decimal]:
    """指标表里某店某天的 ROI 分量。"""
    with Session(db_engine) as session:
        row = session.execute(
            text(
                "SELECT coalesce(roi_nc_prime_cny, 0) AS nc_prime_cny, "
                "coalesce(roi_spend_cny, 0) AS spend_cny, "
                "coalesce(roi_cogs_kept_cny, 0) AS cogs_kept_cny, "
                "coalesce(roi_ad_gmv_cny, 0) AS ad_gmv_cny, "
                "coalesce(roi_ad_max_spend_cny, 0) AS ad_max_spend_cny "
                "FROM analytics.bi_shop_daily "
                "WHERE shop_pk = :shop AND report_day = :day"
            ),
            {"shop": shop_pk, "day": day},
        ).mappings().one()
    return {key: Decimal(value) for key, value in row.items()}


def _expected_roi(stored: dict[str, Decimal], day: date):
    """用指标行的分量重算四个 ROI（与读侧同一个 helper）。"""
    return cockpit_mod._roi_from_components(
        day=day,
        nc_prime_cny=stored["nc_prime_cny"],
        spend_cny=stored["spend_cny"],
        cogs_kept_cny=stored["cogs_kept_cny"],
        ad_gmv_cny=stored["ad_gmv_cny"],
        ad_max_spend_cny=stored["ad_max_spend_cny"],
    )


def _assert_facts_match(served: dict, engine_payload: dict) -> None:
    assert served["range"] == engine_payload["range"]
    assert served["scope"] == engine_payload["scope"]
    assert served["totals"] == engine_payload["totals"]
    assert served["top_spus"] == engine_payload["top_spus"]
    assert served["previous"] == engine_payload["previous"]
    assert served["shops"] == engine_payload["shops"]
    assert len(served["series"]) == len(engine_payload["series"])
    for served_point, engine_point in zip(
        served["series"], engine_payload["series"], strict=True
    ):
        assert served_point["date"] == engine_point["date"]
        assert served_point["order_count"] == engine_point["order_count"]
        for key in ("gmv", "ad_spend", "net_profit"):
            assert abs(
                Decimal(served_point[key]) - Decimal(engine_point[key])
            ) <= Decimal("0.0001")
        for key in _ROI_KEYS:
            _assert_same_ratio(served_point[key], engine_point[key])
