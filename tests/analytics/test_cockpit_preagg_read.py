"""驾驶舱读侧：店铺日级预聚合（``analytics.bi_shop_daily``）契约测试。

覆盖：
* 覆盖完整且快照新鲜时，series / shops / previous 读指标表，totals / top_spus 仍由
  利润引擎现算；
* 单店口径下预聚合值与现算路径逐字段一致；
* 全店口径按各店本地日界（AGENTS.md §4），并把 ``timezone_source`` 标成
  ``all-shops-shop-local``；现算路径仍是 UTC 日界；
* 窗口覆盖不全、快照过旧、开关关闭时整窗回退现算，不做混合；
* 零填充行不会把没有业务的店铺带进 shops，也不会把「不传日期」的有效区间撑大。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tests.analytics.test_bi_preagg import (
    _delete_fx,
    _ensure_preagg_migration,
    _seed_ad,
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


def _freeze(monkeypatch, moment: datetime) -> None:
    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment

    monkeypatch.setattr(_snapshot, "datetime", _FrozenDateTime)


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
            connection.execute(
                text("DELETE FROM analytics.bi_shop_daily WHERE shop_pk = :shop"),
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


def test_preagg_serves_facts_and_matches_the_engine_path(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    with Session(db_engine) as session:
        _seed_order_at(
            session, shop_pk=env["shop_pk"], spu_pk=env["spu_pk"], key="a", at=MORNING_AT
        )
        _seed_order_at(
            session,
            shop_pk=env["shop_pk"],
            spu_pk=env["spu_pk"],
            key="b",
            at=datetime(2026, 10, 6, 8, 0, tzinfo=UTC),
        )
        _seed_ad(session, seller=SELLER, day=DAY_A)
        _seed_ad(session, seller=SELLER, day=DAY_B)
        session.commit()

    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    served = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert served["data_source"] == "preagg"
    assert served["snapshot"]["calculation_version"] == bi_preagg.CALCULATION_VERSION
    assert served["range"]["timezone_source"] == "shop"
    assert served["previous"] is not None

    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    engine_payload = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert engine_payload["data_source"] == "engine"
    assert engine_payload["snapshot"] is None
    _assert_facts_match(served, engine_payload)


def test_all_shops_switch_from_utc_to_each_shop_local_day(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    with Session(db_engine) as session:
        _seed_order_at(
            session, shop_pk=env["shop_pk"], spu_pk=env["spu_pk"], key="late", at=LATE_AT
        )
        session.commit()

    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    served = _payload(db_engine, shop_pk=None, start_date=DAY_A, end_date=DAY_B)
    assert served["data_source"] == "preagg"
    assert served["range"]["timezone_source"] == "all-shops-shop-local"
    assert served["range"]["timezone"] == "shop-local"
    served_gmv = {point["date"]: point["gmv"] for point in served["series"]}
    assert Decimal(served_gmv["2026-10-06"]) > 0
    assert Decimal(served_gmv["2026-10-05"]) == 0

    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    engine_payload = _payload(
        db_engine, shop_pk=None, start_date=DAY_A, end_date=DAY_B
    )
    assert engine_payload["range"]["timezone_source"] == "all-shops-utc"
    engine_gmv = {point["date"]: point["gmv"] for point in engine_payload["series"]}
    assert Decimal(engine_gmv["2026-10-05"]) > 0
    assert Decimal(engine_gmv["2026-10-06"]) == 0


def test_uncovered_window_falls_back_to_the_engine(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    with Session(db_engine) as session:
        _seed_order_at(
            session, shop_pk=env["shop_pk"], spu_pk=env["spu_pk"], key="a", at=MORNING_AT
        )
        session.commit()

    _freeze(monkeypatch, FROZEN_NOW)
    # 只算最近 2 天；请求更宽的窗口时必须整窗回退，不能把没算过的日子当成 0。
    assert _run_job(db_engine, days=2).skipped is False

    served = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=date(2026, 10, 1), end_date=DAY_B
    )
    assert served["data_source"] == "engine"
    assert served["range"]["days"] == 6
    assert served["range"]["timezone_source"] == "shop"


def test_stale_snapshot_falls_back_to_the_engine(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    with Session(db_engine) as session:
        _seed_order_at(
            session, shop_pk=env["shop_pk"], spu_pk=env["spu_pk"], key="a", at=MORNING_AT
        )
        session.commit()

    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False
    fresh = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert fresh["data_source"] == "preagg"

    # 作业停了两小时：读侧必须回退，而不是继续用旧快照。
    _freeze(monkeypatch, FROZEN_NOW.replace(hour=14))
    stale = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert stale["data_source"] == "engine"


def test_kill_switch_forces_the_engine_path(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    with Session(db_engine) as session:
        _seed_order_at(
            session, shop_pk=env["shop_pk"], spu_pk=env["spu_pk"], key="a", at=MORNING_AT
        )
        session.commit()

    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False
    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    served = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert served["data_source"] == "engine"


def test_zero_filled_rows_do_not_widen_the_open_window_or_list_idle_shops(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    with Session(db_engine) as session:
        _seed_order_at(
            session, shop_pk=env["shop_pk"], spu_pk=env["spu_pk"], key="a", at=MORNING_AT
        )
        _seed_order_at(
            session,
            shop_pk=env["shop_pk"],
            spu_pk=env["spu_pk"],
            key="b",
            at=datetime(2026, 10, 6, 8, 0, tzinfo=UTC),
        )
        session.commit()

    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    served = _payload(db_engine, shop_pk=None, start_date=None, end_date=None)
    assert served["data_source"] == "preagg"
    # 有效区间只由有业务的日期决定，不被 30 天零填充窗口撑大。
    assert served["range"]["start"] == "2026-10-05"
    assert served["range"]["end"] == "2026-10-06"
    assert served["range"]["days"] == 2
    # 没有业务的授权店铺不进 shops。
    assert [shop["shop_pk"] for shop in served["shops"]] == [env["shop_pk"]]

    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    engine_payload = _payload(db_engine, shop_pk=None, start_date=None, end_date=None)
    assert engine_payload["range"]["start"] == "2026-10-05"
    assert engine_payload["range"]["end"] == "2026-10-06"
    assert [shop["shop_pk"] for shop in engine_payload["shops"]] == [env["shop_pk"]]
