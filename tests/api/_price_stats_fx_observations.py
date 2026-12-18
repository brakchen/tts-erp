"""FX 换算与观测选择用例：快照汇率换算、不可验证币种 503、退款不擦除历史成交价、最新规范观测优先（由 tests/api/test_spu_price_stats.py 无损拆分）。"""


from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.api._price_stats_support import (
    DAY,
    PAID_STATUS,
    _commit,
    _get,
    _items,
    _metric,
    _seed_case,
    _seed_line,
    _seed_manual_cost,
    _seed_observation,
    _seed_order,
    _seed_shop,
    _seed_spu,
    m4,
)
from tts_erp_v2.db.models.commerce import SalesOrderLinePriceObservation

# ─── 4. FX 换算 ─────────────────────────────────────────────────────


def test_price_stats_fx_conversion_uses_snapshot_rates(api_client, readonly_key, db_engine):
    """逐观察值按同一汇率快照转 CNY 后再聚合：USD→6.5，VND→0.00025。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_FX")
        spu = _seed_spu(sess, shop, "TEST_PRICE_SPU_FX")
        _seed_manual_cost(sess, spu, "10")
        usd_order = _seed_order(
            sess, shop, order_id="TEST_PRICE_FX_ORDER_USD", status=PAID_STATUS
        )
        usd_line = _seed_line(
            sess, usd_order, spu, line_ext="TEST_PRICE_FX_LINE_USD", qty="2"
        )
        _seed_observation(
            sess,
            shop=shop,
            order=usd_order,
            line_ext=usd_line.external_line_id,
            spu=spu,
            qty="2",
            original="4",
            paid="3",
            currency="USD",
        )
        vnd_order = _seed_order(
            sess, shop, order_id="TEST_PRICE_FX_ORDER_VND", status=PAID_STATUS
        )
        vnd_line = _seed_line(
            sess, vnd_order, spu, line_ext="TEST_PRICE_FX_LINE_VND", qty="1"
        )
        _seed_observation(
            sess,
            shop=shop,
            order=vnd_order,
            line_ext=vnd_line.external_line_id,
            spu=spu,
            qty="1",
            original="40000",
            paid="40000",
            currency="VND",
        )
        _commit(sess)
        shop_pk = shop.id

    body = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    paid = _metric(_items(body)["TEST_PRICE_SPU_FX"], "paid")
    # 单位序列 [19.5, 19.5, 10] → 均值 16.3333…、中位数 19.5
    assert paid["mean"] == m4((Decimal("19.5") * 2 + Decimal(10)) / 3)
    assert paid["median"] == "19.5000"
    original = _metric(_items(body)["TEST_PRICE_SPU_FX"], "originalSale")
    assert original["mean"] == m4((Decimal(26) * 2 + Decimal(10)) / 3)
    assert original["median"] == "26.0000"

    meta = body["meta"]
    assert meta["priceCurrency"] == "CNY"
    assert meta["priceFx"]["conversionPolicy"] == (
        "native_line_currency_to_cny_before_aggregation"
    )
    assert isinstance(meta["priceFx"]["snapshotId"], int)
    assert meta["priceFx"]["asOfAt"].startswith("2099-12-31")
    assert meta["priceCost"]["defaultK1Cny"] == "40.0000"
    assert meta["priceCost"]["basisFingerprint"].startswith("sha256:")
    assert meta["calculatedAt"] is not None

    # 同一批事实的两次请求：FX 快照与成本 map 语义一致；
    # basisFingerprint/asOfAt 是 response-local，含该次请求的 calculatedAt。
    again = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    assert again["meta"]["priceFx"] == meta["priceFx"]
    assert again["meta"]["priceCost"]["defaultK1Cny"] == "40.0000"
    assert again["meta"]["priceCost"]["estimated"] == meta["priceCost"]["estimated"]
    assert again["totals"]["priceStats"] == body["totals"]["priceStats"]


def test_price_stats_unverifiable_currency_returns_503(api_client, readonly_key, db_engine):
    """已知但不支持的币种 → 503 PRICE_FX_UNAVAILABLE，绝不静默按 1 或 0 换算。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_THB")
        spu = _seed_spu(sess, shop, "TEST_PRICE_SPU_THB")
        _seed_manual_cost(sess, spu, "10")
        order = _seed_order(
            sess, shop, order_id="TEST_PRICE_THB_ORDER", status=PAID_STATUS
        )
        line = _seed_line(sess, order, spu, line_ext="TEST_PRICE_THB_LINE", qty="1")
        _seed_observation(
            sess,
            shop=shop,
            order=order,
            line_ext=line.external_line_id,
            spu=spu,
            qty="1",
            original="100",
            paid="90",
            currency="THB",
        )
        _commit(sess)
        shop_pk = shop.id

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={
            "shop_pk": shop_pk, "w_start": DAY, "w_end": DAY, "profit_basis": "model"
        },
    )
    assert response.status_code == 503, response.text
    payload = response.json()
    assert payload["code"] == "PRICE_FX_UNAVAILABLE"
    assert payload["retryable"] is True
    assert payload["requestId"]


