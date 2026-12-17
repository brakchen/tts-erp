"""窗口与请求形状不变性用例：按订单时间跟随经营窗口、搜索/排序/分页不变、价格来源边界（由 tests/api/test_spu_price_stats.py 无损拆分）。"""


from __future__ import annotations

from sqlalchemy.orm import Session

from tests.api._price_stats_support import (
    DAY,
    NEXT_DAY,
    NEXT_ORDER_TS,
    ORDER_TS,
    PAID_STATUS,
    _commit,
    _get,
    _items,
    _metric,
    _seed_line,
    _seed_manual_cost,
    _seed_miaoshou_price,
    _seed_observation,
    _seed_order,
    _seed_shop,
    _seed_spu,
)

# ─── 3. 窗口 / 不受搜索排序分页影响 ─────────────────────────────────


def test_price_stats_follow_operating_window_by_order_time(
    api_client, readonly_key, db_engine
):
    """经营窗口按 COALESCE(order_time, paid_at) 裁剪；窗口外不进入统计。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_WINDOW")
        spu = _seed_spu(sess, shop, "TEST_PRICE_SPU_WINDOW")
        _seed_manual_cost(sess, spu, "10")
        for suffix, order_iso, original, paid in (
            ("D1", ORDER_TS, "10", "8"),
            ("D10", NEXT_ORDER_TS, "50", "45"),
        ):
            order = _seed_order(
                sess,
                shop,
                order_id=f"TEST_PRICE_WINDOW_ORDER_{suffix}",
                status=PAID_STATUS,
                order_iso=order_iso,
            )
            line = _seed_line(
                sess,
                order,
                spu,
                line_ext=f"TEST_PRICE_WINDOW_LINE_{suffix}",
                qty="2",
            )
            _seed_observation(
                sess,
                shop=shop,
                order=order,
                line_ext=line.external_line_id,
                spu=spu,
                qty="2",
                original=original,
                paid=paid,
            )
        _commit(sess)
        shop_pk = shop.id

    first = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    item = _items(first)["TEST_PRICE_SPU_WINDOW"]
    assert item["priceCoverage"]["eligibleQuantity"] == 2
    assert _metric(item, "paid")["mean"] == "8.0000"
    assert first["totals"]["priceStats"]["paid"]["mean"] == "8.0000"

    second = _get(
        api_client, readonly_key, shop_pk=shop_pk, w_start=NEXT_DAY, w_end=NEXT_DAY
    )
    item = _items(second)["TEST_PRICE_SPU_WINDOW"]
    assert item["priceCoverage"]["eligibleQuantity"] == 2
    assert _metric(item, "paid")["mean"] == "45.0000"

    both = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=NEXT_DAY)
    assert _items(both)["TEST_PRICE_SPU_WINDOW"]["priceCoverage"][
        "eligibleQuantity"
    ] == 4
    assert both["totals"]["priceStats"]["paid"]["mean"] == "26.5000"

    # 窗口无事实 → 精确选择的目录行仍在，但价格 no_samples
    empty = _get(
        api_client,
        readonly_key,
        shop_pk=shop_pk,
        w_start="2026-11-01",
        w_end="2026-11-02",
        spu_ids="TEST_PRICE_SPU_WINDOW",
    )
    assert _metric(_items(empty)["TEST_PRICE_SPU_WINDOW"], "paid")["mean"] is None


def test_price_stats_invariant_under_search_sort_and_pagination(
    api_client, readonly_key, db_engine
):
    """q / sort / limit / offset 只影响 items；totals 从全 scope 原始观察重聚合。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_INVARIANT")
        spu_x = _seed_spu(sess, shop, "TEST_PRICE_SPU_INV_X")
        spu_y = _seed_spu(sess, shop, "TEST_PRICE_SPU_INV_Y")
        _seed_manual_cost(sess, spu_x, "10")
        for spu, qty, original, paid in (
            (spu_x, "1", "20", "18"),
            (spu_y, "9", "50", "45"),
        ):
            order = _seed_order(
                sess,
                shop,
                order_id=f"TEST_PRICE_INV_ORDER_{spu.spu_id}",
                status=PAID_STATUS,
            )
            line = _seed_line(
                sess, order, spu, line_ext=f"TEST_PRICE_INV_LINE_{spu.spu_id}", qty=qty
            )
            _seed_observation(
                sess,
                shop=shop,
                order=order,
                line_ext=line.external_line_id,
                spu=spu,
                qty=qty,
                original=original,
                paid=paid,
            )
        _commit(sess)
        shop_pk = shop.id

    baseline = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    variants = (
        {"q": "TEST_PRICE_SPU_INV_X"},
        {"sort": "paidPriceMedian", "order": "desc"},
        {"sort": "purchasePriceMean", "order": "asc", "limit": 1},
        {"offset": 1, "limit": 1},
        {"sort": "originalSalePriceMedian", "order": "desc", "q": "INV_Y"},
    )
    for variant in variants:
        body = _get(
            api_client,
            readonly_key,
            shop_pk=shop_pk,
            w_start=DAY,
            w_end=DAY,
            **variant,
        )
        compact = _get(
            api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY,
            view="table", **variant,
        )
        assert compact["total"] == body["total"]
        assert [item["spu_pk"] for item in compact["items"]] == [item["spu_pk"] for item in body["items"]]
        for item, full in zip(compact["items"], body["items"], strict=True):
            for metric, fields in item["priceStats"].items():
                assert fields == {key: full["priceStats"][metric][key] for key in fields}
        assert "totals" not in compact
        assert body["totals"] == baseline["totals"], variant
        assert body["meta"]["priceFx"] == baseline["meta"]["priceFx"], variant
        # basisFingerprint/asOfAt 是 response-local（含 calculatedAt），跨请求可变；
        # 成本 map 本身必须等价。
        assert (
            body["meta"]["priceCost"]["defaultK1Cny"],
            body["meta"]["priceCost"]["estimated"],
        ) == (
            baseline["meta"]["priceCost"]["defaultK1Cny"],
            baseline["meta"]["priceCost"]["estimated"],
        ), variant

    # 分页确实改变 items（否则上面的不变性断言没有意义）
    paged = _get(
        api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY, limit=1
    )
    assert len(paged["items"]) == 1
    assert paged["total"] == 2
    assert _items(baseline)["TEST_PRICE_SPU_INV_X"]["priceStats"] == _items(paged)[
        next(iter(_items(paged)))
    ]["priceStats"]


