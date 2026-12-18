"""严格 full-loss 样本与已取消/退回订单语义用例（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

from decimal import Decimal

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api._spu_roi_edge_cases import _seed_tracking_event_overseas
from tests.api._spu_roi_scenarios import _seed_terminal_delivery_risk_scenario
from tests.api._spu_roi_seed import _seed_order_line, _seed_shop, _seed_spu
from tests.api._spu_roi_support import _Q4

# 2026-12-13 统计投影下线（逻辑保留待恢复）：以下用例验证的统计投影行为已下线，整体注释保留。
# def test_projection_sample_is_independent_but_target_follows_reporting_window(
#     api_client, readonly_key, db_engine
# ):
#     with Session(db_engine) as sess:
#         _seed_projection_scenario(sess)
#         sess.execute(
#             text(
#                 "UPDATE commerce.sales_orders SET order_time = "
#                 "'2026-08-01T08:00:00+00:00' "
#                 "WHERE order_id IN ("
#                 "'TEST_ORDER_PROJECTION_SETTLED', "
#                 "'TEST_ORDER_PROJECTION_PARTIAL'"
#                 ")"
#             )
#         )
#         sess.commit()
#
#     headers = {"Authorization": f"Bearer {readonly_key}"}
#     default_response = api_client.get(
#         "/v2/analytics/spu-roi",
#         headers=headers,
#         params={"q": "TEST_ROI_SPU_PROJECTION"},
#     )
#     assert default_response.status_code == 200, default_response.text
#     assert default_response.json()["meta"]["projection"]["lookback_days"] == 30
#
#     all_time = api_client.get(
#         "/v2/analytics/spu-roi",
#         headers=headers,
#         params={
#             "q": "TEST_ROI_SPU_PROJECTION",
#             "projection_lookback_days": 90,
#         },
#     ).json()
#     september = api_client.get(
#         "/v2/analytics/spu-roi",
#         headers=headers,
#         params={
#             "q": "TEST_ROI_SPU_PROJECTION",
#             "w_start": "2026-09-01",
#             "w_end": "2026-09-30",
#             "projection_lookback_days": 90,
#         },
#     ).json()
#
#     all_time_item = all_time["items"][0]
#     september_item = september["items"][0]
#     assert all_time_item["projection_status"] == "available"
#     assert september_item["projection_status"] == "available"
#
#     # The mature 90-day sample remains independent from the selected reporting
#     # dates, but only unsettled orders in the selected dates are forecast.
#     for key in (
#         "sample_start",
#         "sample_end",
#         "lookback_days",
#         "maturity_lag_days",
#         "as_of",
#         "basis_order_count",
#         "basis_full_loss_order_count",
#         "completed_full_loss_rate",
#         "delivered_full_loss_rate",
#     ):
#         assert all_time["meta"]["projection"][key] == september["meta"][
#             "projection"
#         ][key]
#     assert all_time_item["projection_basis_order_count"] == 1
#     assert september_item["projection_basis_order_count"] == 1
#     assert all_time_item["unsettled_order_count"] == 2
#     assert september_item["unsettled_order_count"] == 1
#     assert all_time_item["unresolved_unsettled_order_count"] == 2
#     assert september_item["unresolved_unsettled_order_count"] == 1
#
#     one_minus_fee = Decimal(1) - FEE_BASELINE
#     vnd_cny = USD_CNY / USD_VND
#     assert all_time_item["unsettled_net"] == m4(
#         Decimal(500_000) * one_minus_fee * vnd_cny
#     )
#     assert september_item["unsettled_net"] == m4(
#         Decimal(400_000) * one_minus_fee * vnd_cny
#     )
#     assert all_time["totals"]["projected_net_profit"] != september["totals"][
#         "projected_net_profit"
#     ]
#     # 已送达样本的完结退货退款使全损率=1：September 唯一在途 400,000 VND 单
#     # 全额折损，预计净利润 = 当前净利润 − 该单费后收入。
#     assert september["totals"]["projected_net_profit"] == m4(
#         Decimal(september["totals"]["net_profit"])
#         - Decimal(400_000) * one_minus_fee * vnd_cny
#     )
#     assert "projection_low_sample" in all_time["meta"]["projection"]["warnings"]
#
#
# def test_projection_target_is_empty_when_reporting_window_has_no_activity(
#     api_client, readonly_key, db_engine
# ):
#     with Session(db_engine) as sess:
#         spu_pk = _seed_projection_scenario(sess)
#         shop_pk = sess.execute(
#             text("SELECT shop_pk FROM commerce.products_spu WHERE id = :id"),
#             {"id": spu_pk},
#         ).scalar_one()
#         sess.commit()
#
#     headers = {"Authorization": f"Bearer {readonly_key}"}
#     params = {"q": "TEST_ROI_SPU_PROJECTION", "projection_lookback_days": 90}
#     unrestricted = api_client.get(
#         "/v2/analytics/spu-roi", headers=headers, params=params
#     ).json()
#     excluded = api_client.get(
#         "/v2/analytics/spu-roi",
#         headers=headers,
#         params={
#             "projection_lookback_days": 90,
#             "w_start": "2027-01-01",
#             "w_end": "2027-01-31",
#             "shop_pk": shop_pk,
#             "spu_ids": "TEST_ROI_SPU_PROJECTION",
#         },
#     ).json()
#
#     assert excluded["items"]
#     # The fixed mature sample remains available, but a reporting window with no
#     # orders has no current forecast target or future adjustment.
#     for key in (
#         "sample_start",
#         "sample_end",
#         "lookback_days",
#         "maturity_lag_days",
#         "as_of",
#         "basis_order_count",
#         "basis_full_loss_order_count",
#         "completed_full_loss_rate",
#         "delivered_full_loss_rate",
#     ):
#         assert unrestricted["meta"]["projection"][key] == excluded["meta"][
#             "projection"
#         ][key]
#     assert excluded["totals"]["projection_basis_order_count"] == unrestricted[
#         "totals"
#     ]["projection_basis_order_count"]
#     assert excluded["totals"]["unsettled_order_count"] == 0
#     assert excluded["totals"]["full_loss_exposure_unsettled_order_count"] == 0
#     assert excluded["totals"]["projection_status"] == "no_unsettled_orders"
#     assert excluded["totals"]["projected_net_profit"] == excluded["totals"][
#         "net_profit"
#     ]


def test_purchase_cost_totals_include_all_full_loss_once(
    api_client, readonly_key, db_engine
):
    """100 paid + 3 extra overseas loss; all 10 loss units are already included."""
    with Session(db_engine) as sess:
        shop_pk = _seed_shop(sess, "TEST_SELLER_PURCHASE_TOTAL")
        spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_PURCHASE_TOTAL")
        sess.execute(
            text(
                "INSERT INTO procurement.manual_product_costs "
                "(spu_pk, unit_cost, currency, valid_from, note, created_by) "
                "VALUES (:spu, 20, 'CNY', now(), 'TEST total cost', 'TEST')"
            ),
            {"spu": spu_pk},
        )
        for name, status, qty, paid in (
            ("KEPT", "AWAITING_SHIPMENT", "93", True),
            ("PAID_LOSS", "IN_TRANSIT", "7", True),
            ("OVERSEAS_LOSS", "CANCELLED", "3", False),
            ("DOMESTIC_CANCEL", "CANCELLED", "9", False),
            ("UNPAID", "UNPAID", "5", False),
        ):
            order_pk = _seed_order_line(
                sess, shop_pk=shop_pk, spu_pk=spu_pk,
                order_id=f"TEST_PURCHASE_TOTAL_{name}", status=status,
                line_ext=f"TEST_PURCHASE_TOTAL_LINE_{name}", qty=qty,
                unit_price="100000", paid=paid,
            )
            if name == "PAID_LOSS":
                _seed_tracking_event_overseas(sess, order_pk=order_pk, action_code=80101)
            elif name == "OVERSEAS_LOSS":
                shipment_pk = _seed_tracking_event_overseas(sess, order_pk=order_pk)
                sess.execute(
                    text(
                        "INSERT INTO fulfillment.tracking_events "
                        "(shipment_id, external_event_key, action_code, event_at, description) "
                        "VALUES (:shipment, 'TEST_PURCHASE_TOTAL_RETURN', 80101, now(), 'TEST return')"
                    ),
                    {"shipment": shipment_pk},
                )
        sess.commit()

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"shop_pk": shop_pk, "profit_basis": "model",
                "w_start": "2026-09-01", "w_end": "2026-09-30"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    item, = body["items"]
    assert item["units_sold"] == 100
    assert item["strict_full_loss_qty"] == 10
    assert item["strict_full_loss_cancelled_qty"] == 3
    for values in (item, body["totals"]):
        assert values["cogs_total"] == "2060.0000"
        assert values["strict_full_loss_cost"] == "200.0000"
        assert abs(
            Decimal(values["net_revenue"]) - Decimal(values["cogs_total"])
            - Decimal(values["spend"]) - Decimal(values["current_net_profit"])
        ) <= _Q4


def test_paid_cancelled_returned_order_is_strict_full_loss_sample(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as sess:
        _seed_terminal_delivery_risk_scenario(sess)
        sess.commit()

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_TERMINAL_DELIVERY_RISK"},
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：统计投影字段不再输出，键保留置 None。
    # assert item["projection_terminal_full_loss_order_count"] == 1
    assert item["projection_terminal_full_loss_order_count"] is None
    # assert item["projection_completed_full_loss_order_count"] >= 1
    assert item["projection_completed_full_loss_order_count"] is None
    assert item["strict_full_loss_order_count"] == 3
    assert item["strict_full_loss_qty"] == 3
    assert item["strict_full_loss_cancelled_qty"] == 2


def test_projection_excludes_unpaid_cancelled_returned_order_from_strict_sample(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as sess:
        spu_pk = _seed_terminal_delivery_risk_scenario(sess)
        shop_pk = sess.execute(
            text(
                "SELECT shop_pk FROM commerce.products_spu WHERE id = :spu_pk"
            ),
            {"spu_pk": spu_pk},
        ).scalar_one()
        sess.commit()
        baseline = api_client.get(
            "/v2/analytics/spu-roi",
            headers={"Authorization": f"Bearer {readonly_key}"},
            params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_TERMINAL_DELIVERY_RISK"},
        ).json()["items"][0]
        order_pk = _seed_order_line(
            sess,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_ORDER_UNPAID_CANCELLED_RETURNED",
            status="CANCELLED",
            line_ext="TEST_LINE_UNPAID_CANCELLED_RETURNED",
            qty="1",
            unit_price="100000",
            paid=False,
        )
        shipment_id = sess.execute(
            text(
                "INSERT INTO fulfillment.shipments ("
                " order_pk, external_package_id, status, delivered_at"
                ") VALUES (:order_pk, 'TEST_PKG_UNPAID_CANCELLED_RETURNED',"
                " 'RETURNED_TO_SELLER', now()) RETURNING id"
            ),
            {"order_pk": order_pk},
        ).scalar_one()
        sess.execute(
            text(
                "INSERT INTO fulfillment.tracking_events ("
                " shipment_id, external_event_key, action_code, event_at, description"
                ") VALUES (:shipment_id, 'TEST_EVENT_UNPAID_CANCELLED_RETURNED',"
                " 80101, now(), 'returned to seller')"
            ),
            {"shipment_id": shipment_id},
        )
        sess.commit()

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_TERMINAL_DELIVERY_RISK"},
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["projection_completed_full_loss_order_count"] == baseline[
        "projection_completed_full_loss_order_count"
    ]
    assert item["projection_terminal_full_loss_order_count"] == baseline[
        "projection_terminal_full_loss_order_count"
    ]


def test_overseas_terminal_cod_cancelled_order_is_strict_full_loss(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as sess:
        spu_pk = _seed_terminal_delivery_risk_scenario(sess)
        shop_pk = sess.execute(
            text("SELECT shop_pk FROM commerce.products_spu WHERE id = :spu_pk"),
            {"spu_pk": spu_pk},
        ).scalar_one()
        sess.commit()
        baseline = api_client.get(
            "/v2/analytics/spu-roi",
            headers={"Authorization": f"Bearer {readonly_key}"},
            params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_TERMINAL_DELIVERY_RISK"},
        ).json()["items"][0]
        order_pk = _seed_order_line(
            sess,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_COD_OVERSEAS_TERMINAL",
            status="CANCELLED",
            line_ext="TEST_COD_OVERSEAS_TERMINAL_LINE",
            qty="1",
            unit_price="100000",
            paid=False,
        )
        shipment_id = sess.execute(
            text(
                "INSERT INTO fulfillment.shipments (order_pk, external_package_id, status) "
                "VALUES (:order_pk, 'TEST_COD_OVERSEAS_PKG', 'RETURNED_TO_SELLER') "
                "RETURNING id"
            ),
            {"order_pk": order_pk},
        ).scalar_one()
        for code in (38301, 80101):
            sess.execute(
                text(
                    "INSERT INTO fulfillment.tracking_events "
                    "(shipment_id, external_event_key, action_code, event_at, description) "
                    "VALUES (:shipment_id, :event_key, :code, now(), 'terminal')"
                ),
                {"shipment_id": shipment_id, "event_key": f"TEST_COD_{code}", "code": code},
            )
        sess.commit()

    headers = {"Authorization": f"Bearer {readonly_key}"}
    item = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_TERMINAL_DELIVERY_RISK"},
    ).json()["items"][0]
    assert item["strict_full_loss_order_count"] == baseline["strict_full_loss_order_count"] + 1
    assert item["strict_full_loss_cancelled_qty"] == baseline["strict_full_loss_cancelled_qty"] + 1
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：统计投影字段不再输出，键保留置 None。
    # assert item["projection_completed_full_loss_order_count"] == baseline[
    #     "projection_completed_full_loss_order_count"
    # ] + 1
    assert item["projection_completed_full_loss_order_count"] is None


def test_paid_non_cancelled_returned_order_is_completed_full_loss_not_risk(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as sess:
        spu_pk = _seed_terminal_delivery_risk_scenario(sess)
        shop_pk = sess.execute(
            text(
                "SELECT shop_pk FROM commerce.products_spu WHERE id = :spu_pk"
            ),
            {"spu_pk": spu_pk},
        ).scalar_one()
        sess.commit()
        baseline = api_client.get(
            "/v2/analytics/spu-roi",
            headers={"Authorization": f"Bearer {readonly_key}"},
            params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_TERMINAL_DELIVERY_RISK"},
        ).json()["items"][0]
        order_pk = _seed_order_line(
            sess,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_ORDER_PAID_RETURNED_NON_CANCELLED",
            status="IN_TRANSIT",
            line_ext="TEST_LINE_PAID_RETURNED_NON_CANCELLED",
            qty="1",
            unit_price="100000",
            paid=True,
        )
        shipment_id = sess.execute(
            text(
                "INSERT INTO fulfillment.shipments ("
                " order_pk, external_package_id, status"
                ") VALUES (:order_pk, 'TEST_PKG_PAID_RETURNED_NON_CANCELLED',"
                " 'RETURNED_TO_SELLER') RETURNING id"
            ),
            {"order_pk": order_pk},
        ).scalar_one()
        sess.execute(
            text(
                "INSERT INTO fulfillment.tracking_events ("
                " shipment_id, external_event_key, action_code, event_at, description"
                ") VALUES (:shipment_id, 'TEST_EVENT_PAID_RETURNED_NON_CANCELLED',"
                " 80101, now(), 'returned to seller')"
            ),
            {"shipment_id": shipment_id},
        )
        sess.commit()

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_TERMINAL_DELIVERY_RISK"},
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：统计投影字段不再输出，键保留置 None。
    # assert item["projection_completed_full_loss_order_count"] > baseline[
    #     "projection_completed_full_loss_order_count"
    # ]
    assert item["projection_completed_full_loss_order_count"] is None
    assert item["full_loss_exposure_unsettled_order_count"] == baseline[
        "full_loss_exposure_unsettled_order_count"
    ]