# ─── 5. 退款不擦除历史成交价 ─────────────────────────────────────────


def test_later_refund_keeps_paid_price_observation(api_client, readonly_key, db_engine):
    """后续售后退款不改变历史 paid 价格观察（价格统计不 join 退款事实）。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_REFUND")
        spu = _seed_spu(sess, shop, "TEST_PRICE_SPU_REFUND")
        _seed_manual_cost(sess, spu, "10")
        order = _seed_order(
            sess, shop, order_id="TEST_PRICE_REFUND_ORDER", status=PAID_STATUS
        )
        line = _seed_line(
            sess, order, spu, line_ext="TEST_PRICE_REFUND_LINE", qty="2"
        )
        _seed_observation(
            sess,
            shop=shop,
            order=order,
            line_ext=line.external_line_id,
            spu=spu,
            qty="2",
            original="12",
            paid="8",
        )
        _commit(sess)
        shop_pk = shop.id
        line_pk = line.id
        order_pk = order.id

    before = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    paid_before = _metric(_items(before)["TEST_PRICE_SPU_REFUND"], "paid")

    with Session(db_engine) as sess:
        _seed_case(
            sess,
            shop_pk=shop_pk,
            order_pk=order_pk,
            ext_case="TEST_PRICE_REFUND_CASE",
            case_type="RETURN_AND_REFUND",
            status="RETURN_OR_REFUND_REQUEST_COMPLETE",
            line_pk=line_pk,
            qty="1",
        )
        sess.commit()

    after = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    item = _items(after)["TEST_PRICE_SPU_REFUND"]
    assert _metric(item, "paid") == paid_before
    assert item["priceCoverage"] == _items(before)["TEST_PRICE_SPU_REFUND"]["priceCoverage"]
    # 退款事实确实生效（否则上面的不变性断言是空断言）
    assert item["refund_return_qty"] == 1


def test_newest_canonical_observation_wins_over_older_valid_price(
    api_client, readonly_key, db_engine
):
    """同一行的最新观察才生效；较新的 MISSING 直接让该 metric 为 null，不回退旧价。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_CANONICAL")
        spu = _seed_spu(sess, shop, "TEST_PRICE_SPU_CANONICAL")
        _seed_manual_cost(sess, spu, "10")
        order = _seed_order(
            sess, shop, order_id="TEST_PRICE_CANONICAL_ORDER", status=PAID_STATUS
        )
        line = _seed_line(
            sess, order, spu, line_ext="TEST_PRICE_CANONICAL_LINE", qty="2"
        )
        _seed_observation(
            sess,
            shop=shop,
            order=order,
            line_ext=line.external_line_id,
            spu=spu,
            qty="2",
            original="12",
            paid="8",
            version="2026-09-01T00:00:00+00:00",
            semantic="TEST_PRICE_SEM_CANONICAL_OLD",
        )
        _seed_observation(
            sess,
            shop=shop,
            order=order,
            line_ext=line.external_line_id,
            spu=spu,
            qty="2",
            original="12",
            paid=None,
            paid_status="MISSING",
            version="2026-09-05T00:00:00+00:00",
            captured="2026-09-05T01:00:00+00:00",
            semantic="TEST_PRICE_SEM_CANONICAL_NEW",
        )
        _commit(sess)
        shop_pk = shop.id
        order_pk = order.id

    body = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    paid = _metric(_items(body)["TEST_PRICE_SPU_CANONICAL"], "paid")
    assert paid["observedQuantity"] == 0
    assert paid["missingQuantity"] == 2
    assert paid["missingLineCount"] == 1
    assert paid["mean"] is None
    assert paid["status"] == "partial"
    # 旧观察仍作为审计行保留（不是被覆盖/删除）
    with Session(db_engine) as sess:
        rows = (
            sess.execute(
                select(SalesOrderLinePriceObservation)
                .where(SalesOrderLinePriceObservation.order_pk == order_pk)
                .order_by(SalesOrderLinePriceObservation.source_order_version_at)
            )
            .scalars()
            .all()
        )
    assert [row.paid_price_native for row in rows] == [Decimal(8), None]
