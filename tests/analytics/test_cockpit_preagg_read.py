"""驾驶舱读侧：店铺日级预聚合（``analytics.bi_shop_daily``）契约测试。

覆盖：
* 覆盖完整且快照新鲜时，series / shops / previous 读指标表，totals / top_spus 仍由
  利润引擎现算；
* 单店口径下预聚合值与现算路径逐字段一致；
* 单店和全店的现算及预聚合均按越南日界，``timezone_source`` 为 ``vietnam``；
* 窗口覆盖不全、快照过旧、开关关闭时整窗回退现算，不做混合；
* 零填充行不会把没有业务的店铺带进 shops，也不会把「不传日期」的有效区间撑大。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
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
# 18:00Z 在 Asia/Ho_Chi_Minh（UTC+7）是 DAY_A 当天的 01:00：它落在店铺本地日的
# 窗口里，却落在 UTC 日界的窗口之外（UTC 窗口从 2026-10-05T00:00Z 起）。
EARLY_AT = datetime(2026, 10, 4, 18, 0, tzinfo=UTC)


def test_preagg_recent_days_advance_at_vietnam_midnight() -> None:
    midnight = datetime(2026, 12, 31, 17, tzinfo=UTC)
    span = timedelta(days=cockpit_mod._PREAGG_RECENT_DAYS)
    before = midnight - timedelta(microseconds=1)
    assert cockpit_mod._recent_report_start(before) == date(2026, 12, 31) - span
    assert cockpit_mod._recent_report_start(midnight) == date(2027, 1, 1) - span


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
    assert served["range"]["timezone_source"] == "vietnam"
    assert served["previous"] is not None

    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    engine_payload = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert engine_payload["data_source"] == "engine"
    assert engine_payload["snapshot"] is None
    _assert_facts_match(served, engine_payload)


def test_all_shops_preagg_and_engine_share_the_vietnam_day(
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
    assert served["range"]["timezone_source"] == "vietnam"
    assert served["range"]["timezone"] == "Asia/Ho_Chi_Minh"
    served_gmv = {point["date"]: point["gmv"] for point in served["series"]}
    assert Decimal(served_gmv["2026-10-06"]) > 0
    assert Decimal(served_gmv["2026-10-05"]) == 0

    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    engine_payload = _payload(
        db_engine, shop_pk=None, start_date=DAY_A, end_date=DAY_B
    )
    assert engine_payload["range"]["timezone_source"] == "vietnam"
    engine_gmv = {point["date"]: point["gmv"] for point in engine_payload["series"]}
    assert Decimal(engine_gmv["2026-10-05"]) == 0
    assert Decimal(engine_gmv["2026-10-06"]) > 0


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
    assert served["range"]["timezone_source"] == "vietnam"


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

def test_preagg_series_roi_and_net_profit_come_from_the_same_metric_rows(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    """预聚合路径：net_profit 与四个 ROI 出自同一批指标行（同一日界）。"""
    with Session(db_engine) as session:
        _seed_order_at(
            session,
            shop_pk=env["shop_pk"],
            spu_pk=env["spu_pk"],
            key="a",
            at=MORNING_AT,
        )
        _seed_ad(session, seller=SELLER, day=DAY_A)
        session.commit()

    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    served = _payload(db_engine, shop_pk=None, start_date=DAY_A, end_date=DAY_B)
    assert served["data_source"] == "preagg"
    for point in served["series"]:
        day = date.fromisoformat(point["date"])
        stored = _stored_day(db_engine, _authorized_shop_pks(env), day)
        expected = cockpit_mod._roi_from_components(
            day=day,
            nc_prime_cny=stored["nc_prime"],
            spend_cny=stored["spend"],
            cogs_kept_cny=stored["cogs_kept"],
            ad_gmv_cny=stored["ad_gmv"],
            ad_max_spend_cny=stored["ad_max_spend"],
        )
        # 净利与四个 ROI 出自同一批指标行，所以是同一个日界。
        assert point["net_profit"] == cockpit_mod._money(stored["net_profit"])
        assert point["roi_real"] == cockpit_mod._money(expected.roi_real)
        assert point["roi_breakeven"] == cockpit_mod._money(expected.roi_breakeven)
        assert point["ad_system_actual_roi"] == cockpit_mod._money(
            expected.ad_system_actual_roi
        )
        assert point["ad_system_breakeven_roi"] == cockpit_mod._money(
            expected.ad_system_breakeven_roi
        )
        # 没有广告消耗的一天四个 ROI 都是 null。
        if stored["spend"] == 0:
            assert point["roi_real"] is None
            assert point["roi_breakeven"] is None
            assert point["ad_system_actual_roi"] is None


def test_all_shops_roi_sums_the_components_across_shops(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    """全店口径：四个 ROI 先对分量求和再相除，不是各店比值的平均。"""
    with Session(db_engine) as session:
        spu_b = _seed_spu(session, shop_pk=env["idle_pk"])
        _seed_order_at(
            session,
            shop_pk=env["shop_pk"],
            spu_pk=env["spu_pk"],
            key="a",
            at=MORNING_AT,
            quantity=1,
        )
        _seed_order_at(
            session,
            shop_pk=env["idle_pk"],
            spu_pk=spu_b,
            key="b",
            at=MORNING_AT,
            quantity=10,
        )
        _seed_ad(session, seller=SELLER, day=DAY_A, spend="10")
        _seed_ad(session, seller=IDLE_SELLER, day=DAY_A, spend="30")
        session.commit()

    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    served = _payload(db_engine, shop_pk=None, start_date=DAY_A, end_date=DAY_B)
    assert served["data_source"] == "preagg"
    point = {item["date"]: item for item in served["series"]}[DAY_A.isoformat()]
    stored = _stored_day(db_engine, _authorized_shop_pks(env), DAY_A)
    assert stored["spend"] != 0

    # 先求和再相除。
    assert point["roi_real"] == cockpit_mod._money(stored["nc_prime"] / stored["spend"])

    # 不是各店比值的平均。
    shop_roi = _expected_roi(_stored_shop_day(db_engine, env["shop_pk"], DAY_A), DAY_A)
    other_roi = _expected_roi(_stored_shop_day(db_engine, env["idle_pk"], DAY_A), DAY_A)
    assert shop_roi.roi_real != other_roi.roi_real
    average = (shop_roi.roi_real + other_roi.roi_real) / Decimal(2)
    assert point["roi_real"] != cockpit_mod._money(average)


def _seed_single_order(db_engine: Engine, env: dict) -> None:
    """One paid order on the first day of the window."""
    with Session(db_engine) as session:
        _seed_order_at(
            session,
            shop_pk=env["shop_pk"],
            spu_pk=env["spu_pk"],
            key="spu",
            at=MORNING_AT,
        )
        _seed_ad(session, seller=SELLER, day=DAY_A)
        session.commit()


def test_totals_and_top_spus_match_the_engine_path(
    db_engine: Engine, env: dict, monkeypatch
) -> None:
    """预聚合可用时 totals / top_spus 与引擎现算逐字段一致。

    集合语义：totals 覆盖宽集合（全部状态），top_spus 只来自在售集合——与
    窗口 read_overview 完全一致。
    """

    _seed_single_order(db_engine, env)
    _freeze(monkeypatch, FROZEN_NOW)
    assert _run_job(db_engine).skipped is False

    served = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert served["totals_source"] == "preagg"

    # 引擎现算路径：关掉预聚合开关（整窗回退，不混合）。
    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    engine = _payload(
        db_engine, shop_pk=env["shop_pk"], start_date=DAY_A, end_date=DAY_B
    )
    assert engine["totals_source"] == "engine"

    assert served["totals"] == engine["totals"]
    assert served["top_spus"] == engine["top_spus"]
    assert served["totals"]["spu_count"] == engine["totals"]["spu_count"]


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
