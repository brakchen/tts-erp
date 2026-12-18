"""共享夹具与造数 helpers：口径常量、隔离/FX 夹具、造数 helpers 与请求 helpers（由 tests/api/test_spu_price_stats.py 无损拆分）。"""


from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests._job_invocation import authorize_test_shop
from tts_erp_v2.db.models import (
    ChannelAccount,
    ChannelProduct,
    Credentials,
    ManualProductCost,
    MiaoshouPurchasePrice,
    RawRecord,
    SalesOrder,
    SalesOrderLine,
)
from tts_erp_v2.db.models.commerce import SalesOrderLinePriceObservation

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


# ─── 常量 ────────────────────────────────────────────────────────────

DAY = "2026-09-01"


NEXT_DAY = "2026-09-10"


ORDER_TS = f"{DAY}T08:00:00+00:00"


NEXT_ORDER_TS = f"{NEXT_DAY}T08:00:00+00:00"


# 2099 时间戳保证这是最新快照；VND→CNY = usd_cny/usd_vnd = 6.5/26000 = 0.00025
FX_SEED_TS = "2099-12-31T00:00:00+00:00"


USD_CNY = Decimal("6.5")


USD_VND = Decimal(26000)


_Q4 = Decimal("0.0001")


PAID_STATUS = "DELIVERED"


def m4(value: Decimal) -> str:
    return format(value.quantize(_Q4, rounding=ROUND_HALF_UP), "f")


# ─── 隔离与 FX 夹具 ──────────────────────────────────────────────────


