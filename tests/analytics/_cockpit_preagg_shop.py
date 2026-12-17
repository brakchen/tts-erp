"""驾驶舱预聚合读侧测试：店铺级与全店口径、回退与 ROI 一致性 — 由 test_cockpit_preagg_read.py 无损拆分而来。"""


from __future__ import annotations


from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from tests.analytics.test_bi_preagg import (
    _seed_ad,
    _seed_spu,
)
from tts_erp_v2.analytics import bi_preagg
from tts_erp_v2.analytics import cockpit as cockpit_mod


from tests.analytics._cockpit_preagg_shared import (
    DAY_A,
    DAY_B,
    FROZEN_NOW,
    IDLE_SELLER,
    LATE_AT,
    MORNING_AT,
    SELLER,
    _assert_facts_match,
    _authorized_shop_pks,
    _expected_roi,
    _freeze,
    _payload,
    _run_job,
    _seed_order_at,
    _stored_day,
    _stored_shop_day,
)


def test_preagg_recent_days_advance_at_vietnam_midnight() -> None:
    midnight = datetime(2026, 12, 31, 17, tzinfo=UTC)
    span = timedelta(days=cockpit_mod._PREAGG_RECENT_DAYS)
    before = midnight - timedelta(microseconds=1)
    assert cockpit_mod._recent_report_start(before) == date(2026, 12, 31) - span
    assert cockpit_mod._recent_report_start(midnight) == date(2027, 1, 1) - span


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
