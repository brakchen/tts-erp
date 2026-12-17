"""驾驶舱接口契约与页面路由测试 — 由 test_bi_cockpit.py 无损拆分而来。"""


from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api._cockpit_shared import (
    ROI_FIELDS,
    SELLER,
    SPU_ID,
    USD_CNY,
    VND_PER_CNY,
    _engine_daily_roi,
    _engine_window_roi,
    _roi_wire,
    _seed_ad,
    _seed_cancelled_full_loss,
    _seed_fx,
    _seed_order,
    _seed_shop,
    _seed_spu,
    m2,
    money,
    same_number,
    same_ratio,
)
from tests.api.test_frontend_pages import _bootstrap
from tts_erp_v2.analytics.spu_profitability import (
    consistent_read_snapshot,
)


def test_cockpit_reconciles_totals_series_and_previous_window(
    api_client, readonly_key, seeded, db_engine
):
    response = api_client.get(
        "/v2/bi/cockpit",
        params={
            "shop_pk": seeded["shop_pk"],
            "start_date": "2026-09-01",
            "end_date": "2026-09-01",
        },
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200, response.text
    payload = response.json()

    assert payload["range"] == {
        "start": "2026-09-01",
        "end": "2026-09-01",
        "days": 1,
        "preset": "custom",
        "timezone": "Asia/Ho_Chi_Minh",
        "timezone_source": "vietnam",
        "previous_start": "2026-08-31",
        "previous_end": "2026-08-31",
    }
    assert payload["scope"] == {"shop_pk": seeded["shop_pk"], "shop_count": 1}

    expected_gmv = money(Decimal(1_000_000) / VND_PER_CNY)
    expected_spend = money(Decimal(10) * USD_CNY)
    expected_roi = _roi_wire(
        _engine_daily_roi(
            db_engine, shop_pk=seeded["shop_pk"], day=date(2026, 9, 1)
        )
    )
    assert payload["series"] == [
        {
            "date": "2026-09-01",
            "gmv": expected_gmv,
            "order_count": 1,
            "ad_spend": expected_spend,
            "net_profit": payload["totals"]["net_profit"],
            **expected_roi,
        }
    ]
    # 单日窗口:按天 ROI 与驾驶舱同窗口 totals 一致。
    assert payload["series"][0]["roi_real"] == payload["totals"]["roi_real"]
    assert payload["totals"]["gmv"] == expected_gmv
    assert payload["totals"]["ad_spend"] == expected_spend
    assert payload["totals"]["order_count"] == 1
    assert payload["totals"]["spu_count"] == 1

    assert payload["previous"] == {
        "gmv": money(Decimal(250_000) / VND_PER_CNY),
        "order_count": 1,
        "ad_spend": money(Decimal(5) * USD_CNY),
    }
    assert payload["shops"] == [
        {
            "shop_pk": seeded["shop_pk"],
            "shop_id": SELLER,
            "account_name": "TEST 驾驶舱店铺",
            "shop_alias": None,
            "region": "VN",
            "gmv": expected_gmv,
            "order_count": 1,
            "ad_spend": expected_spend,
        }
    ]
    top = payload["top_spus"][0]
    assert top["spu_pk"] == seeded["spu_pk"]
    assert top["spu_id"] == SPU_ID
    assert top["shop_pk"] == seeded["shop_pk"]
    assert top["order_count"] == 1
    assert payload["currency"]["display"] == "CNY"


def test_cockpit_daily_net_profit_includes_full_loss_cancellation(
    api_client, readonly_key, seeded, db_engine
):
    with Session(db_engine) as session:
        _seed_cancelled_full_loss(
            session,
            shop_pk=seeded["shop_pk"],
            spu_pk=seeded["spu_pk"],
            order_id="TEST_COCKPIT_FULL_LOSS",
            at=datetime(2026, 9, 2, 8, 0, tzinfo=UTC),
        )
        session.commit()

    response = api_client.get(
        "/v2/bi/cockpit",
        params={
            "shop_pk": seeded["shop_pk"],
            "start_date": "2026-09-01",
            "end_date": "2026-09-02",
        },
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    series = {point["date"]: point for point in payload["series"]}
    assert series["2026-09-02"]["net_profit"] == "-40.0000"
    total = sum(
        (Decimal(point["net_profit"]) for point in payload["series"]), Decimal(0)
    )
    assert money(total) == payload["totals"]["net_profit"]


def test_cockpit_profit_basis_matches_comparison_with_cancelled_loss_and_ads(
    api_client, readonly_key, seeded, db_engine, monkeypatch,
):
    from tts_erp_v2.analytics import cockpit

    @contextmanager
    def september_snapshot(session):
        with consistent_read_snapshot(session):
            yield datetime(2026, 9, 1, 9, tzinfo=UTC)

    monkeypatch.setattr(cockpit, "consistent_read_snapshot", september_snapshot)
    pk = seeded["shop_pk"]
    with Session(db_engine) as session:
        session.execute(text("UPDATE commerce.shops SET shop_alias='3店-TEST' WHERE id=:pk"), {"pk": pk})
        _seed_cancelled_full_loss(
            session, shop_pk=pk, spu_pk=seeded["spu_pk"],
            order_id="TEST_COCKPIT_ALIGNED_FULL_LOSS", at=datetime(2026, 9, 1, 8, tzinfo=UTC),
        )
        session.execute(text("""
            UPDATE plugin.ad_daily
            SET mixed_real_cost = 12, onsite_roi2_shopping_value = 100
            WHERE seller_id = :seller AND day = DATE '2026-09-01'
        """), {"seller": SELLER})
        session.commit()

    headers = {"X-API-Key": readonly_key}
    for period, bounds, sold_cost, ad_usd, gmv in (
        ("today", {"start_date": "2026-09-01", "end_date": "2026-09-01"}, 80, 12, 1000000),
        ("all", {}, 120, 17, 1250000),
    ):
        response = api_client.get("/v2/bi/shop-comparison", params={"period": period}, headers=headers)
        assert response.status_code == 200, response.text
        rows = response.json()["rows"]
        assert [row["shopPk"] for row in rows] == [None, pk]
        business = api_client.get("/v2/bi/business", params=bounds, headers=headers)
        assert business.status_code == 200, business.text
        panel = business.json()
        assert panel["comparison"]["rows"] == [
            {k: v for k, v in row.items() if k != "days"} for row in rows
        ]
        assert "top_spus" not in panel and "previous" not in panel
        assert panel["series"] and not panel["empty"]
        roi = api_client.get("/v2/bi/roi-daily", params=bounds, headers=headers)
        assert roi.status_code == 200, roi.text
        assert "roi_real" in roi.json()["series"][0]
        for row in rows:
            current = row["current"]
            spend = ad_usd * USD_CNY
            net_revenue = Decimal(gmv) * Decimal("0.692") / VND_PER_CNY
            assert Decimal(current["procurement"]) == sold_cost
            assert Decimal(current["cost"]) == sold_cost + 40 + spend
            expected_profit = money(net_revenue - sold_cost - 40 - spend)
            assert money(Decimal(current["profit"])) == expected_profit
            params = {"profit_basis": "shop_comparison", **bounds}
            if row["shopPk"] is not None:
                params["shop_pk"] = row["shopPk"]
            dashboard = api_client.get("/v2/bi/cockpit", params=params, headers=headers)
            assert dashboard.status_code == 200, dashboard.text
            old = dashboard.json()
            assert old["totals"]["net_profit"] == expected_profit
            assert old["totals"]["net_revenue"] == money(net_revenue)
            assert old["totals"]["ad_spend"] == money(spend)
            trend = {point["date"]: point["net_profit"] for point in old["series"]}
            assert trend["2026-09-01"] == money(Decimal(row["days"][-1]["values"]["profit"]))


def test_cockpit_daily_roi_matches_the_window_totals_and_the_spu_roi_endpoint(
    api_client, readonly_key, db_engine
):
    """按天四个 ROI 与驾驶舱同窗口 totals、spu-roi 同店铺同日 totals 同口径。

    覆盖三类日子:有广告消耗、无广告消耗(四个 ROI 全 null)、有严格全损。
    店铺里还有一个已停用但当日仍有销售的 SPU:目录过滤只作用于明细行,
    大盘 totals(驾驶舱与 spu-roi)都要把它算进去。
    """
    _seed_fx(db_engine)
    seller = "TEST_COCKPIT_ROI"
    spu_id = "TEST_COCKPIT_ROI_SPU"
    deactivated_spu = "TEST_COCKPIT_ROI_DEACTIVATED"
    with Session(db_engine) as session:
        shop_pk = _seed_shop(session, seller=seller)
        spu_pk = _seed_spu(session, shop_pk, spu_id=spu_id)
        deactivated_pk = _seed_spu(
            session, shop_pk, spu_id=deactivated_spu, status="DEACTIVATE"
        )
        # 有广告消耗的一天。
        _seed_order(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_COCKPIT_ROI_ORDER_AD",
            at=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
            qty="2",
            unit_price="500000",
        )
        _seed_ad(
            session,
            day=date(2026, 9, 1),
            spend="10",
            seller=seller,
            product=spu_id,
        )
        # 已停用但当日仍有销售的 SPU:不进明细行,但进大盘 totals。
        _seed_order(
            session,
            shop_pk=shop_pk,
            spu_pk=deactivated_pk,
            order_id="TEST_COCKPIT_ROI_ORDER_DEACTIVATED",
            at=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
            qty="1",
            unit_price="500000",
        )
        # 没有广告消耗的一天:四个 ROI 全部无解。
        _seed_order(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_COCKPIT_ROI_ORDER_NO_AD",
            at=datetime(2026, 9, 2, 8, 0, tzinfo=UTC),
            qty="1",
            unit_price="300000",
        )
        # 有严格全损的一天:全损成本进 ROI 分子。
        _seed_order(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_COCKPIT_ROI_ORDER_FULL_LOSS",
            at=datetime(2026, 9, 3, 8, 0, tzinfo=UTC),
            qty="1",
            unit_price="200000",
        )
        _seed_cancelled_full_loss(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_COCKPIT_ROI_FULL_LOSS",
            at=datetime(2026, 9, 3, 8, 0, tzinfo=UTC),
        )
        _seed_ad(
            session,
            day=date(2026, 9, 3),
            spend="5",
            seller=seller,
            product=spu_id,
        )
        session.commit()

    headers = {"X-API-Key": readonly_key}
    points: dict[str, dict] = {}
    bodies: dict[str, dict] = {}
    # 每天的大盘 SPU 数与订单数:大盘 SPU 数按店铺全部 SPU 计(不按活动裁剪),
    days = (
    # 订单数仍随当天有单的 SPU 变化。
        (date(2026, 9, 1), 2, 2),
        (date(2026, 9, 2), 2, 1),
        (date(2026, 9, 3), 2, 1),
    )
    for day, expected_spus, expected_orders in days:
        cockpit = api_client.get(
            "/v2/bi/cockpit",
            params={
                "shop_pk": shop_pk,
                "start_date": day.isoformat(),
                "end_date": day.isoformat(),
            },
            headers=headers,
        )
        assert cockpit.status_code == 200, cockpit.text
        payload = cockpit.json()
        assert [point["date"] for point in payload["series"]] == [day.isoformat()]
        point = payload["series"][0]
        points[day.isoformat()] = point

        roi = api_client.get(
            "/v2/analytics/spu-roi",
            params={
                "shop_pk": shop_pk,
                "w_start": day.isoformat(),
                "w_end": day.isoformat(),
                "profit_basis": "model",
                "listed_only": "true",
            },
            headers=headers,
        )
        assert roi.status_code == 200, roi.text
        roi_body = roi.json()
        roi_totals = roi_body["totals"]
        bodies[day.isoformat()] = roi_body

        # 口径一致:按天四个 ROI 与驾驶舱同窗口 totals 逐项精确相等。
        daily_roi = _engine_daily_roi(db_engine, shop_pk=shop_pk, day=day)
        window_roi = _engine_window_roi(db_engine, shop_pk=shop_pk, day=day)
        for field in ROI_FIELDS:
            assert daily_roi[field] == window_roi[field], field

        # 驾驶舱只做序列化:四个 ROI 就是引擎按天结果的 4 位小数渲染。
        expected_roi = _roi_wire(daily_roi)
        for field in ROI_FIELDS:
            assert point[field] == expected_roi[field], field
        # 驾驶舱自己的同窗口 totals 与按天 ROI 一致。
        assert point["roi_real"] == payload["totals"]["roi_real"]

        # spu-roi 的同日 totals 是同一个数(它按 2 位小数显示)。
        for field in ROI_FIELDS:
            expected = window_roi[field]
            assert roi_totals[field] == (
                None if expected is None else m2(expected)
            ), field
        # 跨接口:按天四个 ROI 与 spu-roi 同店铺同日 totals 逐项相等。
        for field in ROI_FIELDS:
            assert same_ratio(point[field], roi_totals[field]), field

        # 显式勾选已上架时只过滤明细，大盘 totals 两边仍含已停用 SPU。
        assert roi_body["total"] == 1
        assert roi_totals["row_count"] == expected_spus
        assert payload["totals"]["spu_count"] == expected_spus
        assert payload["totals"]["order_count"] == expected_orders
        assert roi_totals["order_count"] == expected_orders

    # 明细行数与大盘 SPU 数可以不同:已停用 SPU 不进明细行,进大盘口径。
    first = bodies["2026-09-01"]
    assert first["total"] == 1
    assert first["totals"]["row_count"] == 2
    # 大盘 ROI 覆盖窗口内有活动的全部 SPU,不是明细行的加总。
    assert Decimal(first["items"][0]["roi_real"]) != Decimal(
        first["totals"]["roi_real"]
    )

    # 有广告消耗的那天:四个 ROI 都有值。
    with_ad = points["2026-09-01"]
    assert with_ad["roi_real"] is not None
    assert with_ad["roi_breakeven"] is not None
    assert with_ad["ad_system_actual_roi"] is not None
    # 没有广告消耗的那天:四个 ROI 全是 null。
    without_ad = points["2026-09-02"]
    for field in ROI_FIELDS:
        assert without_ad[field] is None
    # 严格全损那天:保本 ROI 的分母不大于 0,按公式无解。
    full_loss = points["2026-09-03"]
    assert full_loss["roi_real"] is not None
    assert full_loss["roi_breakeven"] is None


def test_cockpit_daily_roi_is_null_on_a_day_without_facts(
    api_client, readonly_key, seeded
):
    """没有事实的那天,驾驶舱照样给一个点,四个 ROI 全是 null。"""
    response = api_client.get(
        "/v2/bi/cockpit",
        params={
            "shop_pk": seeded["shop_pk"],
            "start_date": "2026-08-30",
            "end_date": "2026-09-01",
        },
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert [point["date"] for point in payload["series"]] == [
        "2026-08-30",
        "2026-08-31",
        "2026-09-01",
    ]
    gap = payload["series"][0]
    assert gap["order_count"] == 0
    assert gap["gmv"] == "0.0000"
    assert gap["ad_spend"] == "0.0000"
    assert gap["net_profit"] == "0.0000"
    for field in ROI_FIELDS:
        assert gap[field] is None


def test_cockpit_all_shops_uses_the_engine_vietnam_window(api_client, readonly_key, seeded):
    response = api_client.get(
        "/v2/bi/cockpit",
        params={"start_date": "2026-09-01", "end_date": "2026-09-01"},
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["range"]["timezone"] == "Asia/Ho_Chi_Minh"
    assert payload["range"]["timezone_source"] == "vietnam"
    assert payload["scope"]["shop_pk"] is None
    assert payload["scope"]["shop_count"] == 1
    assert payload["series"][0]["order_count"] == 1


def test_cockpit_accepts_open_and_long_windows(api_client, readonly_key, seeded):
    headers = {"X-API-Key": readonly_key}
    half_open = api_client.get(
        "/v2/bi/cockpit",
        params={"shop_pk": seeded["shop_pk"], "start_date": "2026-09-01"},
        headers=headers,
    )
    assert half_open.status_code == 200, half_open.text
    half_open_payload = half_open.json()
    assert half_open_payload["range"]["preset"] == "custom"
    assert half_open_payload["range"]["start"] == "2026-09-01"
    assert half_open_payload["range"]["end"] == "2026-09-01"
    assert half_open_payload["previous"] is None
    assert half_open_payload["totals"]["order_count"] == 1

    oversized = api_client.get(
        "/v2/bi/cockpit",
        params={
            "shop_pk": seeded["shop_pk"],
            "start_date": "2024-01-01",
            "end_date": "2026-09-01",
        },
        headers=headers,
    )
    assert oversized.status_code == 200, oversized.text
    oversized_payload = oversized.json()
    assert oversized_payload["range"]["days"] == (
        date(2026, 9, 1) - date(2024, 1, 1)
    ).days + 1
    assert oversized_payload["totals"]["order_count"] == 2

    reversed_window = api_client.get(
        "/v2/bi/cockpit",
        params={"start_date": "2026-09-02", "end_date": "2026-09-01"},
        headers=headers,
    )
    assert reversed_window.status_code == 422
    assert api_client.get("/v2/bi/cockpit").status_code == 401


def test_cockpit_without_dates_covers_full_history(api_client, readonly_key, seeded):
    response = api_client.get(
        "/v2/bi/cockpit",
        params={"shop_pk": seeded["shop_pk"]},
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["range"]["preset"] == "all"
    assert payload["range"]["start"] == "2026-08-31"
    assert payload["range"]["end"] == "2026-09-01"
    assert payload["range"]["days"] == 2
    assert payload["range"]["previous_start"] is None
    assert payload["range"]["previous_end"] is None
    assert payload["previous"] is None
    assert [point["date"] for point in payload["series"]] == [
        "2026-08-31",
        "2026-09-01",
    ]
    assert payload["totals"]["order_count"] == 2


def test_cockpit_totals_match_spu_roi_default_for_a_deactivated_spu(
    api_client, readonly_key, db_engine
):
    """驾驶舱与 spu-roi 默认请求必须算出同一份大盘。

    店铺里有一个已停用但当日仍有销售的 SPU，SPU ROI 默认明细包含它；
    驾驶舱与 SPU ROI 的 totals 均包含它，且逐项精确相等。
    """
    _seed_fx(db_engine)
    seller = "TEST_COCKPIT_ALIGNED"
    active_spu = "TEST_COCKPIT_ALIGNED_ACTIVE"
    deactivated_spu = "TEST_COCKPIT_ALIGNED_DEACTIVATED"
    with Session(db_engine) as session:
        shop_pk = _seed_shop(session, seller=seller)
        active_pk = _seed_spu(session, shop_pk, spu_id=active_spu)
        deactivated_pk = _seed_spu(
            session, shop_pk, spu_id=deactivated_spu, status="DEACTIVATE"
        )
        _seed_order(
            session,
            shop_pk=shop_pk,
            spu_pk=active_pk,
            order_id="TEST_COCKPIT_ALIGNED_ORDER_ACTIVE",
            at=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
            qty="2",
            unit_price="500000",
        )
        _seed_order(
            session,
            shop_pk=shop_pk,
            spu_pk=deactivated_pk,
            order_id="TEST_COCKPIT_ALIGNED_ORDER_DEACTIVATED",
            at=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
            qty="1",
            unit_price="500000",
        )
        _seed_ad(
            session,
            day=date(2026, 9, 1),
            spend="10",
            seller=seller,
            product=active_spu,
        )
        session.commit()

    cockpit = api_client.get(
        "/v2/bi/cockpit",
        params={
            "shop_pk": shop_pk,
            "start_date": "2026-09-01",
            "end_date": "2026-09-01",
        },
        headers={"X-API-Key": readonly_key},
    )
    assert cockpit.status_code == 200, cockpit.text
    cockpit_totals = cockpit.json()["totals"]

    roi = api_client.get(
        "/v2/analytics/spu-roi",
        params={
            "shop_pk": shop_pk,
            "w_start": "2026-09-01",
            "w_end": "2026-09-01",
            "profit_basis": "model",
        },
        headers={"X-API-Key": readonly_key},
    )
    assert roi.status_code == 200, roi.text
    roi_body = roi.json()
    roi_totals = roi_body["totals"]

    # 默认 SPU 搜索不按状态裁剪，整店大盘仍覆盖有活动的全部 SPU。
    assert {item["spu_id"] for item in roi_body["items"]} == {
        active_spu, deactivated_spu
    }
    assert cockpit_totals["spu_count"] == 2
    assert cockpit_totals["order_count"] == 2

    assert same_number(cockpit_totals["gmv"], roi_totals["gmv"])
    assert same_number(cockpit_totals["sales"], roi_totals["sales"])
    assert same_number(cockpit_totals["net_revenue"], roi_totals["net_revenue"])
    # 固定 V2（#14）：spu-roi 的 net_profit 是 V15 模型预测；驾驶舱同口径对照的是当前口径净利润。
    assert same_number(cockpit_totals["net_profit"], roi_totals["current_net_profit"])
    assert same_number(cockpit_totals["ad_spend"], roi_totals["spend"])
    # roi_real 的显示精度两个接口不同(驾驶舱 4 位、spu-roi 2 位),
    # 同一个数在两边必然被舍入到不同位数。
    assert same_ratio(cockpit_totals["roi_real"], roi_totals["roi_real"])
    assert same_number(cockpit_totals["refund_rate"], roi_totals["refund_rate"])
    assert cockpit_totals["order_count"] == roi_totals["order_count"]
    assert cockpit_totals["spu_count"] == roi_totals["row_count"]


def test_cockpit_page_renders_through_the_react_renderer(api_client, readonly_key, release):
    response = api_client.get(
        "/v2/pages/bi-cockpit", headers={"X-API-Key": readonly_key}
    )
    assert response.status_code == 200, response.text
    assert _bootstrap(response.text)["pageId"] == "bi-cockpit"
