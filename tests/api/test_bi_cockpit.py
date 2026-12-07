"""Contract tests for ``GET /v2/bi/cockpit`` and the cockpit page route.

The cockpit deliberately owns no new financial formula: window totals come from
the SPU profitability engine and the daily series reuses the same paid-order
and product-level ad facts. These tests pin that reconciliation, the shop /
all-shops timezone split, and the request validation.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop
from tests.api.test_frontend_pages import _bootstrap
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
    """两个接口的金额/比率都是 4 位小数字符串,按 Decimal 精确比较。"""
    if left is None or right is None:
        return left is None and right is None
    return Decimal(left) == Decimal(right)


@pytest.fixture(autouse=True)
def _wipe_cockpit_rows(db_engine, _isolate_state):
    _wipe(db_engine)
    yield
    _wipe(db_engine)


def _wipe(db_engine) -> None:
    with db_engine.begin() as conn:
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


def test_cockpit_reconciles_totals_series_and_previous_window(api_client, readonly_key, seeded):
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
        "timezone_source": "shop",
        "previous_start": "2026-08-31",
        "previous_end": "2026-08-31",
    }
    assert payload["scope"] == {"shop_pk": seeded["shop_pk"], "shop_count": 1}

    expected_gmv = money(Decimal(1_000_000) / VND_PER_CNY)
    expected_spend = money(Decimal(10) * USD_CNY)
    assert payload["series"] == [
        {
            "date": "2026-09-01",
            "gmv": expected_gmv,
            "order_count": 1,
            "ad_spend": expected_spend,
            "net_profit": payload["totals"]["net_profit"],
        }
    ]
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

def test_cockpit_all_shops_uses_the_engine_utc_window(api_client, readonly_key, seeded):
    response = api_client.get(
        "/v2/bi/cockpit",
        params={"start_date": "2026-09-01", "end_date": "2026-09-01"},
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["range"]["timezone"] == "UTC"
    assert payload["range"]["timezone_source"] == "all-shops-utc"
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
    """驾驶舱与 spu-roi 默认请求必须选出同一批 SPU。

    店铺里有一个已停用(目录状态非 activate)但当日仍有销售的 SPU:默认请求
    与驾驶舱都不计入它,两边的 totals 逐项精确相等。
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
        },
        headers={"X-API-Key": readonly_key},
    )
    assert roi.status_code == 200, roi.text
    roi_body = roi.json()
    roi_totals = roi_body["totals"]

    # 已停用的 SPU 不进两边的行范围(spu-roi 默认请求已对齐驾驶舱)
    assert {item["spu_id"] for item in roi_body["items"]} == {active_spu}
    assert cockpit_totals["spu_count"] == 1
    assert cockpit_totals["order_count"] == 1

    assert same_number(cockpit_totals["gmv"], roi_totals["gmv"])
    assert same_number(cockpit_totals["sales"], roi_totals["sales"])
    assert same_number(cockpit_totals["net_revenue"], roi_totals["net_revenue"])
    assert same_number(cockpit_totals["net_profit"], roi_totals["net_profit"])
    assert same_number(cockpit_totals["ad_spend"], roi_totals["spend"])
    assert same_number(cockpit_totals["roi_real"], roi_totals["roi_real"])
    assert same_number(cockpit_totals["refund_rate"], roi_totals["refund_rate"])
    assert cockpit_totals["order_count"] == roi_totals["order_count"]
    assert cockpit_totals["spu_count"] == roi_totals["row_count"]


def test_cockpit_page_renders_through_the_react_renderer(api_client, readonly_key, release):
    response = api_client.get(
        "/v2/pages/bi-cockpit", headers={"X-API-Key": readonly_key}
    )
    assert response.status_code == 200, response.text
    assert _bootstrap(response.text)["pageId"] == "bi-cockpit"
