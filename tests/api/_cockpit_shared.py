"""驾驶舱契约测试共享夹具与种子数据助手 — 由 test_bi_cockpit.py 无损拆分而来。"""


from __future__ import annotations


from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop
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
