"""wire 契约用例：字段集合、类型枚举、排序标识符（空值置后）与 focused/exact SPU 范围（由 tests/api/test_spu_price_stats.py 无损拆分）。"""


from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from tests.api._price_stats_support import (
    DAY,
    PAID_STATUS,
    _commit,
    _get,
    _items,
    _metric,
    _seed_line,
    _seed_manual_cost,
    _seed_observation,
    _seed_order,
    _seed_shop,
    _seed_spu,
    m4,
)
from tts_erp_v2.db.models import (
    FocusedSpu,
)

# ─── 6. wire 形状、类型、枚举与排序 ─────────────────────────────────


PRICE_METRIC_KEYS = {
    "mean",
    "median",
    "eligibleQuantity",
    "observedQuantity",
    "missingQuantity",
    "invalidQuantity",
    "observedLineCount",
    "missingLineCount",
    "invalidLineCount",
    "coverageRatio",
    "status",
    "source",
    "estimated",
}


PRICE_COVERAGE_KEYS = {
    "eligibleLineCount",
    "eligibleQuantity",
    "excludedUnpaidQuantity",
    "excludedOnHoldQuantity",
    "excludedCancelledQuantity",
    "excludedGiftQuantity",
    "unknownGiftQuantity",
    "unknownStatusQuantity",
    "invalidQuantityLineCount",
    "excludedValidQuantity",
    "missingCurrencyQuantity",
    "fxUnavailableQuantity",
    "missingObservationLineCount",
}


PRICE_STATUSES = {"complete", "partial", "no_samples", "unavailable"}


PRICE_SOURCES = {
    "roi_unit_cost",
    "tiktok_line_item_original_price",
    "tiktok_line_item_sale_price",
    "none",
}


PRICE_SORTS = (
    "purchasePriceMean",
    "purchasePriceMedian",
    "originalSalePriceMean",
    "originalSalePriceMedian",
    "paidPriceMean",
    "paidPriceMedian",
)


def test_price_stats_wire_shape_types_and_enums(api_client, readonly_key, db_engine):
    """字段存在性/类型/四位小数/枚举值精确匹配契约；响应里没有第二个计算口径。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_WIRE")
        spu = _seed_spu(sess, shop, "TEST_PRICE_SPU_WIRE")
        _seed_manual_cost(sess, spu, "10")
        order = _seed_order(
            sess, shop, order_id="TEST_PRICE_WIRE_ORDER", status=PAID_STATUS
        )
        line = _seed_line(sess, order, spu, line_ext="TEST_PRICE_WIRE_LINE", qty="3")
        _seed_observation(
            sess,
            shop=shop,
            order=order,
            line_ext=line.external_line_id,
            spu=spu,
            qty="3",
            original="12.5",
            paid="8.25",
        )
        _commit(sess)
        shop_pk = shop.id

    body = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    item = _items(body)["TEST_PRICE_SPU_WIRE"]
    assert set(item["priceStats"]) == {"purchase", "originalSale", "paid"}
    assert set(item["priceCoverage"]) == PRICE_COVERAGE_KEYS
    for scope in (item, body["totals"]):
        for metric in ("purchase", "originalSale", "paid"):
            stats = scope["priceStats"][metric]
            assert set(stats) == PRICE_METRIC_KEYS
            assert stats["status"] in PRICE_STATUSES
            assert stats["source"] in PRICE_SOURCES
            assert isinstance(stats["estimated"], bool)
            for key in (
                "eligibleQuantity",
                "observedQuantity",
                "missingQuantity",
                "invalidQuantity",
                "observedLineCount",
                "missingLineCount",
                "invalidLineCount",
            ):
                assert isinstance(stats[key], int) and not isinstance(stats[key], bool)
            for key in ("mean", "median", "coverageRatio"):
                value = stats[key]
                assert value is None or (
                    isinstance(value, str)
                    and value == m4(Decimal(value))
                    and len(value.split(".")[1]) == 4
                )
        for value in scope["priceCoverage"].values():
            assert isinstance(value, int) and not isinstance(value, bool)
    # 四位小数：12.5 → 12.5000；8.25 → 8.2500
    assert _metric(item, "originalSale")["mean"] == "12.5000"
    assert _metric(item, "paid")["mean"] == "8.2500"
    assert body["meta"]["priceSort"] is None


def test_price_sort_identifiers_nulls_last_and_meta(api_client, readonly_key, db_engine):
    """六个价格排序标识都可用、null 双向沉底、meta.priceSort 回传标识。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_SORT")
        cheep = _seed_spu(sess, shop, "TEST_PRICE_SPU_SORT_CHEAP")
        pricey = _seed_spu(sess, shop, "TEST_PRICE_SPU_SORT_PRICEY")
        blank = _seed_spu(sess, shop, "TEST_PRICE_SPU_SORT_NULL")
        for spu in (cheep, pricey, blank):
            _seed_manual_cost(sess, spu, "10")
        for spu, qty, original, paid, paid_status, original_status in (
            (cheep, "1", "20", "18", "OBSERVED", "OBSERVED"),
            (pricey, "9", "50", "45", "OBSERVED", "OBSERVED"),
            (blank, "4", None, None, "MISSING", "MISSING"),
        ):
            order = _seed_order(
                sess,
                shop,
                order_id=f"TEST_PRICE_SORT_ORDER_{spu.spu_id}",
                status=PAID_STATUS,
            )
            line = _seed_line(
                sess, order, spu, line_ext=f"TEST_PRICE_SORT_LINE_{spu.spu_id}", qty=qty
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
                original_status=original_status,
                paid_status=paid_status,
            )
        _commit(sess)
        shop_pk = shop.id

    for identifier in PRICE_SORTS:
        asc = _get(
            api_client,
            readonly_key,
            shop_pk=shop_pk,
            w_start=DAY,
            w_end=DAY,
            sort=identifier,
            order="asc",
        )
        desc = _get(
            api_client,
            readonly_key,
            shop_pk=shop_pk,
            w_start=DAY,
            w_end=DAY,
            sort=identifier,
            order="desc",
        )
        assert asc["meta"]["priceSort"] == identifier
        assert desc["meta"]["priceSort"] == identifier
        # null 双向沉底：无样本 SPU 在两种方向都在最后
        assert asc["items"][-1]["spu_id"] == "TEST_PRICE_SPU_SORT_NULL"
        assert desc["items"][-1]["spu_id"] == "TEST_PRICE_SPU_SORT_NULL"
        assert asc["totals"] == desc["totals"]

    paid_asc = [
        item["spu_id"]
        for item in _get(
            api_client,
            readonly_key,
            shop_pk=shop_pk,
            w_start=DAY,
            w_end=DAY,
            sort="paidPriceMean",
            order="asc",
        )["items"]
    ]
    assert paid_asc == [
        "TEST_PRICE_SPU_SORT_CHEAP",
        "TEST_PRICE_SPU_SORT_PRICEY",
        "TEST_PRICE_SPU_SORT_NULL",
    ]
    paid_desc = [
        item["spu_id"]
        for item in _get(
            api_client,
            readonly_key,
            shop_pk=shop_pk,
            w_start=DAY,
            w_end=DAY,
            sort="paidPriceMedian",
            order="desc",
        )["items"]
    ]
    assert paid_desc == [
        "TEST_PRICE_SPU_SORT_PRICEY",
        "TEST_PRICE_SPU_SORT_CHEAP",
        "TEST_PRICE_SPU_SORT_NULL",
    ]


