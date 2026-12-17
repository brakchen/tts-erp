"""边界用例：默认采购价、部分退款盈亏平衡、严格 full-loss 排除、all_shops 与表格视图（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

import re
from decimal import Decimal

import pytest

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api._spu_roi_page import _react_profitability_source
from tests.api._spu_roi_seed import (
    _fetch_spu_line_id,
    _seed,
    _seed_ad_dump,
    _seed_case,
    _seed_order_line,
    _seed_scenario_a,
    _seed_shop,
    _seed_spu,
)
from tests.api._spu_roi_support import K1_CNY, PAID_ORDER_STATUS, cny4_from_usd
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    RowView,
    _context,
)

# ═════════════════════════════════════════════════════════════════════
# §3.5 D2 零值落库 + D4 全损 38301 + D5/COGS_kept 防御钳位 + 成本层穿透
# ═════════════════════════════════════════════════════════════════════


def _seed_tracking_event_overseas(
    sess, *, order_pk: int, action_code: int = 38301
) -> int:
    """插入包裹 + 38301 海外到达事件，助全损口径测试（v9）。

    注意：fulfillment.shipments 无 shop_pk 列（2026-09-13 修），按 order_pk 挂。
    """
    ship_pk = sess.execute(
        text(
            "INSERT INTO fulfillment.shipments ("
            " order_pk, external_package_id, tracking_number,"
            " provider_name, status, shipped_at"
            ") SELECT :op, 'TEST_PKG', 'TN_001', 'TEST',"
            " 'in_transit', coalesce(so.paid_at, so.order_time)"
            " FROM commerce.sales_orders so"
            " WHERE so.id = :op"
            " RETURNING id"
        ),
        {"op": order_pk},
    ).scalar_one()
    sess.execute(
        text(
            "INSERT INTO fulfillment.tracking_events ("
            " shipment_id, external_event_key, action_code, event_at, description"
            ") VALUES (:sp, :eek, :ac, now(), 'TEST 到达海外')"
        ),
        {"sp": ship_pk, "ac": action_code, "eek": f"TEST_EV_{ship_pk}_{action_code}"},
    )
    return ship_pk


def test_spu_roi_without_purchase_price_uses_default(api_client, readonly_key, db_engine):
    """缺少统一采购价的商品仍使用明确标记的 DEFAULT_K1 估算。"""
    with Session(db_engine) as sess:
        spu_id = "TEST_ROI_SPU_PRICE_DIRECT"
        shop_pk = _seed_shop(sess, "TEST_SELLER_PRICE")
        spu_pk = _seed_spu(sess, shop_pk, spu_id)
        _seed_order_line(
            sess,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_ORDER_PRICE",
            status=PAID_ORDER_STATUS,
            line_ext="TEST_LINE_PRICE",
            qty="2",
            unit_price="526600",
            paid=True,  # $20
        )
        sess.commit()

    h = {"Authorization": f"Bearer {readonly_key}"}
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": spu_id},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["cost_source"] == "DEFAULT_K1", item
    assert Decimal(item["unit_cost_used"]) == K1_CNY


# ═════════════════════════════════════════════════════════════════════
# 严格全损口径：部分退款和仅到海外的取消单不计全损；
# 国内取消 ≠ 全损；取消率只计国内取消。
# ═════════════════════════════════════════════════════════════════════


def _seed_refund_only_breakeven(sess) -> int:
    seller = "TEST_SELLER_REFUND_ONLY_BE"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_REFUND_ONLY_BE")
    _seed_ad_dump(
        sess,
        seller=seller,
        product_id="TEST_ROI_REFUND_ONLY_BE",
        campaign_id="TEST_CAMP_REFUND_ONLY_BE",
        spend="10.00",
        orders="1",
        gmv="100.00",
    )
    order_pk = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_REFUND_ONLY_BE",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_REFUND_ONLY_BE",
        qty="10",
        unit_price="263300",
        paid=True,
    )
    line_pk = _fetch_spu_line_id(sess, "TEST_ORDER_REFUND_ONLY_BE")
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=order_pk,
        ext_case="TEST_CASE_REFUND_ONLY_BE",
        case_type="REFUND_ONLY",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(line_pk, "TEST_CLINE_REFUND_ONLY_BE", "1", "263300")],
    )
    return spu_pk


def test_partial_refund_keeps_row_and_global_breakeven_cogs(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as session:
        _seed(session, _seed_refund_only_breakeven)

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_REFUND_ONLY_BE"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    item = body["items"][0]
    totals = body["totals"]
    assert item["refund_only_qty"] == 1
    assert item["strict_full_loss_cost"] == "0.0000"
    assert item["roi_breakeven"] == "19.56"
    assert totals["roi_breakeven"] == item["roi_breakeven"]
    assert Decimal(item["current_net_profit"]) < 0
    assert Decimal(item["roi_real"]) < Decimal(item["roi_breakeven"])


def _seed_strict_exclusion_scenario(sess) -> int:
    """严格全损排除场景：部分退款、未全退的海外取消与国内取消。

    - 有效单 TEST_ORDER_V9_1：DELIVERED 已付 4 件 × 263,300 VND ($10) = $40
      - 完结退货 RETURN_AND_REFUND 1 件，无严格全损证据
      - 完结仅退款 REFUND_ONLY 1 件，属于部分退款
    - 海外取消单 TEST_ORDER_V9_2：CANCELLED 已付 2 件 × $10 + 38301，未全退
    - 国内取消单 TEST_ORDER_V9_3：CANCELLED 已付 1 件 × $10，无物流 → 非全损

    期望：严格全损订单数、件数和成本均为 0；
      cancelled_order_count = 2（信息列=全部取消单）、domestic=1/overseas=1、
      cancel_rate = 1/(1+1) = 0.50（只计国内取消；若含海外取消则错为 0.67）。
    """
    seller = "TEST_SELLER_V9"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_V9")
    o1 = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_V9_1",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_V9_1",
        qty="4",
        unit_price="263300",
        paid=True,
    )
    line1 = _fetch_spu_line_id(sess, "TEST_ORDER_V9_1")
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=o1,
        ext_case="TEST_CASE_V9_1",
        case_type="RETURN_AND_REFUND",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(line1, "TEST_CLINE_V9_1", "1", "263300")],
    )
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=o1,
        ext_case="TEST_CASE_V9_2",
        case_type="REFUND_ONLY",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(line1, "TEST_CLINE_V9_2", "1", "263300")],
    )
    o2 = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_V9_2",
        status="CANCELLED",
        line_ext="TEST_LINE_V9_2",
        qty="2",
        unit_price="263300",
        paid=True,
    )
    _seed_tracking_event_overseas(sess, order_pk=o2)
    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_V9_3",
        status="CANCELLED",
        line_ext="TEST_LINE_V9_3",
        qty="1",
        unit_price="263300",
        paid=True,
    )
    return spu_pk


def test_spu_roi_strict_full_loss_excludes_partial_refund_and_unrefunded_cancel(
    api_client, readonly_key, db_engine
):
    """部分退款、仅到海外但未全退的取消单均不计严格全损。"""
    with Session(db_engine) as sess:
        _seed(sess, _seed_strict_exclusion_scenario)

    h = {"Authorization": f"Bearer {readonly_key}"}
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_V9"}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1, body["items"]
    item = body["items"][0]

    # 部分退款和仅有海外事件的取消单均不计严格全损。
    assert item["strict_full_loss_qty"] == 0
    assert item["strict_full_loss_cancelled_qty"] == 0
    assert item["strict_full_loss_order_count"] == 0
    assert item["strict_full_loss_rate"] == "0.00"
    assert item["strict_full_loss_qty_rate"] == "0.00"
    assert item["strict_full_loss_cost"] == "0.0000"
    # 预测全损口径（全损=已送达全损+退货退款）：DELIVERED 的 o1 带完结
    # RETURN_AND_REFUND，虽非严格全损仍计入分子；o2/o3 无送达证据不进分母。
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：原断言两项均 == 1，
    # delivered_full_loss_rate == "1.0000"（已送达样本口径的当前预测字段，不属于 legacy）。
    assert item["projection_delivered_basis_order_count"] is None
    assert item["projection_delivered_full_loss_order_count"] is None
    assert item["delivered_full_loss_rate"] is None
    legacy_fields = {
        "full_loss_order_count", "full_loss_rate", "full_loss_qty",
        "full_loss_cancelled_qty", "full_loss_qty_rate", "return_loss",
        "cogs_full_loss_cancelled", "projection_full_loss_basis_order_count",
        "projection_basis_full_loss_order_count", "projection_basis_full_loss_qty",
        "pre_delivery_full_loss_rate",
        "settled_full_loss_rate", "projection_full_loss_qty_rate",
    }
    assert legacy_fields.isdisjoint(item)
    assert legacy_fields.isdisjoint(body["totals"])

    # 取消：信息列仍是全部取消单；分子仅国内取消，分母是全部 3 单。
    assert item["cancelled_order_count"] == 2
    assert item["total_orders"] == 3
    assert item["domestic_cancelled_order_count"] == 1
    assert item["overseas_cancelled_order_count"] == 1
    assert item["cancel_rate"] == "0.33"

    # 退款桶口径不变（退货+仅退款都在 refund_net）
    assert item["refund_return_qty"] == 1
    assert item["refund_only_qty"] == 1
    assert item["refund_net_amount"] == cny4_from_usd("20")


def test_spu_roi_all_date_preset_clears_both_bounds():
    """A preset applies its clicked snapshot immediately and clears both bounds for all history."""
    page = _react_profitability_source("index.tsx")
    preset = re.search(r"function preset\([^)]*\)\s*\{(.*?)\n  \}", page, re.DOTALL)
    assert preset is not None
    compact_preset = re.sub(r"\s+", "", preset[1])
    for call in (
        "setDateStart(start)",
        "setDateEnd(end)",
        "setDatePreset(presetId)",
        "applyReport(query.spuIds,query.keyword??'',{start,end,presetId})",
    ):
        assert call in compact_preset
    assert "flushDates" not in compact_preset and "scheduleDates" not in compact_preset
    assert "setTimeout" not in compact_preset
    assert "function flushDates" not in page and "dateTimer" not in page
    today_fn = re.search(r"function selectToday\(\)\s*\{([^}]+)\}", page)
    assert today_fn is not None
    compact_today = re.sub(r"\s+", "", today_fn[1])
    assert "constday=reportingDate(newDate())" in compact_today
    assert "preset(day,day,'today')" in compact_today
    compact_page = re.sub(r"\s+", "", page)
    for call in (
        "conststart=dates?dates.start:dateStart;",
        "constend=dates?dates.end:dateEnd;",
        "constpresetId=dates?dates.presetId:datePreset;",
        "if(blocked||invertedDates(start,end))return;",
        "url.searchParams.set('w_start',start)",
        "url.searchParams.set('w_end',end)",
        "wStart:start,wEnd:end",
        "datesTouched:true,presetId,offset:0",
        "setRevision((value)=>value+1)",
        "onApply={applyReport}",
    ):
        assert call in compact_page
    assert "blocked||dateInverted" not in compact_page
    query = _react_profitability_source("query.ts")
    assert "id: 'all', label: '全部历史', start: '', end: ''" in query
    assert "id === 'today' ? selectToday : () => preset(start, end, id)" in page
    assert "if (q.wStart) params.set('w_start', q.wStart)" in query
    assert "if (q.wEnd) params.set('w_end', q.wEnd)" in query


@pytest.mark.parametrize("boundary,inside", [
    ("2026-08-31T16:59:59+00:00", False),
    ("2026-08-31T17:00:00+00:00", True),
    ("2026-09-01T16:59:59+00:00", True),
    ("2026-09-01T17:00:00+00:00", False),
])
def test_all_shops_uses_vietnam_days_and_preserves_authorized_scope(
    api_client, readonly_key, db_engine, monkeypatch, boundary, inside
):
    """VN and GB shops use the same Vietnam day, including midnight boundaries."""
    shops = []
    with Session(db_engine) as session:
        for region in ("VN", "GB"):
            shop_pk = _seed_shop(session, f"TEST_ALL_SHOPS_{region}", region=region)
            spu_pk = _seed_spu(session, shop_pk, f"TEST_ALL_SPU_{region}")
            _seed_order_line(
                session, shop_pk=shop_pk, spu_pk=spu_pk,
                order_id=f"TEST_ALL_ORDER_{region}", status=PAID_ORDER_STATUS,
                line_ext=f"TEST_ALL_LINE_{region}", qty="1", unit_price="263300",
                paid=True, paid_iso=boundary,
            )
            shops.append((region, shop_pk, spu_pk))
        # A real catalog row outside the canonical authorization relation must
        # neither enter all-shop totals nor contribute date/region metadata.
        forbidden_pk = session.execute(text(
            "INSERT INTO commerce.shops (platform, shop_id, account_name, status, region) "
            "VALUES ('tiktok', 'TEST_ALL_UNAUTHORIZED', 'TEST hidden', 'active', 'US') RETURNING id"
        )).scalar_one()
        other_platform = session.execute(text(
            "INSERT INTO commerce.shops (platform, shop_id, account_name, status, region) "
            "VALUES ('miaoshou', 'TEST_ALL_OTHER_PLATFORM', 'TEST other', 'active', 'US') RETURNING id"
        )).scalar_one()
        _seed_spu(session, other_platform, "TEST_ALL_OTHER_PLATFORM_SPU")
        forbidden_spu = _seed_spu(session, forbidden_pk, "TEST_ALL_SPU_UNAUTHORIZED")
        _seed_order_line(
            session, shop_pk=forbidden_pk, spu_pk=forbidden_spu,
            order_id="TEST_ALL_HIDDEN_ORDER", status=PAID_ORDER_STATUS,
            line_ext="TEST_ALL_HIDDEN_LINE", qty="100", unit_price="263300",
            paid=True, paid_iso=boundary,
        )
        session.commit()
    from dataclasses import replace

    resolve_fee = _context._resolve_shop_fee
    rates = {shops[0][1]: Decimal("0.10"), shops[1][1]: Decimal("0.50")}

    def measured_fee(shop_pk, **kwargs):
        assert shop_pk in rates
        return replace(resolve_fee(shop_pk, **kwargs), fee_rate=rates[shop_pk])

    monkeypatch.setattr(_context, "_resolve_shop_fee", measured_fee)
    headers = {"Authorization": f"Bearer {readonly_key}"}
    dates = {"w_start": "2026-09-01", "w_end": "2026-09-01"}
    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={"scope": "all", "profit_basis": "model", **dates},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    expected_ids = {"TEST_ALL_SPU_VN", "TEST_ALL_SPU_GB"} if inside else set()
    assert {row["spu_id"] for row in body["items"]} == expected_ids
    assert body["totals"]["total_orders"] == (2 if inside else 0)
    assert body["totals"]["effective_order_count"] == (2 if inside else 0)
    assert body["meta"]["window"]["timezone"] == "Asia/Ho_Chi_Minh"
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：
    # 原断言 body["meta"]["projection"]["timezone"] == "Asia/Ho_Chi_Minh"
    assert body["meta"]["projection"]["status"] == "offline"
    for _, shop_pk, _ in shops:
        single = api_client.get(
            "/v2/analytics/spu-roi",
            headers=headers,
            params={"shop_pk": shop_pk, "profit_basis": "model", **dates},
        )
        assert single.status_code == 200, single.text
        for row in single.json()["items"]:
            global_row = next(item for item in body["items"] if item["spu_pk"] == row["spu_pk"])
            assert global_row["current_net_profit"] == row["current_net_profit"]
    # A full-history query includes both authorized shops; global counters are
    # summed across disjoint shops, and pagination never changes those totals.
    every = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={"scope": "all", "profit_basis": "model", "limit": 1},
    )
    assert every.status_code == 200, every.text
    assert every.json()["total"] == 2
    assert len(every.json()["items"]) == 1
    assert every.json()["totals"]["total_orders"] == 2
    assert every.json()["totals"]["effective_order_count"] == 2
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：
    # 原断言 meta["projection"]["sample_start"] is not None
    assert every.json()["meta"]["projection"]["status"] == "offline"
    complete = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={"scope": "all", "profit_basis": "model"},
    ).json()
    assert complete["total"] == 2
    # 2026-12-18 固定 V2 契约（#14）：view=table 随旧版契约下线，一律 422。
    retired = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={"scope": "all", "profit_basis": "model", "view": "table"},
    )
    assert retired.status_code == 422, retired.text


def test_all_shops_rejects_ambiguous_scope_and_accepts_unknown_region(api_client, readonly_key, db_engine):
    headers = {"Authorization": f"Bearer {readonly_key}"}
    bad = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={"scope": "all", "shop_pk": 7, "profit_basis": "model"},
    )
    assert bad.status_code == 422
    with Session(db_engine) as session:
        shop_pk = _seed_shop(session, "TEST_ALL_UNKNOWN_ZONE", region="US")
        _seed_spu(session, shop_pk, "TEST_ALL_UNKNOWN_ZONE_SPU")
        session.commit()
    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={"scope": "all", "profit_basis": "model", "w_start": "2026-09-01"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["meta"]["window"]["timezone"] == "Asia/Ho_Chi_Minh"


def test_view_table_is_rejected_by_the_v2_contract(
    api_client, readonly_key, db_engine
):
    """2026-12-18 固定 V2 契约（#14）：view=table 随旧版契约下线，一律 422。"""
    with Session(db_engine) as sess:
        pk = _seed(sess, _seed_scenario_a)
        shop_pk = sess.execute(
            text("SELECT shop_pk FROM commerce.products_spu WHERE id=:pk"), {"pk": pk}
        ).scalar_one()
    headers = {"Authorization": f"Bearer {readonly_key}"}
    params = {"shop_pk": shop_pk, "profit_basis": "model", "limit": 100}
    overview = api_client.get("/v2/analytics/spu-roi", headers=headers, params=params)
    assert overview.status_code == 200, overview.text
    rejected = api_client.get(
        "/v2/analytics/spu-roi", headers=headers, params={**params, "view": "table"}
    )
    assert rejected.status_code == 422, rejected.text