def _wipe(db_engine) -> None:
    with db_engine.begin() as conn:
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM after_sales.case_lines WHERE case_id IN ("
                "  SELECT c.id FROM after_sales.cases c WHERE c.shop_pk IN ("
                "    SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'"
                "  ))"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM after_sales.cases WHERE shop_pk IN ("
                "  SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%')"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM commerce.sales_order_line_price_observations "
                "WHERE shop_pk IN ("
                "  SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%')"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM commerce.sales_order_lines WHERE order_pk IN ("
                "  SELECT id FROM commerce.sales_orders WHERE shop_pk IN ("
                "    SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%'))"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM commerce.sales_orders WHERE shop_pk IN ("
                "  SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_%')"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text("DELETE FROM miaoshou.purchase_prices WHERE spu_id LIKE 'TEST_%'")
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM integration.raw_records WHERE external_id LIKE 'TEST_%'"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text("DELETE FROM reporting.focused_spus WHERE spu_id LIKE 'TEST_%'")
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM procurement.manual_product_costs WHERE spu_pk IN ("
                "  SELECT id FROM commerce.products_spu WHERE spu_id LIKE 'TEST_%')"
            )
        )
        # pi-lens-ignore: python-sql-injection
        conn.execute(
            text(
                "DELETE FROM integration.credentials "
                "WHERE external_account_id LIKE 'TEST_PRICE_CRED_%'"
            )
        )


@pytest.fixture(autouse=True)
def _wipe_price_rows(db_engine, _isolate_state):
    """Setup + teardown 都清本模块的 TEST_ 行（先子表后父表）。"""
    _wipe(db_engine)
    yield
    _wipe(db_engine)


def _seed_fx(db_engine) -> None:
    with db_engine.begin() as conn:
        # pi-lens-ignore: python-sql-injection
        snapshot_id = conn.execute(
            text(
                "INSERT INTO fx.exchange_rate_snapshots "
                "(base_code, upstream_last_update, next_update_at, fetched_at, "
                " rates_count) "
                "VALUES ('USD', :ts, :ts2, now(), 3) RETURNING id"
            ),
            {"ts": FX_SEED_TS, "ts2": "2100-01-01T00:00:00+00:00"},
        ).scalar()
        for code, rate in (("USD", "1"), ("CNY", str(USD_CNY)), ("VND", str(USD_VND))):
            conn.execute(
                text(
                    "INSERT INTO fx.exchange_rates "
                    "(snapshot_id, base_code, target_code, rate) "
                    "VALUES (:sid, 'USD', :c, :r)"
                ),
                {"sid": snapshot_id, "c": code, "r": rate},
            )


def _del_fx(db_engine) -> None:
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM fx.exchange_rate_snapshots "
                "WHERE base_code = 'USD' AND upstream_last_update = :ts"
            ),
            {"ts": FX_SEED_TS},
        )


@pytest.fixture(autouse=True)
def _fx_snapshot(db_engine, _isolate_state):
    """注入本模块自用的确定性汇率快照，teardown 移除。"""
    _seed_fx(db_engine)
    yield
    _del_fx(db_engine)


# ─── 造数 helpers（handler 用独立 session，必须真 commit）────────────


def _seed_shop(sess: Session, seller: str, *, region: str = "VN") -> ChannelAccount:
    account = ChannelAccount(
        platform="tiktok",
        shop_id=seller,
        account_name=f"{seller} 店铺",
        region=region,
        status="active",
    )
    sess.add(account)
    sess.flush()
    authorize_test_shop(sess, account.id, seller)
    return account


def _seed_spu(
    sess: Session, shop: ChannelAccount, spu_id: str, *, status: str = "ACTIVATE"
) -> ChannelProduct:
    spu = ChannelProduct(
        shop_pk=shop.id,
        spu_id=spu_id,
        title=f"{spu_id} 标题",
        status=status,
        main_image_url="https://img.test/x.png",
    )
    sess.add(spu)
    sess.flush()
    return spu


def _seed_manual_cost(sess: Session, spu: ChannelProduct, unit_cost: str) -> None:
    sess.add(
        ManualProductCost(
            spu_pk=spu.id,
            unit_cost=Decimal(unit_cost),
            currency="CNY",
            note="TEST 成本",
            created_by="test",
        )
    )
    sess.flush()


def _seed_miaoshou_price(
    sess: Session, spu: ChannelProduct, *, unit_cost: str, suffix: str
) -> None:
    credential = Credentials(
        provider="miaoshou",
        external_account_id=f"TEST_PRICE_CRED_{suffix}",
        ciphertext=b"\x00" * 32,
    )
    sess.add(credential)
    sess.flush()
    sess.add(
        MiaoshouPurchasePrice(
            credential_id=credential.id,
            miaoshou_shop_id=f"TEST_PRICE_MS_SHOP_{suffix}",
            shop_pk=spu.shop_pk,
            spu_id=spu.spu_id,
            unit_cost=Decimal(unit_cost),
            source_purchase_order_sn=f"TEST_PRICE_PO_{suffix}",
            source_item_id=f"TEST_PRICE_ITEM_{suffix}",
            resolution_status="resolved",
            evidence={"source": "TEST_PRICE_MIAOSHOU"},
            source_purchase_at=datetime(2026, 8, 20, tzinfo=UTC),
        )
    )
    sess.flush()


def _seed_order(
    sess: Session,
    shop: ChannelAccount,
    *,
    order_id: str,
    status: str,
    order_iso: str = ORDER_TS,
    paid_iso: str | None = None,
    payment_amount: str = "0",
    total_amount: str = "0",
) -> SalesOrder:
    order = SalesOrder(
        shop_pk=shop.id,
        order_id=order_id,
        status=status,
        currency="CNY",
        paid_at=datetime.fromisoformat(paid_iso or order_iso),
        order_time=datetime.fromisoformat(order_iso),
        payment_amount=Decimal(payment_amount),
        total_amount=Decimal(total_amount),
    )
    sess.add(order)
    sess.flush()
    return order


def _seed_line(
    sess: Session,
    order: SalesOrder,
    spu: ChannelProduct | None,
    *,
    line_ext: str,
    qty: str = "1",
    unit_price: str = "0",
    currency: str = "CNY",
) -> SalesOrderLine:
    line = SalesOrderLine(
        order_pk=order.id,
        external_line_id=line_ext,
        spu_pk=spu.id if spu is not None else None,
        quantity=Decimal(qty),
        unit_price=Decimal(unit_price),
        currency=currency,
    )
    sess.add(line)
    sess.flush()
    return line


def _seed_raw_record(sess: Session, *, external_id: str) -> RawRecord:
    record = RawRecord(
        endpoint="/order/202309/orders/search",
        external_id=external_id,
        payload={"order_id": external_id},
        payload_hash=hashlib.sha256(external_id.encode()).hexdigest(),
    )
    sess.add(record)
    sess.flush()
    return record


def _seed_observation(
    sess: Session,
    *,
    shop: ChannelAccount,
    order: SalesOrder,
    line_ext: str,
    spu: ChannelProduct | None = None,
    qty: str = "1",
    quantity_status: str = "OBSERVED",
    effective_qty: str | None = None,
    original: str | None = "10",
    paid: str | None = "8",
    currency: str | None = "CNY",
    original_status: str = "OBSERVED",
    paid_status: str = "OBSERVED",
    gift_status: str = "NOT_GIFT",
    parent_payment_status: str = PAID_STATUS,
    version: str = "2026-09-01T00:00:00+00:00",
    captured: str = "2026-09-01T01:00:00+00:00",
    semantic: str | None = None,
) -> SalesOrderLinePriceObservation:
    """直接落一条 canonical 观察（生产由 order_prices producer 写入）。"""
    raw = _seed_raw_record(sess, external_id=f"TEST_PRICE_RAW_{line_ext}_{version}")
    effective: Decimal | None
    if effective_qty is not None:
        effective = Decimal(effective_qty)
    elif quantity_status in ("OBSERVED", "DEFAULT_ONE_PER_LINE"):
        effective = Decimal(qty)
    else:
        effective = None
    observation = SalesOrderLinePriceObservation(
        shop_pk=shop.id,
        order_pk=order.id,
        external_line_id=line_ext,
        raw_record_id=raw.id,
        source_endpoint="ORDER_SEARCH",
        source_payload_hash=f"TEST_PRICE_PAYLOAD_{line_ext}",
        semantic_observation_hash=semantic or f"TEST_PRICE_SEM_{line_ext}_{version}",
        source_order_version_at=datetime.fromisoformat(version),
        source_captured_at=datetime.fromisoformat(captured),
        spu_pk=spu.id if spu is not None else None,
        raw_quantity=Decimal(qty) if quantity_status != "MISSING" else None,
        effective_quantity=effective,
        quantity_status=quantity_status,
        line_status_raw=parent_payment_status,
        parent_payment_status=parent_payment_status,
        gift_status=gift_status,
        original_price_native=None if original is None else Decimal(original),
        paid_price_native=None if paid is None else Decimal(paid),
        currency=currency,
        original_price_status=original_status,
        paid_price_status=paid_status,
    )
    sess.add(observation)
    sess.flush()
    return observation


def _seed_case(
    sess: Session,
    *,
    shop_pk: int,
    order_pk: int,
    ext_case: str,
    case_type: str,
    status: str,
    line_pk: int,
    qty: str = "1",
    refund_amount: str = "500",
) -> None:
    # pi-lens-ignore: python-sql-injection
    case_pk = sess.execute(
        text(
            "INSERT INTO after_sales.cases "
            "(shop_pk, order_pk, external_case_id, case_type, status, "
            " created_at_source, updated_at_source, currency) "
            "VALUES (:shop, :o, :ec, :ct, :st, "
            " CAST('2026-09-02T00:00:00+00:00' AS timestamptz), "
            " CAST('2026-09-03T00:00:00+00:00' AS timestamptz), 'VND') "
            "RETURNING id"
        ),
        {
            "shop": shop_pk,
            "o": order_pk,
            "ec": ext_case,
            "ct": case_type,
            "st": status,
        },
    ).scalar_one()
    sess.execute(
        text(
            "INSERT INTO after_sales.case_lines "
            "(case_id, sales_order_line_id, external_case_line_id, quantity, "
            " refund_amount, currency) "
            "VALUES (:c, :sl, :ext, CAST(:qty AS numeric), "
            " CAST(:amt AS numeric), 'VND')"
        ),
        {
            "c": case_pk,
            "sl": line_pk,
            "ext": f"{ext_case}_L1",
            "qty": qty,
            "amt": refund_amount,
        },
    )
    sess.flush()


def _commit(sess: Session) -> None:
    sess.commit()


# ─── 请求 helpers ────────────────────────────────────────────────────


def _get(client, key: str, **params: Any) -> dict:
    # 2026-12-18 固定 V2 契约（#14）：所有 spu-roi 请求都需显式 profit_basis。
    response = client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {key}"},
        params={"profit_basis": "model", **params},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _items(body: dict) -> dict[str, dict]:
    return {item["spu_id"]: item for item in body["items"]}


def _metric(item: dict, metric: str) -> dict:
    return item["priceStats"][metric]
