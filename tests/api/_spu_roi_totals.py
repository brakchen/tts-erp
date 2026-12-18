"""跨 SPU 汇总去重、退款归属与采购成本来源用例（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

from decimal import Decimal

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api._spu_roi_scenarios import _seed_spu_manual, _seed_unpaid_refund_spu
from tests.api._spu_roi_seed import (
    _seed,
    _seed_ad_dump,
    _seed_case,
    _seed_cross_spu_orders,
    _seed_extra_order_line,
    _seed_order_line,
    _seed_settlement,
    _seed_shop,
    _seed_spu,
)
from tests.api._spu_roi_support import (
    FEE_BASELINE,
    K1_CNY,
    PAID_ORDER_STATUS,
    USD_CNY,
    Q,
    cny4_from_usd,
    m2,
    m4,
)


def test_spu_roi_totals_cross_spu_dedup_and_gmv_split(
    api_client, readonly_key, db_engine
):
    """review MINOR:一张跨 SPU 的订单(两 SPU 各一行)在 totals 里只计一次。

    - 行加总 ∑order_count = 2(X/Y 各 1)≠ totals.order_count = 1(全局去重)
    - 已付被取消同理:totals.cancelled_order_count = 1
    - GMV 拆分:X/Y 各分摊有效 10 USD + 取消原额 5 USD；API 统一换算 CNY
    """
    with Session(db_engine) as sess:
        x, _y = _seed(sess, _seed_cross_spu_orders)
        shop_pk = sess.execute(
            text("SELECT shop_pk FROM commerce.products_spu WHERE id = :spu_pk"),
            {"spu_pk": x},
        ).scalar_one()
        _seed_spu(
            sess,
            shop_pk,
            "TEST_ROI_SPU_X_EXTRA",
            title="TEST selector title needle",
        )
        other_shop_pk = _seed_shop(sess, "TEST_SELLER_XY_OTHER")
        _seed_spu(sess, other_shop_pk, "TEST_ROI_SPU_X", title="other shop")
        sess.commit()

    h = {"Authorization": f"Bearer {readonly_key}"}
    r = api_client.get("/v2/analytics/spu-roi", headers=h, params={"scope": "all", "profit_basis": "model", "q": Q})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2, body["items"]
    row_sum_orders = sum(i["order_count"] for i in body["items"])
    assert row_sum_orders == 2  # X、Y 行各计 1
    # 参照读：整店一次、全授权范围一次，用来锁定「目录过滤不收窄 totals」。
    whole_shop = api_client.get(
        "/v2/analytics/spu-roi", headers=h, params={"shop_pk": shop_pk, "profit_basis": "model"}
    ).json()
    whole_scope = api_client.get(
        "/v2/analytics/spu-roi", headers=h, params={"scope": "all", "profit_basis": "model"}
    ).json()
    t = body["totals"]
    assert t["row_count"] == whole_scope["totals"]["row_count"]
    assert t["order_count"] == 1, "跨 SPU 订单在 totals 应全局去重"
    assert t["cancelled_order_count"] == 1
    assert t["total_orders"] == 2
    assert t["sales"] == cny4_from_usd("20")  # 10+10(行级各自归属)
    assert t["gmv"] == cny4_from_usd("30")  # 有效 20 + 取消原额 10
    # 单行归属校验:每 SPU 只带自己那行金额
    by_id = {i["spu_id"]: i for i in body["items"]}
    assert by_id["TEST_ROI_SPU_X"]["sales"] == cny4_from_usd("10")
    assert by_id["TEST_ROI_SPU_Y"]["sales"] == cny4_from_usd("10")
    assert by_id["TEST_ROI_SPU_X"]["order_count"] == 1
    assert by_id["TEST_ROI_SPU_Y"]["order_count"] == 1
    # 行和大盘公式相同，但多 SPU 订单数量必须在大盘范围重新去重。
    assert sum(i["total_orders"] for i in body["items"]) == 4
    assert t["total_orders"] == 2
    assert sum(i["effective_order_count"] for i in body["items"]) == 2
    assert t["effective_order_count"] == 1
    assert {i["effective_order_rate"] for i in body["items"]} == {"0.5000"}
    assert t["effective_order_rate"] == "0.5000"
    assert {i["cancel_rate"] for i in body["items"]} == {"0.50"}
    assert t["cancel_rate"] == "0.5000"
    # Projection order counts are also order-dimension facts: the same shared
    # unsettled order appears in both SPU rows but once in dashboard totals.
    assert sum(i["unsettled_order_count"] for i in body["items"]) == 2
    assert t["unsettled_order_count"] == 1
    assert sum(i["unresolved_unsettled_order_count"] for i in body["items"]) == 2
    assert t["unresolved_unsettled_order_count"] == 1

    filtered = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"shop_pk": shop_pk, "profit_basis": "model", "q": "TEST_ROI_SPU_X"},
    ).json()
    assert filtered["total"] == 1
    assert filtered["items"][0]["spu_id"] == "TEST_ROI_SPU_X"
    assert filtered["totals"]["row_count"] == whole_shop["totals"]["row_count"]
    assert filtered["totals"]["order_count"] == 1

    # 精确 SPU scope 必须同时约束 items 与大盘；中文/英文逗号、空格、重复值
    # 等价，且跨 SPU 共享订单仍由大盘做 distinct。
    selected = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={
            "shop_pk": shop_pk,
            "profit_basis": "model",
            "spu_ids": " TEST_ROI_SPU_X，TEST_ROI_SPU_Y,TEST_ROI_SPU_X ",
        },
    )
    assert selected.status_code == 200, selected.text
    selected_body = selected.json()
    assert {item["spu_id"] for item in selected_body["items"]} == {
        "TEST_ROI_SPU_X",
        "TEST_ROI_SPU_Y",
    }
    assert selected_body["total"] == 2
    assert selected_body["totals"]["row_count"] == whole_shop["totals"]["row_count"]
    assert selected_body["totals"]["order_count"] == 1
    assert selected_body["totals"]["cancelled_order_count"] == 1

    only_x = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"shop_pk": shop_pk, "profit_basis": "model", "spu_ids": "TEST_ROI_SPU_X"},
    )
    assert only_x.status_code == 200, only_x.text
    only_x_body = only_x.json()
    assert [item["spu_id"] for item in only_x_body["items"]] == [
        "TEST_ROI_SPU_X"
    ]
    assert only_x_body["total"] == 1
    # 大盘 totals 是宽集合:spu_ids 不收窄它,row_count 与整店读取一致
    # (含没有活动的 X_EXTRA);金额仍只来自有活动的 X/Y。
    assert only_x_body["totals"]["row_count"] == whole_shop["totals"]["row_count"]
    assert only_x_body["totals"]["order_count"] == 1
    assert only_x_body["totals"]["cancelled_order_count"] == 1
    assert only_x_body["totals"]["gmv"] == cny4_from_usd("30")

    options = api_client.get(
        "/v2/commerce/channel-product-options",
        headers=h,
        params={
            "shop_pk": shop_pk,
            "spu_ids": "TEST_ROI_SPU_X，TEST_ROI_SPU_Y",
        },
    )
    assert options.status_code == 200, options.text
    assert [option["spu_id"] for option in options.json()] == [
        "TEST_ROI_SPU_X",
        "TEST_ROI_SPU_Y",
    ]
    searched_options = api_client.get(
        "/v2/commerce/channel-product-options",
        headers=h,
        params={"shop_pk": shop_pk, "q": "title needle"},
    )
    assert searched_options.status_code == 200, searched_options.text
    assert [option["spu_id"] for option in searched_options.json()] == [
        "TEST_ROI_SPU_X_EXTRA"
    ]

    # The same cross-SPU order also counts once when it becomes a settled
    # projection sample, even though each SPU row reports one sample order.
    with Session(db_engine) as sess:
        shared_order_pk = sess.execute(
            text(
                "SELECT id FROM commerce.sales_orders "
                "WHERE order_id = 'TEST_ORDER_XY1'"
            )
        ).scalar_one()
        _seed_settlement(
            sess,
            order_pk=shared_order_pk,
            external_id="TEST_TXN_XY1",
            amount_vnd="526600",
        )
        sess.commit()
    settled_scope = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={
            "shop_pk": shop_pk,
            "profit_basis": "model",
            "spu_ids": "TEST_ROI_SPU_X,TEST_ROI_SPU_Y",
        },
    ).json()
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：行级 projection_basis_order_count
    # 置 None，无法再行求和（原断言 sum(...) == 2）。
    assert all(
        item["projection_basis_order_count"] is None
        for item in settled_scope["items"]
    )
    assert settled_scope["totals"]["projection_basis_order_count"] == 1
    assert settled_scope["totals"]["unsettled_order_count"] == 0


def _seed_refund_on_shared_order_y_line(sess) -> tuple[int, int]:
    """跨 SPU 订单退款归属(P2-1 回归):O1 含 X/Y 两行,仅 Y 行有退款 case。

    行级退款订单数必须按【行】归属:Y 的 refund_order_count=1/refund_rate_qty=1.00,
    X 保持 0.00(不能因同订单另一 SPU 行退款而虚增)。
    """
    seller = "TEST_SELLER_RY"
    shop_pk = _seed_shop(sess, seller)
    x = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_RY_X")
    y = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_RY_Y")
    o1 = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=x,
        order_id="TEST_ORDER_RY1",
        status="DELIVERED",
        line_ext="TEST_LINE_RY1",
        qty="1",
        unit_price="263300",
        paid=True,  # $10
    )
    _seed_extra_order_line(
        sess,
        order_id="TEST_ORDER_RY1",
        spu_pk=y,
        line_ext="TEST_LINE_RY2",
        qty="1",
        unit_price="263300",  # $10
    )
    y_line = sess.execute(
        text(
            "SELECT id FROM commerce.sales_order_lines "
            "WHERE order_pk = (SELECT id FROM commerce.sales_orders "
            "WHERE order_id = 'TEST_ORDER_RY1' LIMIT 1) "
            "AND external_line_id = 'TEST_LINE_RY2'"
        )
    ).scalar_one()
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=o1,
        ext_case="TEST_CASE_RY1",
        case_type="RETURN_AND_REFUND",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(y_line, "TEST_CLINE_RY1", "1", "263300")],
    )
    return x, y


def test_spu_roi_refund_order_count_attributed_to_own_line(
    api_client, readonly_key, db_engine
):
    """P2-1:退款订单数按行归属——共享订单仅 Y 行退款时,X 的退货率不虚增。"""
    with Session(db_engine) as sess:
        _seed(sess, _seed_refund_on_shared_order_y_line)

    h = {"Authorization": f"Bearer {readonly_key}"}
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_RY"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    by_id = {i["spu_id"]: i for i in body["items"]}
    assert set(by_id) == {"TEST_ROI_SPU_RY_X", "TEST_ROI_SPU_RY_Y"}
    assert by_id["TEST_ROI_SPU_RY_X"]["refund_rate_qty"] == "0.00"
    assert by_id["TEST_ROI_SPU_RY_X"]["refund_net_amount"] == "0.0000"
    assert (
        by_id["TEST_ROI_SPU_RY_Y"]["refund_rate_qty"] == "1.00"
    )  # 1 退货单 / 1 有效单
    assert by_id["TEST_ROI_SPU_RY_Y"]["refund_net_amount"] == cny4_from_usd("10")


def _seed_cod_and_unpaid_cancelled(sess) -> int:
    """全链状态口径回归场景(2026-09-06):COD 在途单 + 未收款取消单。

    - TEST_ROI_SPU_COD: 有效单(DELIVERED,paid,3×$10=$30)
    - COD 在途单(IN_TRANSIT,paid_at=NULL,行 2×$10=$20) → 算"有效订单"
    - 未收款取消单(CANCELLED,paid_at=NULL,行 1×$10=$10) → 算"取消单"

    2026-09-06 全链状态口径:行级与 totals 都不再卡 paid_at ——
    order_count=2(有效已付+COD在途)、cancelled=1、total=3;
    sales=50(含在途COD 20,不含取消)、gmv=60(含取消原额);
    派生 net_profit/units_sold 等也随行级 sales 走状态口径。
    """
    seller = "TEST_SELLER_COD"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_COD")
    _seed_ad_dump(
        sess,
        seller=seller,
        product_id="TEST_ROI_SPU_COD",
        campaign_id="TEST_CAMP_COD",
        spend="10.00",
        orders="3",
        gmv="30.00",
    )
    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_COD1",
        status="DELIVERED",
        line_ext="TEST_LINE_COD1",
        qty="3",
        unit_price="263300",
        paid=True,  # $30
    )
    # COD 在途:状态白名单但钱未收(paid_at 不落)
    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_COD2",
        status="IN_TRANSIT",
        line_ext="TEST_LINE_COD2",
        qty="2",
        unit_price="263300",
        paid=False,  # $20 未收款
    )
    # 未收款取消:CANCELLED 且 paid_at 无
    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_COD3",
        status="CANCELLED",
        line_ext="TEST_LINE_COD3",
        qty="1",
        unit_price="263300",
        paid=False,  # $10 未收款取消
    )
    return spu_pk


def test_spu_roi_totals_order_status_scope_cod_shop(
    api_client, readonly_key, db_engine
):
    """2026-09-06:全链状态口径(COD 店下单即算单)。

    行级与 totals 一致:销售/件数/单量不看 paid_at(COD 在途计入有效、
    未收款取消计入取消),GMV=全部原始行金额。金额主指标(净利润/ROI)
    跟随行级 sales 同步为状态口径。
    """
    with Session(db_engine) as sess:
        _seed(sess, _seed_cod_and_unpaid_cancelled)

    h = {"Authorization": f"Bearer {readonly_key}"}
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_COD"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    item = body["items"][0]
    # 行级也按状态口径(2026-09-06 全链):COD 在途算有效订单/件数/销售
    assert item["order_count"] == 2, "行级有效订单数含 COD 在途单"
    assert item["units_sold"] == 5  # 3(已收) + 2(在途)
    assert item["sales"] == cny4_from_usd("50")  # 30 + 20,含在途 COD
    assert item["refund_net_amount"] == "0.0000"
    # 派生:净现金 50 − COGS_all(5×4.4322=22.161) − spend 10 − fee(50×0.1156=5.78)
    assert item["platform_fee"] == cny4_from_usd(Decimal(50) * FEE_BASELINE)
    expected_net_profit = (
        Decimal(50) * USD_CNY * (Decimal(1) - FEE_BASELINE)
        - Decimal(5) * K1_CNY
        - Decimal(10) * USD_CNY
    )
    assert item["current_net_profit"] == m4(expected_net_profit)
    # 行内新列(2026-09-06 列集):销售=GMV全单(50+10 取消原额)、取消单量、取消率、退货率(单量)
    assert item["gmv_sales"] == cny4_from_usd("60"), "行内销售 = 有效销售 + 取消原额"
    assert item["cancelled_order_count"] == 1
    assert item["cancel_rate"] == m2(Decimal(1) / Decimal(3))  # 1/(2+1)=0.33
    assert item["refund_rate_qty"] == "0.00"  # 0 退货订单 / 2 有效单
    t = body["totals"]
    assert t["order_count"] == 2
    assert t["cancelled_order_count"] == 1, "未收款取消单应计入取消单(状态口径)"
    assert t["total_orders"] == 3
    assert t["sales"] == cny4_from_usd("50")  # 与行级一致 = 状态口径
    assert t["gmv"] == cny4_from_usd("60"), (
        "GMV=全部订单原始行金额(含在途COD与取消原额)"
    )


def test_spu_roi_manual_cost_source(api_client, readonly_key, db_engine):
    """人工维护的有效采购价统一返回 PURCHASE_PRICE，unit_cost_used 用真值。

    v10 公式（当前采购价，部分退款不计严格全损）统一输出 CNY:
      cost=25 CNY；部分退款 1 件 → strict_full_loss_qty=0
      net_revenue、广告消耗从原生币种换算为 CNY
      net_profit 等于旧 USD 结果 26.8925 ÷ cny_usd
      strict_full_loss_cost = 0 CNY
    """
    with Session(db_engine) as sess:
        spu_pk = _seed(sess, _seed_spu_manual)

    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_MANUAL"},
    )
    body = r.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["spu_pk"] == spu_pk
    assert item["cost_source"] == "PURCHASE_PRICE"
    assert Decimal(item["unit_cost_used"]) == Decimal(25)
    # 部分退款无严格全损证据。
    assert item["strict_full_loss_cost"] == "0.0000"
    # v10 net_profit（当前采购价 25 CNY 成本 + 未结算折算）
    assert item["current_net_profit"] == cny4_from_usd("26.8925")


def test_spu_roi_ignores_retained_miaoshou_purchase_price(
    api_client, readonly_key, db_engine
):
    """妙手历史成交价已从业务逻辑剥离：无人工成本时回退 DEFAULT_K1。"""
    spu_id = "TEST_ROI_PURCHASE_COST"
    with Session(db_engine) as sess:
        shop_pk = _seed_shop(sess, "TEST_ROI_PURCHASE_SELLER")
        spu_pk = _seed_spu(sess, shop_pk, spu_id)
        _seed_order_line(
            sess,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_ROI_PURCHASE_ORDER",
            status=PAID_ORDER_STATUS,
            line_ext="TEST_ROI_PURCHASE_LINE",
            qty="2",
            unit_price="526600",
            paid=True,
        )
        credential_id = sess.execute(
            text(
                "INSERT INTO integration.credentials "
                "(provider, external_account_id, ciphertext) "
                "VALUES ('miaoshou', 'TEST_ROI_PURCHASE_APP', "
                "decode(repeat('00', 32), 'hex')) RETURNING id"
            )
        ).scalar_one()
        sess.execute(
            text(
                "INSERT INTO miaoshou.purchase_prices "
                "(credential_id, miaoshou_shop_id, shop_pk, spu_id, unit_cost, "
                "currency, source_purchase_order_sn, source_item_id, "
                "source_purchase_at, resolution_status, evidence) "
                "VALUES (:credential_id, 'TEST_MS_PURCHASE', :shop_pk, :spu_id, "
                "27.2500, 'CNY', 'TEST_PURCHASE_ORDER', 'TEST_OFFER', "
                "now(), 'matched_shop', '{}'::jsonb)"
            ),
            {"credential_id": credential_id, "shop_pk": shop_pk, "spu_id": spu_id},
        )
        sess.commit()

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": spu_id},
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["cost_source"] == "DEFAULT_K1", item
    assert Decimal(item["unit_cost_used"]) == K1_CNY
    catalogue = api_client.get(
        "/v2/commerce/channel-products",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"shop_pk": shop_pk, "q": spu_id},
    )
    assert catalogue.status_code == 200, catalogue.text
    assert catalogue.json()[0]["unit_cost"] is None
    assert "purchase_unit_cost" not in catalogue.json()[0]


def test_spu_roi_unpaid_order_refund_defensive_unattributed(
    api_client, readonly_key, db_engine
):
    """§4.2 rule 0:UNPAID 等异常订单的已完结退款防御性进未归属。

    该退款行有 spu_pk 但订单状态不在白名单也不是 CANCELLED → 不进
    refund_net/refund_cancelled 桶、不进净额与行内金额(net_profit 视同
    无此退款),只在 meta.unattributed_refund_lines 显式 +1,不静默丢。
    """
    h = {"Authorization": f"Bearer {readonly_key}"}
    params = {"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_AB"}
    # 造数据前的基线 meta(未归属计数是全局口径,delta 断言不受其它残留行影响)
    r0 = api_client.get("/v2/analytics/spu-roi", headers=h, params=params)
    assert r0.status_code == 200, r0.text
    base = r0.json()["meta"]["unattributed_refund_lines"]

    with Session(db_engine) as sess:
        _seed(sess, _seed_unpaid_refund_spu)

    r = api_client.get("/v2/analytics/spu-roi", headers=h, params=params)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1, body["items"]
    item = body["items"][0]

    # 销售侧不受影响:UNPAID 单不进有效销售(DELIVERED 单 5 件×20 USD)
    assert item["order_count"] == 1
    assert item["units_sold"] == 5
    assert item["sales"] == cny4_from_usd("100")

    # 异常订单退款不进 refund_net 桶(REFUND_ONLY/RETURN 桶都保持 0)
    assert item["refund_return_qty"] == 0
    assert item["refund_return_amount"] == "0.0000"
    assert item["refund_net_qty"] == 0
    assert item["refund_net_amount"] == "0.0000"
    assert item["refund_rate"] == "0.00"
    # 也不进取消桶 / 货损
    assert item["refund_cancelled_qty"] == 0
    assert item["refund_cancelled_amount"] == "0.0000"
    assert item["refund_cancelled_missing_lines"] == 0
    assert item["strict_full_loss_cost"] == "0.0000"
    # 行内金额视同无此退款:v7 net_profit = 100×(1−0.308)×1.0 − 5×5.9096 − 0
    # = 69.2 − 29.5480 = 39.6520
    assert item["platform_fee"] == cny4_from_usd("30.8000")
    assert item["current_net_profit"] == cny4_from_usd("39.6520")

    # 防御性进未归属:meta 计数 +1(不静默)
    assert body["meta"]["unattributed_refund_lines"] == base + 1, body["meta"]