def test_listing_reader_keeps_global_order_across_pages(db_engine):
    """域读 read_listing 仍按表排序字段保持全局顺序与分页。"""
    from tts_erp_v2.analytics.spu_profitability import (
        SortDirection,
        SortField,
        read_listing,
    )
    from tts_erp_v2.analytics.spu_profitability._listing import TABLE_SORT_FIELDS

    with Session(db_engine) as sess:
        main_pk = _seed_scenario_a(sess)
        shop_pk = sess.execute(
            text("SELECT shop_pk FROM commerce.products_spu WHERE id=:pk"), {"pk": main_pk}
        ).scalar_one()
        for index, spend in enumerate(("0", "10", "10", "30")):
            product_id = f"TEST_TABLE_{index}"
            _seed_spu(
                sess, shop_pk, product_id,
                status="DEACTIVATE" if index == 3 else "ACTIVATE",
            )
            _seed_ad_dump(
                sess, seller="TEST_SELLER_A", product_id=product_id,
                campaign_id=f"TEST_TABLE_CAMP_{index}", spend=spend, orders="0", gmv="0",
            )
        _seed_spu(sess, shop_pk, "TEST_TABLE_IDLE")
        sess.commit()

    scope = ProfitScope(shop_pk=shop_pk, include_inactive=True)
    for sort in sorted(TABLE_SORT_FIELDS):
        with Session(db_engine) as sess:
            full = read_listing(
                sess, scope=scope,
                view=RowView(
                    sort=SortField(sort), direction=SortDirection.ASC, limit=100
                ),
            )
            page = read_listing(
                sess, scope=scope,
                view=RowView(
                    sort=SortField(sort), direction=SortDirection.ASC, limit=2, offset=1
                ),
            )
        assert full.total == page.total == 5, sort
        assert [item["spu_pk"] for item in page.items] == [
            item["spu_pk"] for item in full.items[1:3]
        ], sort