def test_price_stats_match_focused_and_exact_spu_scope(
    api_client, readonly_key, db_engine
):
    """同一 scope kernel：focused 只覆盖关注清单，spu_ids 与整店 totals 一致，行级 priceStats 同口径。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_SCOPE")
        spu_a = _seed_spu(sess, shop, "TEST_PRICE_SPU_SCOPE_A")
        spu_b = _seed_spu(sess, shop, "TEST_PRICE_SPU_SCOPE_B")
        _seed_manual_cost(sess, spu_a, "10")
        for spu, qty, original, paid in (
            (spu_a, "1", "20", "18"),
            (spu_b, "9", "50", "45"),
        ):
            order = _seed_order(
                sess,
                shop,
                order_id=f"TEST_PRICE_SCOPE_ORDER_{spu.spu_id}",
                status=PAID_STATUS,
            )
            line = _seed_line(
                sess, order, spu, line_ext=f"TEST_PRICE_SCOPE_LINE_{spu.spu_id}", qty=qty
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
        sess.add(FocusedSpu(shop_pk=shop.id, spu_id=spu_a.spu_id, active=True))
        _commit(sess)
        shop_pk = shop.id

    whole = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    focused = _get(
        api_client,
        readonly_key,
        shop_pk=shop_pk,
        scope="focused",
        w_start=DAY,
        w_end=DAY,
    )
    exact = _get(
        api_client,
        readonly_key,
        shop_pk=shop_pk,
        spu_ids="TEST_PRICE_SPU_SCOPE_A",
        w_start=DAY,
        w_end=DAY,
    )

    assert {item["spu_id"] for item in focused["items"]} == {"TEST_PRICE_SPU_SCOPE_A"}
    assert {item["spu_id"] for item in exact["items"]} == {"TEST_PRICE_SPU_SCOPE_A"}
    whole_a = _items(whole)["TEST_PRICE_SPU_SCOPE_A"]
    assert focused["items"][0]["priceStats"] == whole_a["priceStats"]
    assert exact["items"][0]["priceStats"] == whole_a["priceStats"]
    # V2 关注范围：focused 的 totals 只覆盖关注清单（A 的 1 件）。
    assert focused["meta"]["reportScope"]["kind"] == "focused"
    assert focused["totals"]["priceStats"]["paid"]["eligibleQuantity"] == 1
    # spu_ids 目录过滤只改明细，整店大盘 totals 与整店读取一致（A 1 件 + B 9 件）。
    assert exact["totals"]["priceStats"] == whole["totals"]["priceStats"]
    assert whole["totals"]["priceStats"]["paid"]["eligibleQuantity"] == 10
