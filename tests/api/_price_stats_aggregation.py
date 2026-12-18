"""价格统计口径与 population 范围用例：件数加权均值/中位数、排除原因、逐 SPU 覆盖隔离与空范围（由 tests/api/test_spu_price_stats.py 无损拆分）。"""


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

# ─── 1. 件数加权口径（不是行均值）────────────────────────────────────


def test_price_stats_weighted_mean_and_median_not_row_average(
    api_client, readonly_key, db_engine
):
    """§7.1 oracle：A 成本 10×1 + B 成本 40×9 → 总量均值 37、加权中位数 40。

    行均值/简单行中位数都会得到 25，所以这组 fixture 能区分加权与非加权。
    """
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_WEIGHTED")
        spu_a = _seed_spu(sess, shop, "TEST_PRICE_SPU_A")
        spu_b = _seed_spu(sess, shop, "TEST_PRICE_SPU_B")
        _seed_manual_cost(sess, spu_a, "10")
        # B 没有人工成本 → DEFAULT_K1 = 40 CNY/件（estimated）
        order_a = _seed_order(
            sess, shop, order_id="TEST_PRICE_ORDER_A", status=PAID_STATUS
        )
        line_a = _seed_line(sess, order_a, spu_a, line_ext="TEST_PRICE_LINE_A", qty="1")
        _seed_observation(
            sess,
            shop=shop,
            order=order_a,
            line_ext=line_a.external_line_id,
            spu=spu_a,
            qty="1",
            original="20",
            paid="18",
        )
        order_b = _seed_order(
            sess, shop, order_id="TEST_PRICE_ORDER_B", status=PAID_STATUS
        )
        line_b = _seed_line(sess, order_b, spu_b, line_ext="TEST_PRICE_LINE_B", qty="9")
        _seed_observation(
            sess,
            shop=shop,
            order=order_b,
            line_ext=line_b.external_line_id,
            spu=spu_b,
            qty="9",
            original="50",
            paid="45",
        )
        _commit(sess)
        shop_pk = shop.id

    body = _get(
        api_client,
        readonly_key,
        shop_pk=shop_pk,
        w_start=DAY,
        w_end=DAY,
        sort="paidPriceMedian",
        order="asc",
    )
    items = _items(body)
    assert set(items) == {"TEST_PRICE_SPU_A", "TEST_PRICE_SPU_B"}

    purchase_a = _metric(items["TEST_PRICE_SPU_A"], "purchase")
    assert purchase_a == {
        "mean": "10.0000",
        "median": "10.0000",
        "eligibleQuantity": 1,
        "observedQuantity": 1,
        "missingQuantity": 0,
        "invalidQuantity": 0,
        "observedLineCount": 1,
        "missingLineCount": 0,
        "invalidLineCount": 0,
        "coverageRatio": "1.0000",
        "status": "complete",
        "source": "roi_unit_cost",
        "estimated": False,
    }
    purchase_b = _metric(items["TEST_PRICE_SPU_B"], "purchase")
    assert purchase_b["mean"] == "40.0000"
    assert purchase_b["median"] == "40.0000"
    assert purchase_b["eligibleQuantity"] == 9
    assert purchase_b["source"] == "roi_unit_cost"
    assert purchase_b["estimated"] is True
    assert _metric(items["TEST_PRICE_SPU_B"], "originalSale")["mean"] == "50.0000"
    assert _metric(items["TEST_PRICE_SPU_B"], "paid")["median"] == "45.0000"

    totals = body["totals"]["priceStats"]
    # Σ(价×件)/Σ件 = (10×1 + 40×9)/10 = 37；加权中位数 = 第 5/6 件 = 40
    assert totals["purchase"]["mean"] == "37.0000"
    assert totals["purchase"]["median"] == "40.0000"
    assert totals["purchase"]["eligibleQuantity"] == 10
    assert totals["purchase"]["observedQuantity"] == 10
    assert totals["purchase"]["coverageRatio"] == "1.0000"
    assert totals["purchase"]["status"] == "complete"
    assert totals["purchase"]["source"] == "roi_unit_cost"
    assert totals["purchase"]["estimated"] is True
    # (20×1 + 50×9)/10 = 47；单位序列 [20,50×9] 中位数 50
    assert totals["originalSale"]["mean"] == "47.0000"
    assert totals["originalSale"]["median"] == "50.0000"
    # (18×1 + 45×9)/10 = 42.3；中位数 45
    assert totals["paid"]["mean"] == "42.3000"
    assert totals["paid"]["median"] == "45.0000"
    assert totals["paid"]["eligibleQuantity"] == 10
    assert totals["paid"]["observedQuantity"] == 10
    assert totals["paid"]["source"] == "tiktok_line_item_sale_price"
    assert totals["paid"]["estimated"] is False

    coverage = body["totals"]["priceCoverage"]
    assert coverage["eligibleLineCount"] == 2
    assert coverage["eligibleQuantity"] == 10
    assert coverage["excludedValidQuantity"] == 0
    assert coverage["missingObservationLineCount"] == 0
    assert coverage["missingCurrencyQuantity"] == 0
    assert coverage["fxUnavailableQuantity"] == 0


