"""Contract tests for ``GET /v2/bi/cockpit`` and the cockpit page route.

The cockpit deliberately owns no new financial formula: window totals come from
the SPU profitability engine and the daily series reuses the same paid-order
and product-level ad facts. These tests pin that reconciliation, the shop /
all-shops timezone split, and the request validation.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop
from tests.api.test_frontend_pages import _bootstrap
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    RowView,
    consistent_read_snapshot,
    read_daily_roi_in_snapshot,
    read_overview_in_snapshot,
)
from tts_erp_v2.db.models import ChannelAccount

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

SELLER = "TEST_COCKPIT_SHOP"
SPU_ID = "TEST_COCKPIT_SPU"
USD_VND = Decimal(26330)
USD_CNY = Decimal("6.7686473")
VND_PER_CNY = USD_VND / USD_CNY
Q4 = Decimal("0.0001")
FX_TS = "2098-01-01T00:00:00+00:00"


def money(value: Decimal) -> str:
    return format(value.quantize(Q4, rounding=ROUND_HALF_UP), "f")


def same_number(left: str | None, right: str | None) -> bool:
    """两个接口的金额都是 4 位小数字符串,按 Decimal 精确比较。"""
    if left is None or right is None:
        return left is None and right is None
    return Decimal(left) == Decimal(right)


# 驾驶舱的四个按天 ROI 字段。
ROI_FIELDS = (
    "roi_real",
    "roi_breakeven",
    "ad_system_actual_roi",
    "ad_system_breakeven_roi",
)
# spu-roi 的比率显示精度是 2 位小数,驾驶舱是 4 位小数。
Q2 = Decimal("0.01")


def m2(value: Decimal) -> str:
    """spu-roi 的比率显示精度:2 位小数。"""
    return format(value.quantize(Q2, rounding=ROUND_HALF_UP), "f")


def same_ratio(left: str | None, right: str | None) -> bool:
    """两个接口的比率显示精度不同(驾驶舱 4 位、spu-roi 2 位)。

    同一个数在两边必然被舍入到不同位数,所以按 spu-roi 的显示精度比较,
    不放宽容差;null 只与 null 相等。
    """
    if left is None or right is None:
        return left is None and right is None
    return Decimal(left).quantize(Q2, rounding=ROUND_HALF_UP) == Decimal(right)


def _engine_daily_roi(
    db_engine, *, shop_pk: int, day: date
) -> dict[str, Decimal | None]:
    """引擎按天 ROI 的原始值(Decimal 或 None)。

    驾驶舱只做序列化,测试拿引擎读数当期望值,而不是拿接口响应当期望值。
    """
    scope = ProfitScope(shop_pk=shop_pk, start_date=day, end_date=day)
    with (
        Session(db_engine) as session,
        consistent_read_snapshot(session) as calculated_at,
    ):
        rows = read_daily_roi_in_snapshot(
            session, scope=scope, calculated_at=calculated_at
        )
    row = next((item for item in rows if item.day == day), None)
    if row is None:
        return {field: None for field in ROI_FIELDS}
    return {
        "roi_real": row.roi_real,
        "roi_breakeven": row.roi_breakeven,
        "ad_system_actual_roi": row.ad_system_actual_roi,
        "ad_system_breakeven_roi": row.ad_system_breakeven_roi,
    }


def _engine_window_roi(
    db_engine, *, shop_pk: int, day: date
) -> dict[str, Decimal | None]:
    """驾驶舱同窗口 totals 的四个 ROI(引擎窗口读的原始值)。

    驾驶舱的窗口 totals 来自同一个引擎窗口读;按天 ROI 必须与它逐项相等。
    """
    scope = ProfitScope(shop_pk=shop_pk, start_date=day, end_date=day)
    with (
        Session(db_engine) as session,
        consistent_read_snapshot(session) as calculated_at,
    ):
        overview = read_overview_in_snapshot(
            session,
            scope=scope,
            view=RowView(limit=1),
            calculated_at=calculated_at,
        )
    totals = overview.totals
    return {
        "roi_real": totals.roi_real,
        "roi_breakeven": totals.roi_breakeven,
        "ad_system_actual_roi": totals.ad_system_actual_roi,
        "ad_system_breakeven_roi": totals.ad_system_breakeven_roi,
    }


def _roi_wire(values: dict[str, Decimal | None]) -> dict[str, str | None]:
    """四个 ROI 按驾驶舱的 4 位小数约定序列化。"""
    return {
        field: (None if values[field] is None else money(values[field]))
        for field in ROI_FIELDS
    }


@pytest.fixture(autouse=True)
def _wipe_cockpit_rows(db_engine, _isolate_state):
    _wipe(db_engine)
    yield
    _wipe(db_engine)


def _wipe(db_engine) -> None:
    with db_engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM finance.settlement_transactions WHERE external_transaction_id = 'TEST_COCKPIT_TRANSACTION'"
        ))
        conn.execute(text(
            "DELETE FROM finance.settlement_statements WHERE external_statement_id = 'TEST_COCKPIT_STATEMENT'"
        ))
        conn.execute(
            text(
                "DELETE FROM fulfillment.tracking_events WHERE shipment_id IN ("
                " SELECT id FROM fulfillment.shipments WHERE order_pk IN ("
                "  SELECT id FROM commerce.sales_orders WHERE shop_pk IN ("
                "   SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%')))"
            )
        )
        conn.execute(
            text(
                "DELETE FROM fulfillment.shipments WHERE order_pk IN ("
                " SELECT id FROM commerce.sales_orders WHERE shop_pk IN ("
                "  SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'))"
            )
        )
        conn.execute(
            text(
                "DELETE FROM commerce.sales_order_lines WHERE order_pk IN ("
                " SELECT id FROM commerce.sales_orders WHERE shop_pk IN ("
                "  SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'))"
            )
        )
        conn.execute(text(
            "DELETE FROM commerce.products_sku WHERE sku_id = 'TEST_COCKPIT_SKU'"
        ))
        conn.execute(
            text(
                "DELETE FROM commerce.sales_orders WHERE shop_pk IN ("
                " SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%')"
            )
        )
        conn.execute(
            text("DELETE FROM plugin.ad_daily WHERE seller_id LIKE 'TEST_%'")
        )
        conn.execute(
            text(
                "DELETE FROM fx.exchange_rate_snapshots "
                "WHERE base_code = 'USD' AND upstream_last_update = :ts"
            ),
            {"ts": FX_TS},
        )


def _seed_fx(db_engine) -> None:
    with db_engine.begin() as conn:
        snapshot_id = conn.execute(
            text(
                "INSERT INTO fx.exchange_rate_snapshots "
                "(base_code, upstream_last_update, next_update_at, fetched_at, rates_count) "
                "VALUES ('USD', :ts, :next, now(), 3) RETURNING id"
            ),
            {"ts": FX_TS, "next": "2098-01-02T00:00:00+00:00"},
        ).scalar_one()
        for code, rate in (("USD", "1"), ("VND", str(USD_VND)), ("CNY", str(USD_CNY))):
            conn.execute(
                text(
                    "INSERT INTO fx.exchange_rates "
                    "(snapshot_id, base_code, target_code, rate) "
                    "VALUES (:sid, 'USD', :code, :rate)"
                ),
                {"sid": snapshot_id, "code": code, "rate": rate},
            )


def _seed_shop(session: Session, *, seller: str = SELLER) -> int:
    shop = ChannelAccount(
        platform="tiktok", shop_id=seller, account_name="TEST 驾驶舱店铺", region="VN"
    )
    session.add(shop)
    session.flush()
    authorize_test_shop(session, shop.id, seller)
    return shop.id


def _seed_spu(
    session: Session, shop_pk: int, *, spu_id: str = SPU_ID, status: str = "ACTIVATE"
) -> int:
    return session.execute(
        text(
            "INSERT INTO commerce.products_spu "
            "(shop_pk, spu_id, title, status, main_image_url) "
            "VALUES (:shop, :spu, 'TEST 驾驶舱 SPU', :status, 'https://img.test/x.png') "
            "RETURNING id"
        ),
        {"shop": shop_pk, "spu": spu_id, "status": status},
    ).scalar_one()


def _seed_order(
    session: Session,
    *,
    shop_pk: int,
    spu_pk: int,
    order_id: str,
    at: datetime,
    qty: str,
    unit_price: str,
) -> None:
    order_pk = session.execute(
        text(
            "INSERT INTO commerce.sales_orders "
            "(shop_pk, order_id, status, currency, paid_at, order_time) "
            "VALUES (:shop, :oid, 'DELIVERED', 'VND', :at, :at) RETURNING id"
        ),
        {"shop": shop_pk, "oid": order_id, "at": at},
    ).scalar_one()
    session.execute(
        text(
            "INSERT INTO commerce.sales_order_lines "
            "(order_pk, external_line_id, spu_pk, quantity, unit_price, currency) "
            "VALUES (:order, :line, :spu, CAST(:qty AS numeric), "
            "CAST(:price AS numeric), 'VND')"
        ),
        {
            "order": order_pk,
            "line": f"{order_id}-line",
            "spu": spu_pk,
            "qty": qty,
            "price": unit_price,
        },
    )


def _seed_ad(
    session: Session,
    *,
    day: date,
    spend: str,
    seller: str = SELLER,
    product: str = SPU_ID,
) -> None:
    session.execute(
        text(
            "INSERT INTO plugin.ad_daily ("
            " seller_id, advertiser_id, campaign_id, product_id, endpoint, day,"
            " mixed_real_cost, onsite_roi2_shopping_sku, onsite_roi2_shopping_value,"
            " metrics_extra, created_at) VALUES ("
            " :seller, 'TEST_ADV', :campaign, :product,"
            " '/oec_ads/shopping/v1/oec/stat/post_product_list', :day,"
            " CAST(:spend AS numeric), 1, CAST(:gmv AS numeric), '{}'::jsonb, now()) "
            "ON CONFLICT ON CONSTRAINT uq_ad_daily DO UPDATE SET"
            " mixed_real_cost = EXCLUDED.mixed_real_cost, updated_at = now()"
        ),
        {
            "seller": seller,
            "campaign": f"TEST_CAMPAIGN_{day.isoformat()}",
            "product": product,
            "day": day,
            "spend": spend,
            "gmv": spend,
        },
    )


@pytest.fixture()
def seeded(db_engine):
    _seed_fx(db_engine)
    with Session(db_engine) as session:
        shop_pk = _seed_shop(session)
        spu_pk = _seed_spu(session, shop_pk)
        _seed_order(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_COCKPIT_ORDER_CURRENT",
            at=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
            qty="2",
            unit_price="500000",
        )
        _seed_order(
            session,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_COCKPIT_ORDER_PREVIOUS",
            at=datetime(2026, 8, 31, 8, 0, tzinfo=UTC),
            qty="1",
            unit_price="250000",
        )
        _seed_ad(session, day=date(2026, 9, 1), spend="10")
        _seed_ad(session, day=date(2026, 8, 31), spend="5")
        session.commit()
    return {"shop_pk": shop_pk, "spu_pk": spu_pk}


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




def _seed_cancelled_full_loss(
    session: Session, *, shop_pk: int, spu_pk: int, order_id: str, at: datetime
) -> None:
    order_pk = session.execute(
        text(
            "INSERT INTO commerce.sales_orders "
            "(shop_pk, order_id, status, currency, paid_at, order_time) "
            "VALUES (:shop, :oid, 'CANCELLED', 'VND', :at, :at) RETURNING id"
        ),
        {"shop": shop_pk, "oid": order_id, "at": at},
    ).scalar_one()
    session.execute(
        text(
            "INSERT INTO commerce.sales_order_lines "
            "(order_pk, external_line_id, spu_pk, quantity, unit_price, currency) "
            "VALUES (:order, :line, :spu, 1, CAST(300000 AS numeric), 'VND')"
        ),
        {"order": order_pk, "line": f"{order_id}-line", "spu": spu_pk},
    )
    shipment_pk = session.execute(
        text(
            "INSERT INTO fulfillment.shipments "
            "(order_pk, external_package_id, status) "
            "VALUES (:order, :package, 'DELIVERED') RETURNING id"
        ),
        {"order": order_pk, "package": f"{order_id}-package"},
    ).scalar_one()
    session.execute(
        text(
            "INSERT INTO fulfillment.tracking_events "
            "(shipment_id, external_event_key, action_code, event_at) "
            "VALUES (:shipment, :event, 80101, :at)"
        ),
        {"shipment": shipment_pk, "event": f"{order_id}-event", "at": at},
    )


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


def test_comparison_prices_variants_by_parent_and_defaults_missing_price(db_engine, seeded):
    from sqlalchemy import event

    from tts_erp_v2.analytics.shop_comparison import read_matrix

    observed = []

    def capture(_conn, _cur, statement, *_args):
        observed.append(statement)

    pk = seeded["shop_pk"]
    params = {"spu": seeded["spu_pk"]}
    shops = [{"shop_pk": pk, "shop_id": SELLER, "shop_alias": "3店-TEST", "account_name": "TEST"}]
    timestamp = datetime(2026, 9, 2, 8, tzinfo=UTC)
    with Session(db_engine) as sess:
        event.listen(sess.connection(), "before_cursor_execute", capture)
        sku = sess.execute(text("INSERT INTO commerce.products_sku (spu_pk, sku_id) "
                                "VALUES (:spu,'TEST_SKU') RETURNING id"), params).scalar_one()
        sess.execute(text("UPDATE commerce.sales_order_lines SET sku_pk=:sku WHERE spu_pk=:spu"),
                     {**params, "sku": sku})
        blue = sess.execute(text("INSERT INTO commerce.products_sku (spu_pk, sku_id) "
                                 "VALUES (:spu, 'TEST_BLUE') RETURNING id"), params).scalar_one()
        sess.execute(text("INSERT INTO commerce.sales_order_lines "
                          "(order_pk, external_line_id, sku_pk, spu_pk, quantity, unit_price, currency) "
                          "SELECT id, 'TEST_BLUE_LINE', :sku, :spu, 1, 500000, 'VND' "
                          "FROM commerce.sales_orders WHERE shop_pk=:shop "
                          "AND order_id='TEST_COCKPIT_ORDER_CURRENT'"), {**params, "sku": blue, "shop": pk})
        sess.execute(text("INSERT INTO procurement.manual_product_costs (spu_pk, unit_cost, currency) "
                          "VALUES (:spu, 25, 'CNY')"), params)
        result = read_matrix(sess, shops, "yesterday", timestamp)["rows"]
        assert [r["shopPk"] for r in result] == [None, pk]
        assert Decimal(result[0]["current"]["procurement"]) == Decimal(75)
        assert result[1]["current"]["orders"] == "1"
        assert Decimal(result[1]["days"][0]["values"]["profit"]) == Decimal(result[1]["current"]["profit"])
        sess.execute(text("UPDATE procurement.manual_product_costs SET valid_to=now() WHERE spu_pk=:spu"), params)
        missing = read_matrix(sess, shops, "yesterday", timestamp)["rows"][0]
        assert missing["current"]["orders"] == "1"
        assert Decimal(missing["current"]["procurement"]) == 120
        assert missing["missingPrices"] == missing["defaultPriceLines"] == 2
        assert money(
            Decimal(result[0]["current"]["profit"]) - Decimal(missing["current"]["profit"])
        ) == money(Decimal(45))
        assert not any("miaoshou.purchase_prices" in sql for sql in observed)


@pytest.mark.parametrize("has_sample", [True, False])
def test_comparison_missing_model_never_falls_back_to_mature_samples(
    db_engine, seeded, monkeypatch, has_sample
):
    from tests.api.test_spu_roi_api import _seed_case
    from tts_erp_v2.analytics import shop_comparison
    from tts_erp_v2.analytics.spu_profitability import _query_reader

    batches = []
    original = _query_reader.read_batch

    def capture(session, queries):
        if "projection" in queries and "report_day" in str(queries["projection"].statement):
            batches.append(len(queries))
        return original(session, queries)

    monkeypatch.setattr(_query_reader, "read_batch", capture)
    shop_pk, spu_pk = seeded["shop_pk"], seeded["spu_pk"]
    shops = [{"shop_pk": shop_pk, "shop_id": SELLER, "shop_alias": "3店-TEST", "account_name": "TEST"}]
    now = datetime(2026, 9, 2, 8, tzinfo=UTC)
    with Session(db_engine) as session:
        session.execute(text("UPDATE commerce.sales_orders SET status='IN_TRANSIT' WHERE shop_pk=:pk"), {"pk": shop_pk})
        for index in range(30):
            _seed_spu(session, shop_pk, spu_id=f"TEST_COCKPIT_NO_ACTIVITY_{index}")
        if has_sample:
            # A sample-only SPU and a multi-SPU order must not double-count
            # the two mature delivered orders (one kept, one full loss).
            other_spu = _seed_spu(session, shop_pk, spu_id="TEST_COCKPIT_SAMPLE_ONLY")
            for key in ("KEPT", "LOSS"):
                order_id = f"TEST_COCKPIT_SAMPLE_{key}"
                _seed_order(session, shop_pk=shop_pk, spu_pk=spu_pk, order_id=order_id,
                            at=datetime(2026, 8, 10, 8, tzinfo=UTC), qty="1", unit_price="100000")
                order_pk, line_pk = session.execute(text(
                    "SELECT o.id, l.id FROM commerce.sales_orders o JOIN commerce.sales_order_lines l "
                    "ON l.order_pk=o.id WHERE o.shop_pk=:pk AND o.order_id=:oid"
                ), {"pk": shop_pk, "oid": order_id}).one()
                if key == "KEPT":
                    session.execute(text(
                        "INSERT INTO commerce.sales_order_lines "
                        "(order_pk, external_line_id, spu_pk, quantity, unit_price, currency) "
                        "VALUES (:order, 'TEST_COCKPIT_SAMPLE_EXTRA', :spu, 1, 100000, 'VND')"
                    ), {"order": order_pk, "spu": other_spu})
                else:
                    _seed_case(session, shop_pk=shop_pk, order_pk=order_pk,
                               ext_case="TEST_COCKPIT_SAMPLE_REFUND", case_type="RETURN_AND_REFUND",
                               status="RETURN_OR_REFUND_REQUEST_COMPLETE",
                               lines=[(line_pk, "TEST_COCKPIT_SAMPLE_REFUND_LINE", "1", "100000")])
        rows = shop_comparison.read_matrix(session, shops, "week", now)["rows"]
        assert not batches
        for row in rows:  # The all-shop row must retain the daily forecasts.
            assert row["current"]["forecast"] is None
            points = {point["date"]: point["values"] for point in row["days"]}
            for day, revenue_vnd, cost, ads in (
                ("2026-08-31", Decimal(173000), Decimal(40), 5),
                ("2026-09-01", Decimal(692000), Decimal(80), 10),
            ):
                point = points[day]
                assert money(Decimal(point["profit"])) == money(revenue_vnd / VND_PER_CNY - cost - ads * USD_CNY)
                assert point["forecast"] is None
            assert max(points) == "2026-09-02"
        shop_comparison.read_matrix(session, shops, "month", now)
        for row in shop_comparison.read_matrix(session, shops, "all", now)["rows"]:
            assert "previous" not in row and "previousDays" not in row
            all_points = {point["date"]: point["values"] for point in row["days"]}
            for day in ("2026-08-31", "2026-09-01"):
                assert all_points[day]["forecast"] == points[day]["forecast"]
        assert not batches
        # A large inactive catalog must not multiply per-day formula work.
        from tts_erp_v2.analytics.spu_profitability import (
            REPORTING_TIMEZONE,
            _formula_v10,
        )

        calculations = []
        original_calculate = _formula_v10.calculate

        def capture_calculate(inputs):
            calculations.append(1)
            return original_calculate(inputs)

        monkeypatch.setattr(_formula_v10, "calculate", capture_calculate)
        shop_comparison.read_shop_days(
            session, shops[0], start=date(2026, 8, 31), end=date(2026, 9, 1),
            zone=REPORTING_TIMEZONE, now=now, rates=(USD_CNY, VND_PER_CNY),
        )
        assert not calculations


@pytest.mark.parametrize("product_link", ["sku", "snapshot"])
def test_comparison_http_reconciles_ads_sales_costs_and_missing_data(
    api_client, readonly_key, db_engine, seeded, monkeypatch, product_link
):
    from tts_erp_v2.analytics import cockpit

    @contextmanager
    def snapshot_at_seed_date(session):
        with consistent_read_snapshot(session):
            yield datetime(2026, 9, 1, 9, tzinfo=UTC)

    monkeypatch.setattr(cockpit, "consistent_read_snapshot", snapshot_at_seed_date)
    with Session(db_engine) as session:
        shop_pk, spu_pk = seeded["shop_pk"], seeded["spu_pk"]
        session.execute(text("UPDATE commerce.shops SET shop_alias = '3店-TEST' WHERE id = :id"),
                        {"id": shop_pk})
        previous_spu = _seed_spu(session, shop_pk, spu_id="TEST_UNPRICED")
        sku_pk = session.execute(text("INSERT INTO commerce.products_sku (spu_pk, sku_id) "
                                      "VALUES (:spu, 'TEST_COCKPIT_SKU') RETURNING id"),
                                 {"spu": spu_pk}).scalar_one()
        session.execute(text("INSERT INTO procurement.manual_product_costs (spu_pk, unit_cost, currency) "
                             "VALUES (:spu, 25, 'CNY')"), {"spu": spu_pk})
        line_pk = session.execute(text("""
            UPDATE commerce.sales_order_lines l
            SET spu_pk = NULL, sku_pk = :sku, external_product_id_snapshot = :external_product
            FROM commerce.sales_orders o
            WHERE l.order_pk = o.id AND o.shop_pk = :shop AND o.order_id = 'TEST_COCKPIT_ORDER_CURRENT'
            RETURNING l.id
        """), {"shop": shop_pk, "sku": sku_pk if product_link == "sku" else None,
               "external_product": SPU_ID if product_link == "snapshot" else None}).scalar_one()
        session.execute(text("""
            UPDATE commerce.sales_order_lines l SET spu_pk = :spu
            FROM commerce.sales_orders o
            WHERE l.order_pk = o.id AND o.shop_pk = :shop AND o.order_id = 'TEST_COCKPIT_ORDER_PREVIOUS'
        """), {"shop": shop_pk, "spu": previous_spu})
        settled_vnd = Decimal(500000)
        session.execute(text("""
            WITH statement AS (
                INSERT INTO finance.settlement_statements (external_statement_id, statement_time, currency)
                VALUES ('TEST_COCKPIT_STATEMENT', '2026-09-01T08:30:00Z', 'VND') RETURNING id
            ), transaction AS (
                INSERT INTO finance.settlement_transactions
                    (settlement_statement_id, external_transaction_id, order_pk, transaction_time)
                SELECT statement.id, 'TEST_COCKPIT_TRANSACTION', l.order_pk, '2026-09-01T08:30:00Z'
                FROM statement CROSS JOIN commerce.sales_order_lines l WHERE l.id = :line
                RETURNING id
            )
            INSERT INTO finance.settlement_components (transaction_id, component_code, amount, currency)
            SELECT id, 'SETTLEMENT', :settled, 'VND' FROM transaction
        """), {"line": line_pk, "settled": settled_vnd})
        session.execute(text("""
            INSERT INTO plugin.ad_daily
                (seller_id, advertiser_id, campaign_id, product_id, endpoint, day,
                 mixed_real_cost, onsite_roi2_shopping_sku, onsite_roi2_shopping_value,
                 metrics_extra, created_at)
            SELECT seller_id, advertiser_id, candidate.campaign_id, product_id, endpoint, day,
                   candidate.spend, 1, candidate.gmv, '{}'::jsonb, now()
            FROM plugin.ad_daily
            CROSS JOIN (VALUES ('TEST_CAMPAIGN_2026-09-01', 12, 60), ('TEST_LIVE_ONLY', 3, 15))
                AS candidate(campaign_id, spend, gmv)
            WHERE seller_id = :seller AND day = DATE '2026-09-01'
            ON CONFLICT ON CONSTRAINT uq_ad_daily DO UPDATE SET
                mixed_real_cost = EXCLUDED.mixed_real_cost,
                onsite_roi2_shopping_value = EXCLUDED.onsite_roi2_shopping_value
        """), {"seller": SELLER})
        session.commit()

    def get_rows(period):
        result = api_client.get("/v2/bi/shop-comparison", params={"period": period},
                                headers={"X-API-Key": readonly_key})
        assert result.status_code == 200, result.text
        payload = result.json()
        assert payload["defaultPurchaseUnitCost"] == "40"
        return payload["rows"]

    net_revenue = settled_vnd / VND_PER_CNY
    spend = 15 * USD_CNY
    totals = {
        "gmv": Decimal(1000000) / VND_PER_CNY, "orders": 1, "ads": spend,
        "adRoi": 5, "breakeven": 75 * USD_CNY / (net_revenue - 50),
        "procurement": 50, "cost": 50 + spend,
        "profit": net_revenue - 50 - spend,
    }
    for row in get_rows("today"):
        for field, expected in totals.items():
            assert money(Decimal(row["current"][field])) == money(Decimal(expected)), field
        # A SETTLEMENT component alone doesn't prove the statement was PAID.
        assert row["current"]["forecast"] is None
        assert row["missingPrices"] == row["missingSales"] == 0
        assert row["defaultPriceLines"] == 0
        assert row["days"][0]["values"]["profit"] == row["current"]["profit"]

    for period, length in (("week", 7), ("month", 30)):
        row = get_rows(period)[0]
        assert row["current"]["orders"] == "2"
        assert Decimal(row["current"]["ads"]) == 20 * USD_CNY
        assert row["missingPrices"] == row["defaultPriceLines"] == 1
        assert Decimal(row["current"]["procurement"]) == 90
        assert Decimal(row["current"]["cost"]) == 90 + 20 * USD_CNY
        assert row["current"]["profit"] is not None
        assert row["current"]["forecast"] is None
        assert len(row["days"]) == length
        assert row["days"][-1]["date"] == "2026-09-01"
    row = get_rows("all")[0]
    assert row["current"]["orders"] == "2"
    assert Decimal(row["current"]["ads"]) == 20 * USD_CNY
    assert row["missingPrices"] == row["defaultPriceLines"] == 1
    assert Decimal(row["current"]["procurement"]) == 90
    assert Decimal(row["current"]["cost"]) == 90 + 20 * USD_CNY
    assert row["current"]["profit"] is not None
    assert row["current"]["forecast"] is None
    assert get_rows("yesterday")[0]["current"]["orders"] == "1"

    with Session(db_engine) as session:
        session.execute(text("UPDATE commerce.sales_order_lines SET unit_price = NULL WHERE id = :line"),
                        {"line": line_pk})
        session.commit()
    for row in get_rows("today"):
        assert row["current"]["orders"] == "1"
        assert Decimal(row["current"]["procurement"]) == 50
        assert row["missingSales"] == 1
        assert row["current"]["gmv"] is row["current"]["profit"] is None
        assert row["current"]["forecast"] is row["current"]["breakeven"] is None

    with Session(db_engine) as session:
        session.execute(text("UPDATE commerce.sales_order_lines SET quantity = NULL WHERE id = :line"),
                        {"line": line_pk})
        session.commit()
    for row in get_rows("today"):
        assert row["missingSales"] == row["missingPrices"] == 1
        assert row["defaultPriceLines"] == 0
        assert row["current"]["procurement"] is row["current"]["cost"] is None

    with Session(db_engine) as session:
        session.execute(text("""
            UPDATE commerce.sales_order_lines SET quantity = 2, unit_price = 500000,
                sku_pk = NULL, external_product_id_snapshot = NULL WHERE id = :line
        """), {"line": line_pk})
        session.commit()
    for row in get_rows("today"):
        assert row["unlinkedLines"] == row["defaultPriceLines"] == 1
        assert Decimal(row["current"]["procurement"]) == 80
        assert row["current"]["profit"] is row["current"]["forecast"] is None


def test_comparison_custom_range_uses_the_explicit_window(
    api_client, readonly_key, db_engine, seeded, monkeypatch
):
    """自选区间：各店用同一组绝对日期，不再计算上期。"""
    from tts_erp_v2.analytics import cockpit

    @contextmanager
    def snapshot_at_seed_date(session):
        with consistent_read_snapshot(session):
            yield datetime(2026, 9, 2, 9, tzinfo=UTC)

    monkeypatch.setattr(cockpit, "consistent_read_snapshot", snapshot_at_seed_date)
    with Session(db_engine) as session:
        session.execute(
            text("UPDATE commerce.shops SET shop_alias = '3店-TEST' WHERE id = :id"),
            {"id": seeded["shop_pk"]},
        )
        session.commit()

    headers = {"X-API-Key": readonly_key}
    response = api_client.get(
        "/v2/bi/shop-comparison",
        params={"start_date": "2026-09-01", "end_date": "2026-09-02"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["rangeLabel"] == "2026-09-01 至 2026-09-02 · 本期含今日截至当前"
    row = payload["rows"][0]
    assert [point["date"] for point in row["days"]] == ["2026-09-01", "2026-09-02"]
    # 种子数据：09-01 一单落在本期。
    assert row["current"]["orders"] == "1"

    # 纯历史窗口两端都是完整自然日，不带今日说明。
    past = api_client.get(
        "/v2/bi/shop-comparison",
        params={"start_date": "2026-08-31", "end_date": "2026-09-01"},
        headers=headers,
    )
    assert past.status_code == 200, past.text
    assert past.json()["rangeLabel"] == "2026-08-31 至 2026-09-01"

    for params in (
        {"start_date": "2026-09-01"},
        {"end_date": "2026-09-01"},
        {"start_date": "2026-09-02", "end_date": "2026-09-01"},
    ):
        invalid = api_client.get(
            "/v2/bi/shop-comparison", params=params, headers=headers
        )
        assert invalid.status_code == 422, invalid.text


def test_business_history_round_trip_preserves_forecast_and_nulls():
    import json

    from tts_erp_v2.analytics import business_history, shop_comparison

    day = date(2026, 11, 4)
    facts = shop_comparison.Facts(orders=3, gmv=Decimal("4.22506"), ads=Decimal("7.316"))
    facts.forecast.estimated = 1
    facts.forecast.missing = 2
    facts.forecast.contribution = Decimal("-2.33505")
    facts.forecast._cost = None
    encoded = business_history.encode({day: facts})
    assert business_history.decode(json.loads(encoded)) == {day: facts}


def test_business_history_matches_live_and_skips_historical_valuation(
    db_engine, api_client, readonly_key, seeded, monkeypatch,
):
    from sqlalchemy import inspect
    from sqlalchemy.orm import sessionmaker

    from tests.analytics.test_bi_preagg import _apply_migration
    from tts_erp_v2.analytics import business_history, shop_comparison
    from tts_erp_v2.analytics.spu_profitability import _snapshot

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 3, 1, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(_snapshot, "datetime", Clock)
    with db_engine.begin() as connection:
        if not inspect(connection).has_table("bi_business_history", schema="analytics"):
            _apply_migration(connection, "0118_bi_business_daily.py")
        connection.execute(text("UPDATE commerce.shops SET shop_alias='3店-TEST' WHERE id=:pk"),
                           {"pk": seeded["shop_pk"]})

    def panel():
        response = api_client.get(
            "/v2/bi/business",
            params={"start_date": "2026-08-31", "end_date": "2026-09-01"},
            headers={"X-API-Key": readonly_key},
        )
        assert response.status_code == 200, response.text
        return response.json()

    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    live = panel()
    assert live["history_at"] is None
    business_history.refresh(sessionmaker(bind=db_engine))
    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "1")

    def unexpected_read(*args, **kwargs):
        pytest.fail("covered historical days should not read orders again")

    with monkeypatch.context() as guard:
        guard.setattr(shop_comparison, "read_shop_days", unexpected_read)
        cached = panel()
    assert cached["history_at"] is not None
    assert cached["series"] == live["series"]
    assert cached["comparison"] == live["comparison"]

    with Session(db_engine) as session:
        _seed_cancelled_full_loss(
            session, shop_pk=seeded["shop_pk"], spu_pk=seeded["spu_pk"],
            order_id="TEST_COCKPIT_UNDATED_LOSS", at=datetime(2026, 9, 1, 8, tzinfo=UTC),
        )
        session.execute(text("""
            UPDATE commerce.sales_orders SET order_time = NULL, paid_at = NULL
            WHERE order_id = 'TEST_COCKPIT_UNDATED_LOSS' AND shop_pk = :pk
        """), {"pk": seeded["shop_pk"]})
        session.commit()
    headers = {"X-API-Key": readonly_key}
    unbounded = api_client.get("/v2/bi/business", headers=headers).json()
    assert unbounded["history_at"] is None
    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "0")
    assert unbounded["comparison"] == api_client.get("/v2/bi/business", headers=headers).json()["comparison"]
