"""驾驶舱预聚合读侧测试：SPU 预聚合回退、无日期订单与 totals 来源标签 — 由 test_cockpit_preagg_read.py 无损拆分而来。"""


from __future__ import annotations


from decimal import Decimal

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tests.analytics.test_bi_preagg import (
    _seed_ad,
    _seed_spu,
)


from tests.analytics._cockpit_preagg_shared import (
    DAY_A,
    DAY_B,
    EARLY_AT,
    FROZEN_NOW,
    IDLE_SELLER,
    SELLER,
    _authorized_shop_pks,
    _freeze,
    _payload,
    _run_job,
    _seed_order_at,
)
from tests.analytics._cockpit_preagg_shop import _seed_single_order


def test_spu_preagg_falls_back_when_the_scope_table_has_a_hole(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    """覆盖不全（缺行）时整窗回退引擎，结果与预聚合路径逐字段一致。"""

    _seed_single_order(db_engine, env)
    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    baseline = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert baseline["totals_source"] == "preagg"

    with db_engine.begin() as connection:
        # pi-lens-ignore: python-sql-injection
        connection.execute(
            text(
                "DELETE FROM analytics.bi_scope_daily "
                "WHERE shop_pk = :shop AND report_day = :day"
            ),
            {"shop": env["shop_pk"], "day": DAY_B},
        )

    broken = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert broken["totals_source"] == "engine"
    assert broken["totals"] == baseline["totals"]
    assert broken["top_spus"] == baseline["top_spus"]


def test_spu_preagg_falls_back_when_the_scope_version_is_out_of_date(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    """版本不符时整窗回退引擎。"""

    _seed_single_order(db_engine, env)
    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    with db_engine.begin() as connection:
        # pi-lens-ignore: python-sql-injection
        connection.execute(
            text(
                "UPDATE analytics.bi_scope_daily SET calculation_version = "
                "'bi-scope-preagg-v0' WHERE shop_pk = :shop"
            ),
            {"shop": env["shop_pk"]},
        )

    stale = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert stale["totals_source"] == "engine"


def test_spu_preagg_falls_back_when_the_snapshot_is_too_old(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    """快照过旧（超过 30 分钟）时整窗回退引擎。"""

    _seed_single_order(db_engine, env)
    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    with db_engine.begin() as connection:
        # pi-lens-ignore: python-sql-injection
        connection.execute(
            text(
                "UPDATE analytics.bi_scope_daily SET calculated_at = "
                "calculated_at - interval '2 hours' WHERE shop_pk = :shop"
            ),
            {"shop": env["shop_pk"]},
        )

    stale = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert stale["totals_source"] == "engine"


def _seed_undated_paid_order(db_engine: Engine, shop_pk: int, spu_pk: int) -> None:
    """One paid order with neither order_time nor paid_at: no attributable day.

    The engine keeps it when the window start is unbounded (the date predicate
    short-circuits) and drops it otherwise.  The daily pre-aggregation table
    has no bucket for it at all, so the two paths would disagree.
    """
    with db_engine.begin() as connection:
        # pi-lens-ignore: python-sql-injection
        order_pk = connection.execute(
            text(
                "INSERT INTO commerce.sales_orders "
                "(shop_pk, order_id, status, currency, paid_at, order_time) "
                "VALUES (:shop, :order_id, 'DELIVERED', 'VND', NULL, NULL) "
                "RETURNING id"
            ),
            {
                "shop": shop_pk,
                "order_id": "TEST_COCKPIT_PREAGG_UNDATED_ORDER",
            },
        ).scalar_one()
        # pi-lens-ignore: python-sql-injection
        connection.execute(
            text(
                "INSERT INTO commerce.sales_order_lines "
                "(order_pk, external_line_id, spu_pk, quantity, unit_price, currency) "
                "VALUES (:order_pk, :line_id, :spu_pk, 1, 526600, 'VND')"
            ),
            {
                "order_pk": order_pk,
                "line_id": "TEST_COCKPIT_PREAGG_UNDATED_LINE",
                "spu_pk": spu_pk,
            },
        )


def test_unbounded_window_falls_back_when_a_paid_order_has_no_day(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    """起始日无界且存在无归属日的已付款订单时，整窗回退引擎。

    预聚合表按天分桶，装不下这种订单；引擎在起始日无界时会把它们算进
    totals。不回退就会静默少算，响应里也没有计数器能看出来。
    """

    _seed_single_order(db_engine, env)
    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    served = _payload(db_engine, shop_pk=None, start_date=None, end_date=None)
    assert served["totals_source"] == "preagg"

    _seed_undated_paid_order(db_engine, env["shop_pk"], env["spu_pk"])

    fell_back = _payload(db_engine, shop_pk=None, start_date=None, end_date=None)
    assert fell_back["totals_source"] == "engine"


def test_bounded_window_keeps_the_preagg_path_with_an_undated_paid_order(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    """有界窗口不守这条：引擎同样排除这类订单，两边一致。"""

    _seed_single_order(db_engine, env)
    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    _seed_undated_paid_order(db_engine, env["shop_pk"], env["spu_pk"])

    served = _payload(db_engine, shop_pk=None, start_date=DAY_A, end_date=DAY_B)
    assert served["totals_source"] == "preagg"


def test_spu_preagg_totals_label_follows_the_totals_source(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    """店铺日级表不可用、SPU 预聚合可用时，日界标签必须跟着 totals 的口径走。

    SPU 日级预聚合按各店本地日落库，引擎的全店现算是 UTC 日界。标签只看
    店铺日级表，就会把各店本地日的 totals 标成 UTC。
    """

    _seed_single_order(db_engine, env)
    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    # 店铺日级表的版本被判不符 → series / shops 回退现算；SPU 日级表仍可用。
    with db_engine.begin() as connection:
        # pi-lens-ignore: python-sql-injection
        connection.execute(
            text(
                "UPDATE analytics.bi_shop_daily SET calculation_version = "
                "'bi-preagg-v0' WHERE shop_pk = ANY(CAST(:shops AS bigint[]))"
            ),
            {"shops": _authorized_shop_pks(env)},
        )

    served = _payload(db_engine, shop_pk=None, start_date=DAY_A, end_date=DAY_B)
    assert served["data_source"] == "engine"
    assert served["totals_source"] == "preagg"
    assert served["range"]["timezone_source"] == "vietnam"
    assert served["range"]["timezone"] == "Asia/Ho_Chi_Minh"


def test_all_shops_preagg_totals_equal_the_sum_of_per_shop_engine_totals(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    """跨店对拍：预聚合全店 totals = 各店单独走引擎之和（店铺本地日）。

    引擎的全店、单店与预聚合统一越南日界，EARLY_AT 的两单均落在相同窗口内。
    """

    with Session(db_engine) as session:
        other_spu_pk = _seed_spu(session, shop_pk=env["idle_pk"])
        session.commit()

    with Session(db_engine) as session:
        _seed_order_at(
            session,
            shop_pk=env["shop_pk"],
            spu_pk=env["spu_pk"],
            key="early",
            at=EARLY_AT,
        )
        _seed_order_at(
            session,
            shop_pk=env["idle_pk"],
            spu_pk=other_spu_pk,
            key="early2",
            at=EARLY_AT,
        )
        _seed_ad(session, seller=SELLER, day=DAY_A)
        _seed_ad(session, seller=IDLE_SELLER, day=DAY_A)
        session.commit()

    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    preagg = _payload(db_engine, shop_pk=None, start_date=DAY_A, end_date=DAY_B)
    assert preagg["totals_source"] == "preagg"

    # 引擎现算路径：关掉预聚合开关（整窗回退，不混合）。
    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    per_shop = [
        _payload(db_engine, shop_pk=shop_pk, start_date=DAY_A, end_date=DAY_B)
        for shop_pk in _authorized_shop_pks(env)
    ]
    engine_all = _payload(
        db_engine, shop_pk=None, start_date=DAY_A, end_date=DAY_B
    )

    for key in ("gmv", "sales", "net_revenue", "net_profit", "ad_spend"):
        expected = sum(
            (Decimal(shop["totals"][key]) for shop in per_shop), Decimal(0)
        )
        assert abs(Decimal(preagg["totals"][key]) - expected) <= Decimal("0.0001")
    assert preagg["totals"]["order_count"] == sum(
        shop["totals"]["order_count"] for shop in per_shop
    )
    assert preagg["totals"]["spu_count"] == sum(
        shop["totals"]["spu_count"] for shop in per_shop
    )

    # Cross-shop live reads and preaggregation now share Vietnam midnight.
    assert engine_all["totals"]["order_count"] == preagg["totals"]["order_count"] == 2
    assert Decimal(engine_all["totals"]["gmv"]) == Decimal(preagg["totals"]["gmv"])