def test_price_stats_odd_even_median_zero_and_missing(api_client, readonly_key, db_engine):
    """奇/偶中位数、单观察、显式 0 有效、缺价 → null（绝不 0）。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_MEDIAN")
        odd = _seed_spu(sess, shop, "TEST_PRICE_SPU_ODD")
        even = _seed_spu(sess, shop, "TEST_PRICE_SPU_EVEN")
        zero = _seed_spu(sess, shop, "TEST_PRICE_SPU_ZERO")
        missing = _seed_spu(sess, shop, "TEST_PRICE_SPU_MISSING")
        for spu in (odd, even, zero, missing):
            _seed_manual_cost(sess, spu, "10")

        # 奇数件：20×1 + 50×2 + 80×2 = 5 件 → 中位数 rank 3 = 50
        for index, (original, paid, qty) in enumerate(
            (("20", "18", "1"), ("50", "45", "2"), ("80", "72", "2")), start=1
        ):
            order = _seed_order(
                sess,
                shop,
                order_id=f"TEST_PRICE_ORDER_ODD_{index}",
                status=PAID_STATUS,
            )
            line = _seed_line(
                sess,
                order,
                odd,
                line_ext=f"TEST_PRICE_LINE_ODD_{index}",
                qty=qty,
            )
            _seed_observation(
                sess,
                shop=shop,
                order=order,
                line_ext=line.external_line_id,
                spu=odd,
                qty=qty,
                original=original,
                paid=paid,
            )
        # 偶数件：10×2 + 40×2 = 4 件 → 中位数 (10+40)/2 = 25
        for index, (original, paid) in enumerate((("10", "9"), ("40", "36")), start=1):
            order = _seed_order(
                sess,
                shop,
                order_id=f"TEST_PRICE_ORDER_EVEN_{index}",
                status=PAID_STATUS,
            )
            line = _seed_line(
                sess,
                order,
                even,
                line_ext=f"TEST_PRICE_LINE_EVEN_{index}",
                qty="2",
            )
            _seed_observation(
                sess,
                shop=shop,
                order=order,
                line_ext=line.external_line_id,
                spu=even,
                qty="2",
                original=original,
                paid=paid,
            )
        # 显式 0：有效观察，进分母且均值/中位数为 0.0000
        order_zero = _seed_order(
            sess, shop, order_id="TEST_PRICE_ORDER_ZERO", status=PAID_STATUS
        )
        line_zero = _seed_line(
            sess, order_zero, zero, line_ext="TEST_PRICE_LINE_ZERO", qty="1"
        )
        _seed_observation(
            sess,
            shop=shop,
            order=order_zero,
            line_ext=line_zero.external_line_id,
            spu=zero,
            qty="1",
            original="0",
            paid="0",
        )
        # 缺原价：paid 有效、original MISSING → original 全 null + missing 计数
        order_missing = _seed_order(
            sess, shop, order_id="TEST_PRICE_ORDER_MISSING", status=PAID_STATUS
        )
        line_missing = _seed_line(
            sess, order_missing, missing, line_ext="TEST_PRICE_LINE_MISSING", qty="2"
        )
        _seed_observation(
            sess,
            shop=shop,
            order=order_missing,
            line_ext=line_missing.external_line_id,
            spu=missing,
            qty="2",
            original=None,
            original_status="MISSING",
            paid="5",
        )
        _commit(sess)
        shop_pk = shop.id

    body = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    items = _items(body)

    odd_original = _metric(items["TEST_PRICE_SPU_ODD"], "originalSale")
    assert odd_original["mean"] == m4((Decimal(20) + Decimal(100) + Decimal(160)) / 5)
    assert odd_original["median"] == "50.0000"
    assert odd_original["eligibleQuantity"] == 5
    odd_paid = _metric(items["TEST_PRICE_SPU_ODD"], "paid")
    assert odd_paid["mean"] == m4(Decimal(252) / 5)
    assert odd_paid["median"] == "45.0000"

    even_original = _metric(items["TEST_PRICE_SPU_EVEN"], "originalSale")
    assert even_original["mean"] == "25.0000"
    assert even_original["median"] == "25.0000"
    assert even_original["eligibleQuantity"] == 4

    zero_paid = _metric(items["TEST_PRICE_SPU_ZERO"], "paid")
    assert zero_paid["mean"] == "0.0000"
    assert zero_paid["median"] == "0.0000"
    assert zero_paid["observedQuantity"] == 1
    assert zero_paid["status"] == "complete"

    missing_original = _metric(items["TEST_PRICE_SPU_MISSING"], "originalSale")
    assert missing_original["mean"] is None
    assert missing_original["median"] is None
    assert missing_original["observedQuantity"] == 0
    assert missing_original["missingQuantity"] == 2
    assert missing_original["missingLineCount"] == 1
    assert missing_original["coverageRatio"] == "0.0000"
    assert missing_original["status"] == "partial"
    assert missing_original["source"] == "tiktok_line_item_original_price"
    missing_paid = _metric(items["TEST_PRICE_SPU_MISSING"], "paid")
    assert missing_paid["mean"] == "5.0000"
    assert missing_paid["status"] == "complete"


# ─── 2. population 范围与排除原因 ────────────────────────────────────


def test_price_stats_exclude_unpaid_on_hold_cancelled_gift_and_unknown(
    api_client, readonly_key, db_engine
):
    """统计范围 = 经营窗口内已付款商品件；每种排除原因互斥且各自出计数。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_POPULATION")
        spu = _seed_spu(sess, shop, "TEST_PRICE_SPU_POPULATION")
        _seed_manual_cost(sess, spu, "7")
        cases = (
            ("TEST_PRICE_POP_ELIGIBLE", PAID_STATUS, "2", "NOT_GIFT", "OBSERVED"),
            ("TEST_PRICE_POP_UNPAID", "UNPAID", "3", "NOT_GIFT", "OBSERVED"),
            ("TEST_PRICE_POP_ONHOLD", "ON_HOLD", "1", "NOT_GIFT", "OBSERVED"),
            ("TEST_PRICE_POP_CANCELLED", "CANCELLED", "4", "NOT_GIFT", "OBSERVED"),
            ("TEST_PRICE_POP_GIFT", PAID_STATUS, "5", "GIFT", "OBSERVED"),
            ("TEST_PRICE_POP_UNKNOWNGIFT", PAID_STATUS, "6", "UNKNOWN", "OBSERVED"),
            ("TEST_PRICE_POP_UNKNOWNSTATUS", "SOMETHING_ELSE", "7", "NOT_GIFT", "OBSERVED"),
            ("TEST_PRICE_POP_BADQTY", PAID_STATUS, "8", "NOT_GIFT", "INVALID_ZERO"),
        )
        for order_id, status, qty, gift, quantity_status in cases:
            order = _seed_order(sess, shop, order_id=order_id, status=status)
            line = _seed_line(
                sess, order, spu, line_ext=f"{order_id}_LINE", qty=qty
            )
            _seed_observation(
                sess,
                shop=shop,
                order=order,
                line_ext=line.external_line_id,
                spu=spu,
                qty=qty,
                quantity_status=quantity_status,
                original="30",
                paid="25",
                gift_status=gift,
                parent_payment_status=status,
            )
        # 无观察的已付款行 → missingObservationLineCount
        order_no_obs = _seed_order(
            sess, shop, order_id="TEST_PRICE_POP_NOOBS", status=PAID_STATUS
        )
        _seed_line(sess, order_no_obs, spu, line_ext="TEST_PRICE_POP_NOOBS_LINE", qty="9")
        _commit(sess)
        shop_pk = shop.id

    body = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    item = _items(body)["TEST_PRICE_SPU_POPULATION"]
    coverage = item["priceCoverage"]
    assert coverage["eligibleLineCount"] == 1
    assert coverage["eligibleQuantity"] == 2
    assert coverage["excludedUnpaidQuantity"] == 3
    assert coverage["excludedOnHoldQuantity"] == 1
    assert coverage["excludedCancelledQuantity"] == 4
    assert coverage["excludedGiftQuantity"] == 5
    assert coverage["unknownGiftQuantity"] == 6
    assert coverage["unknownStatusQuantity"] == 7
    assert coverage["invalidQuantityLineCount"] == 1
    assert coverage["missingObservationLineCount"] == 1
    # 已知有效件数被互斥排除的合计 = 3+1+4+5+6+7
    assert coverage["excludedValidQuantity"] == 26

    paid = _metric(item, "paid")
    assert paid["eligibleQuantity"] == 2
    assert paid["observedQuantity"] == 2
    assert paid["mean"] == "25.0000"
    assert paid["median"] == "25.0000"
    assert paid["status"] == "complete"
    assert _metric(item, "purchase")["mean"] == "7.0000"


