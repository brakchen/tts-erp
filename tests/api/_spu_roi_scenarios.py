"""投影时钟与状态/窗口等场景造数 helpers（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy import text

from tests.api._spu_roi_seed import (
    _fetch_spu_line_id,
    _seed_ad_dump,
    _seed_case,
    _seed_order_line,
    _seed_settlement,
    _seed_shop,
    _seed_spu,
)
from tests.api._spu_roi_support import PAID_ORDER_STATUS


def _seed_projection_scenario(sess) -> int:
    """One settled sample plus unresolved and partly resolved unsettled orders."""

    seller = "TEST_SELLER_PROJECTION"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_PROJECTION")
    _seed_ad_dump(
        sess,
        seller=seller,
        product_id="TEST_ROI_SPU_PROJECTION",
        campaign_id="TEST_CAMP_PROJECTION",
        spend="10",
        orders="3",
        gmv="100",
    )

    settled_order = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_PROJECTION_SETTLED",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_PROJECTION_SETTLED",
        qty="10",
        unit_price="100000",
        paid=True,
    )
    settled_line = _fetch_spu_line_id(sess, "TEST_ORDER_PROJECTION_SETTLED")
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=settled_order,
        ext_case="TEST_CASE_PROJECTION_SETTLED",
        case_type="RETURN_AND_REFUND",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(settled_line, "TEST_CLINE_PROJECTION_SETTLED", "2", "200000")],
    )
    _seed_settlement(
        sess,
        order_pk=settled_order,
        external_id="TEST_TXN_PROJECTION_SETTLED",
        amount_vnd="600000",
        customer_refund_vnd="-200000",
    )

    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_PROJECTION_UNRESOLVED",
        status="IN_TRANSIT",
        line_ext="TEST_LINE_PROJECTION_UNRESOLVED",
        qty="4",
        unit_price="100000",
        paid=True,
    )
    partial_order = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_PROJECTION_PARTIAL",
        status="IN_TRANSIT",
        line_ext="TEST_LINE_PROJECTION_PARTIAL",
        qty="2",
        unit_price="100000",
        paid=True,
    )
    partial_line = _fetch_spu_line_id(sess, "TEST_ORDER_PROJECTION_PARTIAL")
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=partial_order,
        ext_case="TEST_CASE_PROJECTION_PARTIAL",
        case_type="REFUND_ONLY",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(partial_line, "TEST_CLINE_PROJECTION_PARTIAL", "1", "100000")],
    )
    return spu_pk


def _seed_terminal_delivery_risk_scenario(sess) -> int:
    """Completed cross-border outcomes plus one undelivered live target."""

    seller = "TEST_SELLER_TERMINAL_DELIVERY_RISK"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_TERMINAL_DELIVERY_RISK")

    delivered_order = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_TERMINAL_DELIVERED",
        status="DELIVERED",
        line_ext="TEST_LINE_TERMINAL_DELIVERED",
        qty="1",
        unit_price="100000",
        paid=True,
    )
    _seed_settlement(
        sess,
        order_pk=delivered_order,
        external_id="TEST_TXN_TERMINAL_DELIVERED",
        amount_vnd="100000",
    )

    loss_order = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_TERMINAL_RETURNED",
        status="CANCELLED",
        line_ext="TEST_LINE_TERMINAL_RETURNED",
        qty="1",
        unit_price="100000",
        paid=True,
    )
    shipment_id = sess.execute(
        text(
            "INSERT INTO fulfillment.shipments ("
            " order_pk, external_package_id, status"
            ") VALUES (:order_pk, 'TEST_PKG_TERMINAL_RETURNED',"
            " 'RETURNED_TO_SELLER') RETURNING id"
        ),
        {"order_pk": loss_order},
    ).scalar_one()
    sess.execute(
        text(
            "INSERT INTO fulfillment.tracking_events ("
            " shipment_id, external_event_key, action_code, event_at, description"
            ") VALUES (:shipment_id, 'TEST_EVENT_TERMINAL_RETURNED', 80101,"
            " now(), 'Your package was returned to seller by the shipping provider.')"
        ),
        {"shipment_id": shipment_id},
    )

    cancelled_with_delivery_evidence = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_CANCELLED_WITH_DELIVERY_EVIDENCE",
        status="CANCELLED",
        line_ext="TEST_LINE_CANCELLED_WITH_DELIVERY_EVIDENCE",
        qty="1",
        unit_price="100000",
        paid=True,
    )
    sess.execute(
        text(
            "INSERT INTO fulfillment.shipments ("
            " order_pk, external_package_id, status, delivered_at"
            ") VALUES (:order_pk, 'TEST_PKG_CANCELLED_DELIVERED',"
            " 'DELIVERED', now())"
        ),
        {"order_pk": cancelled_with_delivery_evidence},
    )

    delivered_full_refund = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_DELIVERED_FULL_REFUND",
        status="DELIVERED",
        line_ext="TEST_LINE_DELIVERED_FULL_REFUND",
        qty="1",
        unit_price="100000",
        paid=True,
    )
    _seed_settlement(
        sess,
        order_pk=delivered_full_refund,
        external_id="TEST_TXN_DELIVERED_FULL_REFUND",
        amount_vnd="0",
        customer_refund_vnd="-100000",
    )

    domestic_cancel_full_refund = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_DOMESTIC_CANCEL_FULL_REFUND",
        status="CANCELLED",
        line_ext="TEST_LINE_DOMESTIC_CANCEL_FULL_REFUND",
        qty="1",
        unit_price="100000",
        paid=True,
    )
    _seed_settlement(
        sess,
        order_pk=domestic_cancel_full_refund,
        external_id="TEST_TXN_DOMESTIC_CANCEL_FULL_REFUND",
        amount_vnd="0",
        customer_refund_vnd="-100000",
    )

    overseas_cancel_full_refund = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_OVERSEAS_CANCEL_FULL_REFUND",
        status="CANCELLED",
        line_ext="TEST_LINE_OVERSEAS_CANCEL_FULL_REFUND",
        qty="1",
        unit_price="100000",
        paid=True,
    )
    overseas_cancel_line = _fetch_spu_line_id(
        sess, "TEST_ORDER_OVERSEAS_CANCEL_FULL_REFUND"
    )
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=overseas_cancel_full_refund,
        ext_case="TEST_CASE_OVERSEAS_CANCEL_FULL_REFUND",
        case_type="CANCELLATION",
        status="CANCELLATION_REQUEST_COMPLETE",
        lines=[
            (
                overseas_cancel_line,
                "TEST_CLINE_OVERSEAS_CANCEL_FULL_REFUND",
                "1",
                "100000",
            )
        ],
    )
    overseas_shipment_id = sess.execute(
        text(
            "INSERT INTO fulfillment.shipments ("
            " order_pk, external_package_id, status"
            ") VALUES (:order_pk, 'TEST_PKG_OVERSEAS_CANCEL_FULL_REFUND',"
            " 'IN_TRANSIT') RETURNING id"
        ),
        {"order_pk": overseas_cancel_full_refund},
    ).scalar_one()
    sess.execute(
        text(
            "INSERT INTO fulfillment.tracking_events ("
            " shipment_id, external_event_key, action_code, event_at, description"
            ") VALUES (:shipment_id, 'TEST_EVENT_OVERSEAS_CANCEL_FULL_REFUND',"
            " 38301, now(), 'Arrived in destination country/region')"
        ),
        {"shipment_id": overseas_shipment_id},
    )

    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_TERMINAL_TARGET",
        status="IN_TRANSIT",
        line_ext="TEST_LINE_TERMINAL_TARGET",
        qty="2",
        unit_price="100000",
        paid=True,
    )
    return spu_pk


def _seed_delivery_aware_projection_scenario(sess) -> int:
    """Add two unsettled orders that have already reached delivery."""

    spu_pk = _seed_projection_scenario(sess)
    shop_pk = sess.execute(
        text(
            "SELECT shop_pk FROM commerce.sales_orders "
            "WHERE order_id = 'TEST_ORDER_PROJECTION_UNRESOLVED'"
        )
    ).scalar_one()
    unresolved_order = sess.execute(
        text(
            "SELECT id FROM commerce.sales_orders "
            "WHERE order_id = 'TEST_ORDER_PROJECTION_UNRESOLVED'"
        )
    ).scalar_one()
    sess.execute(
        text(
            "INSERT INTO fulfillment.shipments ("
            " order_pk, external_package_id, status, delivered_at"
            ") VALUES (:order_pk, 'TEST_PKG_PROJECTION_DELIVERED',"
            " 'DELIVERED', now())"
        ),
        {"order_pk": unresolved_order},
    )
    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_PROJECTION_STATUS_DELIVERED",
        status="DELIVERED",
        line_ext="TEST_LINE_PROJECTION_STATUS_DELIVERED",
        qty="4",
        unit_price="100000",
        paid=True,
    )
    return spu_pk


def _seed_spu_b(sess) -> int:
    """SPU B:spend=50、销售 $90(3×$30)、无退款 → roi_real=1.80。"""
    seller = "TEST_SELLER_B"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_B")
    _seed_ad_dump(
        sess,
        seller=seller,
        product_id="TEST_ROI_SPU_B",
        campaign_id="TEST_CAMP_B",
        spend="50.00",
        orders="2",
        gmv="100.00",
    )
    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_B1",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_B1",
        qty="3",
        unit_price="789900",  # $30/件 → sales=$90
        paid=True,
    )
    return spu_pk


def _seed_spu_c(sess) -> int:
    """SPU C:spend=10、销售 $30(3×$10)、无退款 → roi_real=3.00。"""
    seller = "TEST_SELLER_C"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_C")
    _seed_ad_dump(
        sess,
        seller=seller,
        product_id="TEST_ROI_SPU_C",
        campaign_id="TEST_CAMP_C",
        spend="10.00",
        orders="2",
        gmv="20.00",
    )
    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_C1",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_C1",
        qty="3",
        unit_price="263300",  # $10/件 → sales=$30
        paid=True,
    )
    return spu_pk


def _seed_inactive_spu(sess) -> int:
    """无任何活动的 SPU(仅目录行)。"""
    shop_pk = _seed_shop(sess, "TEST_SELLER_INACTIVE")
    return _seed_spu(sess, shop_pk, "TEST_ROI_SPU_INACTIVE")


def _seed_spu_manual(sess) -> int:
    """命中人工成本的 SPU(unit_cost=25 CNY → MANUAL)。"""
    seller = "TEST_SELLER_MANUAL"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_MANUAL")
    sess.execute(
        text(
            "INSERT INTO procurement.manual_product_costs "
            "(spu_pk, unit_cost, currency, valid_from, valid_to, note, created_by) "
            "VALUES (:spu, 25.0000, 'CNY', now(), NULL, 'TEST 成本', 'test')"
        ),
        {"spu": spu_pk},
    )
    _seed_ad_dump(
        sess,
        seller=seller,
        product_id="TEST_ROI_SPU_MANUAL",
        campaign_id="TEST_CAMP_M",
        spend="10.00",
        orders="5",
        gmv="50.00",
    )
    o1 = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_M1",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_M1",
        qty="5",
        unit_price="526600",
        paid=True,
    )
    line1 = _fetch_spu_line_id(sess, "TEST_ORDER_M1")
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=o1,
        ext_case="TEST_CASE_M1",
        case_type="RETURN_AND_REFUND",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(line1, "TEST_CLINE_M1", "1", "526600")],
    )
    return spu_pk


def _seed_unpaid_refund_spu(sess) -> int:
    """异常订单退款场景(§4.2 rule 0):有效销售单 + UNPAID 订单已完结退款。

    - TEST_ORDER_AB1:有效销售(DELIVERED,已付)5 件×$20 → sales $100
    - TEST_ORDER_AB2:UNPAID(白名单外且非 CANCELLED)订单,1 行已完结
      RETURN_AND_REFUND case,退 1 件 526,600 VND(=$20),有 spu_pk

    期望:该退款不进 refund_net/refund_cancelled 桶、不进净额与行内金额
    (net_profit 视同无此退款),只在 meta.unattributed_refund_lines 显式
    +1 计数(防御性未归属),不静默丢。
    """
    seller = "TEST_SELLER_AB"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_AB")
    _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_AB1",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_AB1",
        qty="5",
        unit_price="526600",  # $20/件 → sales $100
        paid=True,
    )
    o2 = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_AB2",
        status="UNPAID",
        line_ext="TEST_LINE_AB2",
        qty="1",
        unit_price="526600",
        paid=False,
    )
    line2 = _fetch_spu_line_id(sess, "TEST_ORDER_AB2")
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=o2,
        ext_case="TEST_CASE_AB1",
        case_type="RETURN_AND_REFUND",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(line2, "TEST_CLINE_AB1", "1", "526600")],
    )
    return spu_pk


def _seed_window_spu(sess) -> int:
    """退款跟随原订单下单日期的窗口裁剪场景（仅销售+退款，无广告）。

    - 订单 1：2026-09-01 下单（paid_at 故意错开为 09-10，钉死按下单日归属），
      2026-09-10 完结退款 1 件 $20；归入 09-01。
    - 订单 2：2026-08-01 下单（paid_at 故意错开为 09-02——旧 COALESCE(paid_at,
      order_time) 口径会把它误归 9 月），2026-09-12 完结退款 1 件 $20；归入 08-01。

    默认全历史：units=5、sales=$100、refund_return_qty=2；查询 9 月只
    保留订单 1 及其退款，不能因订单 2 的退款/收款发生在 9 月而把它算进来。
    """
    seller = "TEST_SELLER_WIN"
    shop_pk = _seed_shop(sess, seller)
    spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_WIN")
    o1 = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_W1",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_W1",
        qty="3",
        unit_price="526600",  # $20/件 → $60
        paid=True,
        order_iso="2026-09-01T08:00:00+00:00",
        paid_iso="2026-09-10T08:00:00+00:00",
    )
    line1 = _fetch_spu_line_id(sess, "TEST_ORDER_W1")
    o2 = _seed_order_line(
        sess,
        shop_pk=shop_pk,
        spu_pk=spu_pk,
        order_id="TEST_ORDER_W2",
        status=PAID_ORDER_STATUS,
        line_ext="TEST_LINE_W2",
        qty="2",
        unit_price="526600",  # $20/件 → $40
        paid=True,
        order_iso="2026-08-01T08:00:00+00:00",
        paid_iso="2026-09-02T08:00:00+00:00",
    )
    line2 = _fetch_spu_line_id(sess, "TEST_ORDER_W2")
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=o1,
        ext_case="TEST_CASE_W1",
        case_type="RETURN_AND_REFUND",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(line1, "TEST_CLINE_W1", "1", "526600")],
        updated_iso="2026-09-10T00:00:00+00:00",
    )
    _seed_case(
        sess,
        shop_pk=shop_pk,
        order_pk=o2,
        ext_case="TEST_CASE_W2",
        case_type="RETURN_AND_REFUND",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(line2, "TEST_CLINE_W2", "1", "526600")],
        updated_iso="2026-09-12T00:00:00+00:00",
    )
    statement_pk = sess.execute(
        text(
            "INSERT INTO finance.settlement_statements "
            "(external_statement_id, statement_time, currency) "
            "VALUES ('TEST_STATEMENT_WINDOW', '2026-09-15T00:00:00+00:00', 'VND') "
            "RETURNING id"
        )
    ).scalar_one()
    for suffix, order_pk, amount in (
        ("W1", o1, "1579800"),
        ("W2", o2, "1053200"),
    ):
        transaction_pk = sess.execute(
            text(
                "INSERT INTO finance.settlement_transactions "
                "(settlement_statement_id, external_transaction_id, order_pk, "
                "transaction_time) VALUES (:statement_pk, :external_id, :order_pk, "
                "'2026-09-15T00:00:00+00:00') RETURNING id"
            ),
            {
                "statement_pk": statement_pk,
                "external_id": f"TEST_TXN_{suffix}",
                "order_pk": order_pk,
            },
        ).scalar_one()
        sess.execute(
            text(
                "INSERT INTO finance.settlement_components "
                "(transaction_id, component_code, amount, currency) "
                "VALUES (:transaction_pk, 'SETTLEMENT', :amount, 'VND')"
            ),
            {"transaction_pk": transaction_pk, "amount": amount},
        )
    return spu_pk


def _seed_status_mix(sess) -> None:
    """活动行范围(§5.1-7):ACTIVATE vs DEACTIVATE 目录状态。

    - TEST_ROI_SPU_ACTIVE_ON / DEACTIVE_ON 各有有效销售单(有活动)
    - TEST_ROI_SPU_ACTIVE_IDLE / DEACTIVE_IDLE 仅目录行(无活动)
    """
    for sid, status in (
        ("TEST_ROI_SPU_ACTIVE_ON", "ACTIVATE"),
        ("TEST_ROI_SPU_DEACTIVE_ON", "DEACTIVATE"),
    ):
        shop = _seed_shop(sess, f"TEST_SELLER_{sid}")
        spu = _seed_spu(sess, shop, sid, status=status)
        _seed_order_line(
            sess,
            shop_pk=shop,
            spu_pk=spu,
            order_id=f"TEST_ORDER_{sid}",
            status=PAID_ORDER_STATUS,
            line_ext=f"TEST_LINE_{sid}",
            qty="1",
            unit_price="263300",  # $10
            paid=True,
        )
    for sid, status in (
        ("TEST_ROI_SPU_ACTIVE_IDLE", "ACTIVATE"),
        ("TEST_ROI_SPU_DEACTIVE_IDLE", "DEACTIVATE"),
    ):
        shop = _seed_shop(sess, f"TEST_SELLER_{sid}")
        _seed_spu(sess, shop, sid, status=status)