def test_price_stats_ignore_payment_total_and_miaoshou_prices(
    api_client, readonly_key, db_engine
):
    """paid 只来自 line_items.sale_price；订单级 total/payment 与妙手价格不参与。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_AUTHORITY")
        spu = _seed_spu(sess, shop, "TEST_PRICE_SPU_AUTHORITY")
        # 故意制造与行价不一致的订单级金额；妙手价也故意不同
        _seed_miaoshou_price(sess, spu, unit_cost="7.7777", suffix="AUTH")
        order = _seed_order(
            sess,
            shop,
            order_id="TEST_PRICE_AUTH_ORDER",
            status=PAID_STATUS,
            payment_amount="999999",
            total_amount="888888",
        )
        line = _seed_line(sess, order, spu, line_ext="TEST_PRICE_AUTH_LINE", qty="2")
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

    body = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    item = _items(body)["TEST_PRICE_SPU_AUTHORITY"]
    paid = _metric(item, "paid")
    assert paid["mean"] == "8.0000"
    assert paid["median"] == "8.0000"
    # 妙手 CNY 采购价 7.7777 不出现：无人工成本 → DEFAULT_K1 40
    purchase = _metric(item, "purchase")
    assert purchase["mean"] == "40.0000"
    assert purchase["source"] == "roi_unit_cost"
    assert purchase["estimated"] is True
    assert "7.7777" not in body["items"][0]["priceStats"]["purchase"]["mean"]