def test_price_stats_coverage_isolation_is_per_spu(api_client, readonly_key, db_engine):
    """§5.3 coverage 夹具：A 不继承 B 的取消/缺币种计数；C 只剩排除行也保留 item。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_ISOLATION")
        spu_a = _seed_spu(sess, shop, "TEST_PRICE_SPU_ISO_A")
        spu_b = _seed_spu(sess, shop, "TEST_PRICE_SPU_ISO_B")
        spu_c = _seed_spu(sess, shop, "TEST_PRICE_SPU_ISO_C")
        for spu in (spu_a, spu_b, spu_c):
            _seed_manual_cost(sess, spu, "10")

        order_a = _seed_order(
            sess, shop, order_id="TEST_PRICE_ISO_ORDER_A", status=PAID_STATUS
        )
        line_a = _seed_line(sess, order_a, spu_a, line_ext="TEST_PRICE_ISO_LINE_A")
        _seed_observation(
            sess,
            shop=shop,
            order=order_a,
            line_ext=line_a.external_line_id,
            spu=spu_a,
            original="20",
            paid="18",
        )

        order_b_cancelled = _seed_order(
            sess, shop, order_id="TEST_PRICE_ISO_ORDER_B1", status="CANCELLED"
        )
        line_b_cancelled = _seed_line(
            sess, order_b_cancelled, spu_b, line_ext="TEST_PRICE_ISO_LINE_B1", qty="2"
        )
        _seed_observation(
            sess,
            shop=shop,
            order=order_b_cancelled,
            line_ext=line_b_cancelled.external_line_id,
            spu=spu_b,
            qty="2",
            original="20",
            paid="18",
            parent_payment_status="CANCELLED",
        )
        order_b_blank = _seed_order(
            sess, shop, order_id="TEST_PRICE_ISO_ORDER_B2", status=PAID_STATUS
        )
        line_b_blank = _seed_line(
            sess, order_b_blank, spu_b, line_ext="TEST_PRICE_ISO_LINE_B2", qty="4"
        )
        # currency 为空白（显式空串）：既不回退父订单币种，也不冒充 FX 不可用
        _seed_observation(
            sess,
            shop=shop,
            order=order_b_blank,
            line_ext=line_b_blank.external_line_id,
            spu=spu_b,
            qty="4",
            original="20",
            paid="18",
            currency=None,
        )

        order_c = _seed_order(
            sess, shop, order_id="TEST_PRICE_ISO_ORDER_C", status="CANCELLED"
        )
        line_c = _seed_line(
            sess, order_c, spu_c, line_ext="TEST_PRICE_ISO_LINE_C", qty="2"
        )
        _seed_observation(
            sess,
            shop=shop,
            order=order_c,
            line_ext=line_c.external_line_id,
            spu=spu_c,
            qty="2",
            original="20",
            paid="18",
            parent_payment_status="CANCELLED",
        )
        _commit(sess)
        shop_pk = shop.id

    body = _get(
        api_client,
        readonly_key,
        shop_pk=shop_pk,
        w_start=DAY,
        w_end=DAY,
        spu_ids="TEST_PRICE_SPU_ISO_A,TEST_PRICE_SPU_ISO_B,TEST_PRICE_SPU_ISO_C",
    )
    items = _items(body)
    assert set(items) == {
        "TEST_PRICE_SPU_ISO_A",
        "TEST_PRICE_SPU_ISO_B",
        "TEST_PRICE_SPU_ISO_C",
    }

    coverage_a = items["TEST_PRICE_SPU_ISO_A"]["priceCoverage"]
    assert coverage_a == {
        "eligibleLineCount": 1,
        "eligibleQuantity": 1,
        "excludedUnpaidQuantity": 0,
        "excludedOnHoldQuantity": 0,
        "excludedCancelledQuantity": 0,
        "excludedGiftQuantity": 0,
        "unknownGiftQuantity": 0,
        "unknownStatusQuantity": 0,
        "invalidQuantityLineCount": 0,
        "excludedValidQuantity": 0,
        "missingCurrencyQuantity": 0,
        "fxUnavailableQuantity": 0,
        "missingObservationLineCount": 0,
    }

    coverage_b = items["TEST_PRICE_SPU_ISO_B"]["priceCoverage"]
    assert coverage_b["eligibleLineCount"] == 1
    assert coverage_b["eligibleQuantity"] == 4
    assert coverage_b["excludedCancelledQuantity"] == 2
    assert coverage_b["excludedValidQuantity"] == 2
    assert coverage_b["missingCurrencyQuantity"] == 4
    assert coverage_b["fxUnavailableQuantity"] == 0
    # 观察值 status=OBSERVED 但币种空白 → 该 metric 记 invalid（不是 missing）
    paid_b = _metric(items["TEST_PRICE_SPU_ISO_B"], "paid")
    assert paid_b["observedQuantity"] == 0
    assert paid_b["invalidQuantity"] == 4
    assert paid_b["missingQuantity"] == 0
    assert paid_b["mean"] is None
    assert paid_b["status"] == "partial"

    coverage_c = items["TEST_PRICE_SPU_ISO_C"]["priceCoverage"]
    assert coverage_c["eligibleLineCount"] == 0
    assert coverage_c["eligibleQuantity"] == 0
    assert coverage_c["excludedCancelledQuantity"] == 2
    assert coverage_c["excludedValidQuantity"] == 2
    paid_c = _metric(items["TEST_PRICE_SPU_ISO_C"], "paid")
    assert paid_c["mean"] is None
    assert paid_c["median"] is None
    assert paid_c["eligibleQuantity"] == 0
    assert paid_c["status"] == "no_samples"
    assert paid_c["source"] == "none"
    assert paid_c["coverageRatio"] is None

    totals_coverage = body["totals"]["priceCoverage"]
    assert totals_coverage["eligibleLineCount"] == 2
    assert totals_coverage["eligibleQuantity"] == 5
    assert totals_coverage["excludedCancelledQuantity"] == 4
    assert totals_coverage["excludedValidQuantity"] == 4
    assert totals_coverage["missingCurrencyQuantity"] == 4
    assert totals_coverage["fxUnavailableQuantity"] == 0
    assert totals_coverage["unknownGiftQuantity"] == 0


def test_price_stats_empty_focus_returns_empty_focused_report(
    api_client, readonly_key, db_engine
):
    """空选择（focused 无成员）→ 空关注报告（V2 固定契约），不回退整店。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_EMPTY")
        spu = _seed_spu(sess, shop, "TEST_PRICE_SPU_EMPTY")
        _seed_manual_cost(sess, spu, "10")
        order = _seed_order(
            sess, shop, order_id="TEST_PRICE_EMPTY_ORDER", status=PAID_STATUS
        )
        line = _seed_line(sess, order, spu, line_ext="TEST_PRICE_EMPTY_LINE")
        _seed_observation(
            sess, shop=shop, order=order, line_ext=line.external_line_id, spu=spu
        )
        _commit(sess)
        shop_pk = shop.id

    body = _get(
        api_client, readonly_key, shop_pk=shop_pk, scope="focused", w_start=DAY, w_end=DAY
    )
    whole = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    # 空关注清单返回空报告，不回退到整店。
    assert body["items"] == []
    assert body["total"] == 0
    assert body["totals"] == {}
    assert body["meta"]["reportScope"] == {
        "version": 2, "kind": "focused", "shopPk": str(shop_pk), "baseCount": 0,
        "focusedCount": 0, "idleCount": 0, "emptyFocus": True,
    }
    # 整店读取仍返回价格统计口径。
    assert whole["total"] == 1
    assert "priceStats" in whole["totals"]
    assert whole["meta"]["priceSort"] is None
    assert whole["meta"]["priceCurrency"] == "CNY"


def test_price_stats_no_samples_for_missing_observation(
    api_client, readonly_key, db_engine
):
    """有已付款件但没有任何观察 → no_samples + missingObservationLineCount，不进比率。"""
    with Session(db_engine) as sess:
        shop = _seed_shop(sess, "TEST_PRICE_SHOP_NOOBS")
        spu = _seed_spu(sess, shop, "TEST_PRICE_SPU_NOOBS")
        _seed_manual_cost(sess, spu, "10")
        order = _seed_order(
            sess, shop, order_id="TEST_PRICE_NOOBS_ORDER", status=PAID_STATUS
        )
        _seed_line(sess, order, spu, line_ext="TEST_PRICE_NOOBS_LINE", qty="3")
        _commit(sess)
        shop_pk = shop.id

    body = _get(api_client, readonly_key, shop_pk=shop_pk, w_start=DAY, w_end=DAY)
    item = _items(body)["TEST_PRICE_SPU_NOOBS"]
    coverage = item["priceCoverage"]
    assert coverage["eligibleLineCount"] == 0
    assert coverage["eligibleQuantity"] == 0
    assert coverage["missingObservationLineCount"] == 1
    assert _metric(item, "paid")["status"] == "no_samples"
    assert _metric(item, "paid")["mean"] is None
