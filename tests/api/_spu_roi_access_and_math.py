"""鉴权/角色与单 SPU 口径、未结算订单投影相关用例（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

from decimal import Decimal

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api._spu_roi_scenarios import (
    _seed_delivery_aware_projection_scenario,
    _seed_projection_scenario,
    _seed_terminal_delivery_risk_scenario,
)
from tests.api._spu_roi_seed import _seed, _seed_scenario_a, _seed_settlement
from tests.api._spu_roi_support import (
    DAY,
    K1_CNY,
    RUBRIC_VERSION,
    USD_CNY,
    USD_VND,
    Q,
    cny4_from_usd,
    m4,
    scenario_a_max_ad_spend_cny,
    scenario_a_net_profit_cny,
    scenario_a_net_revenue_cny,
)

# ─── auth ─────────────────────────────────────────────────────────────


def test_spu_roi_requires_auth(api_client):
    assert api_client.get("/v2/analytics/spu-roi").status_code == 401


def test_spu_roi_rejects_invalid_projection_lookback(api_client, readonly_key):
    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "projection_lookback_days": 60},
    )
    assert response.status_code == 422, response.text


def test_spu_roi_readonly_and_admin_ok(api_client, readonly_key, admin_key):
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": Q, "limit": 1},
    )
    assert r.status_code == 200, r.text
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {admin_key}"},
        params={"scope": "all", "profit_basis": "model", "q": Q, "limit": 1},
    )
    assert r.status_code == 200, r.text


# ─── 业务口径(§4.2 公式)──────────────────────────────────────────────


def test_spu_roi_math_single_spu_default_k1(api_client, readonly_key, db_engine):
    """单 SPU(1 有效单 + 1 已完结退货退款 + 1 已付被取消单)v7 公式断言。

    原生广告金额为 USD、销售/退款为 VND、采购成本为 CNY；公式入口按
    同一汇率快照统一换算为 CNY 后再计算。下列旧 USD 推导值仅用于说明比例：
      net_revenue = 55.36 USD ÷ cny_usd
      cogs_all = 5件 × 40 CNY = 200 CNY
      net_profit = 15.812 USD ÷ cny_usd
      部分退款未达到整单严格全损，strict_full_loss_qty=0
      strict_full_loss_cost = 0 CNY
      roi_real 与 roi_breakeven 为无量纲比例，换币前后保持不变
      platform_fee = 30.80 USD ÷ cny_usd
      strict_full_loss_qty_rate = 0/(5+0) = 0
      cancel_rate = 1/(1+1) = 0.50（CANCELLED 单无 38301 → 国内取消）
    """
    with Session(db_engine) as sess:
        spu_pk = _seed(sess, _seed_scenario_a)

    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_A"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1, body["items"]
    item = body["items"][0]

    assert item["spu_pk"] == spu_pk
    assert item["spu_id"] == "TEST_ROI_SPU_A"
    assert item["title"] == "TEST_ROI_SPU_A 标题"
    assert item["status"] == "ACTIVATE"
    assert item["shop_name"] == "TEST_SELLER_A 店铺"

    # 广告侧原生 USD；API 金额统一输出 CNY。
    assert item["ad_count"] == 1
    assert item["ad_orders"] == 5
    assert item["spend"] == cny4_from_usd("10")
    assert item["gmv_ad"] == cny4_from_usd("50")
    assert item["roi_l0"] == "5.00"
    assert item["ad_system_actual_roi"] == "5.00"
    assert item["ad_system_breakeven_roi"] == "1.94"
    assert item["ad_system_max_ad_spend"] == m4(scenario_a_max_ad_spend_cny())
    assert item["ad_system_remaining_ad_spend_capacity"] == m4(
        scenario_a_net_profit_cny()
    )
    assert item["ad_system_breakeven_roi_status"] == "estimated_known_costs"
    assert item["ad_first_day"] == DAY
    assert item["ad_last_day"] == DAY

    # 销售侧：保留有效销售订单原始值，同时暴露与大盘同口径的净有效指标
    assert item["order_count"] == 1
    assert item["cancelled_order_count"] == 1
    assert item["total_orders"] == 2
    assert item["effective_order_count"] == 0
    assert item["units_sold"] == 5
    assert item["sales"] == cny4_from_usd("100")
    assert item["effective_sales"] == cny4_from_usd("80")

    # v7 分层字段（场景无 SETTLEMENT → settled=0, unsettled=100）
    assert item["settled_order_count"] == 0
    assert item["has_unsettled_orders"] is True
    assert item["uses_default_unit_cost"] is True
    assert item["refund_rate_alert"] is True
    # 2026-12-18 固定 V2 契约（#14）：net_profit 已是 V15 模型净利润，本场景订单
    # 无结算流水与预测估值 → 模型不可用；公式当前利润由 current_net_profit 承载。
    assert item["profit_status"] == "unavailable"
    assert item["roi_status"] == "non_negative"
    assert item["net_revenue"] == cny4_from_usd("55.3600")
    assert item["settled_sales"] == "0.0000"
    assert item["unsettled_sales"] == cny4_from_usd("100")
    assert item["settled_net"] == "0.0000"

    # 退款桶不变
    assert item["refund_only_qty"] == 0
    assert item["refund_only_amount"] == "0.0000"
    assert item["refund_return_qty"] == 1
    assert item["refund_return_amount"] == cny4_from_usd("20")
    assert item["refund_net_qty"] == 1
    assert item["refund_net_amount"] == cny4_from_usd("20")
    assert item["refund_order_count"] == 1
    assert item["refund_rate"] == "0.50"
    assert item["refund_amount_rate"] == "0.20"

    # 已付被取消订单退款（信息列）
    assert item["refund_cancelled_qty"] == 2
    assert item["refund_cancelled_amount"] == cny4_from_usd("20")
    assert item["refund_cancelled_missing_lines"] == 1

    # 部分退款且无海外暴露或终局物流证据，不计严格全损。
    assert item["strict_full_loss_qty"] == 0
    assert item["strict_full_loss_cancelled_qty"] == 0
    assert item["strict_full_loss_order_count"] == 0
    assert item["strict_full_loss_rate"] == "0.00"
    assert item["strict_full_loss_qty_rate"] == "0.00"
    # v10 取消率：国内取消 ÷ 全部订单 = 1/2
    assert item["cancel_rate"] == "0.50"
    assert item["domestic_cancelled_order_count"] == 1
    assert item["overseas_cancelled_order_count"] == 0

    # 成本与全部利润金额统一使用 CNY。
    assert item["cost_source"] == "DEFAULT_K1"
    assert Decimal(item["unit_cost_used"]) == K1_CNY

    # 严格全损成本为零，净利润计算不变。
    assert item["strict_full_loss_cost"] == "0.0000"
    assert item["platform_fee"] == cny4_from_usd("30.8000")
    assert item["current_net_profit"] == m4(scenario_a_net_profit_cny())
    assert item["net_profit"] is None
    assert item["roi_real"] == "5.54"
    assert item["roi_breakeven"] == "2.14"
    assert item["cpa"] == cny4_from_usd("2")

    # 2026-12-13 统计投影下线（逻辑保留待恢复）：统计投影字段不再输出，键保留置 None。
    # assert item["projection_status"] == "no_unsettled_orders"
    assert item["projection_status"] is None
    # assert item["projection_terminal_basis_order_count"] == 1
    assert item["projection_terminal_basis_order_count"] is None
    # assert item["projection_terminal_full_loss_order_count"] == 0
    assert item["projection_terminal_full_loss_order_count"] is None
    # assert item["projection_terminal_full_loss_qty"] == 0
    assert item["projection_terminal_full_loss_qty"] is None
    # assert item["projection_completed_basis_order_count"] == 2
    assert item["projection_completed_basis_order_count"] is None
    # assert item["projection_completed_full_loss_order_count"] == 0
    assert item["projection_completed_full_loss_order_count"] is None
    # assert item["completed_full_loss_rate"] == "0.0000"
    assert item["completed_full_loss_rate"] is None
    # 送达样本只含已送达的 o1；已付款国内取消的 o2 无送达证据，不进入送达样本。
    # o1 有完结退货退款（RETURN_AND_REFUND），按全损=已送达全损+退货退款计入分子。
    # assert item["projection_delivered_basis_order_count"] == 1
    assert item["projection_delivered_basis_order_count"] is None
    # assert item["projection_delivered_full_loss_order_count"] == 1
    assert item["projection_delivered_full_loss_order_count"] is None
    # assert item["delivered_full_loss_rate"] == "1.0000"
    assert item["delivered_full_loss_rate"] is None
    # assert item["projection_refund_amount_rate"] == "0.0000"
    assert item["projection_refund_amount_rate"] is None
    # assert Decimal(item["projected_future_full_loss_qty"]) == Decimal(0)
    assert item["projected_future_full_loss_qty"] is None
    # assert item["projected_net_profit"] == item["net_profit"]
    assert item["projected_net_profit"] is None
    # assert item["projected_roi_real"] == item["roi_real"]
    assert item["projected_roi_real"] is None

    # meta v10：阈值与公式说明也由后端返回，前端只渲染。
    assert body["meta"]["rubric_version"] == RUBRIC_VERSION
    presentation = body["meta"]["presentation"]
    assert presentation["rubric_label"] == f"盈利 {RUBRIC_VERSION}"
    assert presentation["refund_rate_alert_threshold"] == "0.3000"
    # 2026-12-18 固定 V2 契约（#14）：model 口径的未结算提示改为 V15 预测说明。
    assert "V15" in presentation["pnl_hints"]["unsettled"]
    assert "0.308" not in presentation["pnl_hints"]["unsettled"]
    assert body["totals"]["profit_status"] == "unavailable"
    assert body["totals"]["roi_status"] in {"negative", "non_negative", "unavailable"}
    assert body["meta"]["currency"]["display"] == "CNY"
    assert Decimal(body["meta"]["fx"]["usd_cny"]) == USD_CNY
    assert body["meta"]["fx"]["cny_vnd"] == format(USD_VND / USD_CNY, "f")
    assert body["meta"]["fx"]["vnd_cny"] == format(USD_CNY / USD_VND, "f")
    reconstructed_spend = Decimal(10) * Decimal(body["meta"]["fx"]["usd_cny"])
    reconstructed_sales = Decimal(2_633_000) / Decimal(
        body["meta"]["fx"]["cny_vnd"]
    )
    assert item["spend"] == m4(reconstructed_spend)
    assert item["sales"] == m4(reconstructed_sales)
    assert "SETTLEMENT" in body["meta"]["fee"]["note"]
    assert "使用当前有效的统一采购价(PURCHASE_PRICE)" in body["meta"]["cost_assumption"]
    assert "默认 40 CNY/件" in body["meta"]["cost_assumption"]
    assert "40 CNY" in body["meta"]["cost_assumption"]
    assert "缺成本" in body["meta"]["cost_assumption"]

    # totals
    assert body["totals"]["row_count"] == 1
    assert body["totals"]["spend"] == cny4_from_usd("10")
    assert body["totals"]["sales"] == cny4_from_usd("100")
    assert body["totals"]["gmv"] == cny4_from_usd("140")
    assert body["totals"]["order_count"] == 1
    assert body["totals"]["cancelled_order_count"] == 1
    assert body["totals"]["total_orders"] == 2
    assert body["totals"]["refund_net_amount"] == cny4_from_usd("20")
    assert body["totals"]["net_revenue"] == m4(scenario_a_net_revenue_cny())
    assert body["totals"]["current_net_profit"] == m4(scenario_a_net_profit_cny())
    assert body["totals"]["ad_system_actual_roi"] == "5.00"
    assert body["totals"]["ad_system_breakeven_roi"] == "1.94"
    assert body["totals"]["ad_system_max_ad_spend"] == m4(
        scenario_a_max_ad_spend_cny()
    )
    assert body["totals"]["ad_system_remaining_ad_spend_capacity"] == m4(
        scenario_a_net_profit_cny()
    )
    assert body["totals"]["ad_system_breakeven_roi_status"] == "estimated_known_costs"


def test_spu_roi_projects_undelivered_loss_from_terminal_delivery_outcomes(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as sess:
        _seed(sess, _seed_terminal_delivery_risk_scenario)

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_TERMINAL_DELIVERY_RISK"},
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]

    # 2026-12-13 统计投影下线（逻辑保留待恢复）：统计投影计算与断言不再有效。
    # vnd_cny = USD_CNY / USD_VND
    # one_minus_fee = Decimal(1) - FEE_BASELINE
    # # 送达样本：DELIVERED 已结算、取消但有送达证据、DELIVERED 全额退款三单；
    # # 分子只含送达后全额退款一单。终局退回与海外取消全损不进入送达样本。
    # delivered_full_loss_rate = Decimal(1) / Decimal(3)
    # risk_sales_after_fee = Decimal(200_000) * one_minus_fee * vnd_cny
    # expected_future_refund = risk_sales_after_fee * delivered_full_loss_rate
    # expected_unsettled_net = risk_sales_after_fee - expected_future_refund

    # assert item["projection_basis_order_count"] == 3
    assert item["projection_basis_order_count"] is None
    # assert item["projection_terminal_basis_order_count"] == 4
    assert item["projection_terminal_basis_order_count"] is None
    # assert item["projection_terminal_basis_sales"] == m4(
    #     Decimal(400_000) * vnd_cny
    # )
    assert item["projection_terminal_basis_sales"] is None
    # assert item["projection_terminal_full_loss_sales"] == m4(
    #     Decimal(100_000) * vnd_cny
    # )
    assert item["projection_terminal_full_loss_sales"] is None
    # assert item["projection_terminal_full_loss_order_count"] == 1
    assert item["projection_terminal_full_loss_order_count"] is None
    # assert item["projection_terminal_full_loss_qty"] == 1
    assert item["projection_terminal_full_loss_qty"] is None
    # assert item["projection_completed_basis_order_count"] == 6
    assert item["projection_completed_basis_order_count"] is None
    # assert item["projection_completed_full_loss_order_count"] == 3
    assert item["projection_completed_full_loss_order_count"] is None
    # assert item["completed_full_loss_rate"] == "0.5000"
    assert item["completed_full_loss_rate"] is None
    # assert item["projection_delivered_basis_order_count"] == 3
    assert item["projection_delivered_basis_order_count"] is None
    # assert item["projection_delivered_full_loss_order_count"] == 1
    assert item["projection_delivered_full_loss_order_count"] is None
    # assert item["delivered_full_loss_rate"] == "0.3333"
    assert item["delivered_full_loss_rate"] is None
    # assert item["projection_refund_amount_rate"] == "0.2500"
    assert item["projection_refund_amount_rate"] is None
    # assert Decimal(item["projected_future_full_loss_order_count"]) == (
    #     Decimal(1) / Decimal(3)
    # )
    assert item["projected_future_full_loss_order_count"] is None
    # assert Decimal(item["projected_future_full_loss_qty"]) == (
    #     Decimal(2) * delivered_full_loss_rate
    # )
    assert item["projected_future_full_loss_qty"] is None
    # assert Decimal(item["projected_future_refund_amount"]) == (
    #     expected_future_refund.quantize(_Q4, rounding=ROUND_HALF_UP)
    # )
    assert item["projected_future_refund_amount"] is None
    # assert item["projected_unsettled_net"] == m4(expected_unsettled_net)
    assert item["projected_unsettled_net"] is None
    # # Four sold units plus two strict-loss cancelled units each cost 40 CNY.
    # expected_projected_profit = (
    #     Decimal(100_000) * vnd_cny + expected_unsettled_net - Decimal(240)
    # )
    # 2026-12-18 固定 V2 契约（#14）：model 口径下 projected_net_profit 与 net_profit 同为 V15 模型预测。
    assert item["projected_net_profit"] is not None
    assert item["projected_net_profit"] == item["net_profit"]


def test_spu_roi_projects_unsettled_orders_from_independent_samples(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as sess:
        _seed(sess, _seed_projection_scenario)

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_PROJECTION"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    item = body["items"][0]

    vnd_cny = USD_CNY / USD_VND
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：统计投影期望值不再计算。
    # one_minus_fee = Decimal(1) - FEE_BASELINE
    # # 已结算 DELIVERED 单带完结退货退款（RETURN_AND_REFUND），全损率 = 1/1 = 1。
    # # 风险池 600,000 VND 全额折损：终局退款 = 风险池费后收入，未来新增
    # # 退款 = 600k − 已确认 100k = 500k。
    # projected_terminal_refund = Decimal(600_000) * one_minus_fee * vnd_cny
    # confirmed_unsettled_refund = Decimal(100_000) * one_minus_fee * vnd_cny
    # projected_unsettled_net = Decimal(0)
    # projected_net_revenue = Decimal(600_000) * vnd_cny + projected_unsettled_net
    # projected_net_profit = (
    #     projected_net_revenue - Decimal(640) - Decimal(10) * USD_CNY
    # )
    # # 两单在途 6 件全计入预测全损：6 件 × 默认成本 40 CNY = 240 CNY。
    # projected_future_full_loss_qty = Decimal(6)
    # projected_terminal_full_loss_qty = Decimal(6)
    # projected_full_loss_cost = Decimal(240)
    # projected_nc_prime = projected_net_revenue - projected_full_loss_cost
    # projected_cogs_kept = Decimal(400)
    # projected_roi = projected_nc_prime / (Decimal(10) * USD_CNY)
    # projected_ad_gmv = Decimal(100) * USD_CNY

    # 2026-12-13 统计投影下线（逻辑保留待恢复）：统计投影字段不再输出，键保留置 None。
    # assert item["projection_status"] == "available"
    assert item["projection_status"] is None
    # assert item["projection_basis_order_count"] == 1
    assert item["projection_basis_order_count"] is None
    # assert item["projection_basis_qty"] == 10
    assert item["projection_basis_qty"] is None
    # assert item["projection_basis_sales"] == m4(Decimal(1_000_000) * vnd_cny)
    assert item["projection_basis_sales"] is None
    # assert item["projection_basis_refund_amount"] == m4(
    #     Decimal(200_000) * vnd_cny
    # )
    assert item["projection_basis_refund_amount"] is None
    # assert item["projection_terminal_basis_order_count"] == 1
    assert item["projection_terminal_basis_order_count"] is None
    # assert item["projection_terminal_basis_sales"] == m4(
    #     Decimal(1_000_000) * vnd_cny
    # )
    assert item["projection_terminal_basis_sales"] is None
    # assert item["projection_terminal_full_loss_sales"] == "0.0000"
    assert item["projection_terminal_full_loss_sales"] is None
    # assert item["projection_terminal_full_loss_order_count"] == 0
    assert item["projection_terminal_full_loss_order_count"] is None
    # assert item["projection_terminal_full_loss_qty"] == 0
    assert item["projection_terminal_full_loss_qty"] is None
    # assert item["projection_completed_basis_order_count"] == 1
    assert item["projection_completed_basis_order_count"] is None
    # assert item["projection_completed_full_loss_order_count"] == 0
    assert item["projection_completed_full_loss_order_count"] is None
    # assert item["completed_full_loss_rate"] == "0.0000"
    assert item["completed_full_loss_rate"] is None
    # # 送达样本与已完结样本一致：已结算订单状态为 DELIVERED，两单在途无送达证据。
    # # 已结算单带完结退货退款，按全损=已送达全损+退货退款计入分子，全损率=1/1。
    # assert item["projection_delivered_basis_order_count"] == 1
    assert item["projection_delivered_basis_order_count"] is None
    # assert item["projection_delivered_full_loss_order_count"] == 1
    assert item["projection_delivered_full_loss_order_count"] is None
    # assert item["delivered_full_loss_rate"] == "1.0000"
    assert item["delivered_full_loss_rate"] is None
    # assert item["projection_refund_amount_rate"] == "0.0000"
    assert item["projection_refund_amount_rate"] is None
    assert item["full_loss_exposure_unsettled_order_count"] == 2
    # The in-transit partial refund is known revenue loss, not confirmed full loss.
    assert item["confirmed_full_loss_exposure_order_count"] == 0
    assert item["confirmed_full_loss_exposure_qty"] == 0
    assert item["unresolved_unsettled_order_count"] == 2
    assert item["unresolved_full_loss_exposure_order_count"] == 2
    assert Decimal(item["unresolved_unsettled_qty"]) == Decimal(5)
    assert Decimal(item["unresolved_full_loss_exposure_qty"]) == Decimal(6)
    assert item["unresolved_unsettled_sales"] == m4(Decimal(500_000) * vnd_cny)
    assert item["full_loss_exposure_unsettled_sales"] == m4(
        Decimal(600_000) * vnd_cny
    )
    assert item["confirmed_unsettled_refund_amount"] == m4(
        Decimal(100_000) * vnd_cny
    )
    assert item["confirmed_full_loss_exposure_refund_amount"] == m4(
        Decimal(100_000) * vnd_cny
    )
    assert item["confirmed_unsettled_full_loss_order_count"] == 0
    # assert Decimal(item["projected_future_refund_amount"]) == (
    #     projected_terminal_refund - confirmed_unsettled_refund
    # ).quantize(_Q4, rounding=ROUND_HALF_UP)
    assert item["projected_future_refund_amount"] is None
    # assert item["projected_terminal_refund_amount"] == m4(
    #     projected_terminal_refund
    # )
    assert item["projected_terminal_refund_amount"] is None
    # assert Decimal(item["projected_future_full_loss_order_count"]) == Decimal(2)
    assert item["projected_future_full_loss_order_count"] is None
    # assert Decimal(item["projected_future_full_loss_qty"]) == (
    #     projected_future_full_loss_qty
    # )
    assert item["projected_future_full_loss_qty"] is None
    # assert Decimal(item["projected_terminal_full_loss_qty"]) == (
    #     projected_terminal_full_loss_qty
    # )
    assert item["projected_terminal_full_loss_qty"] is None
    # assert item["projected_full_loss_cost"] == m4(projected_full_loss_cost)
    assert item["projected_full_loss_cost"] is None
    # assert item["projected_unsettled_net"] == m4(projected_unsettled_net)
    assert item["projected_unsettled_net"] is None
    # assert item["projected_net_revenue"] == m4(projected_net_revenue)
    assert item["projected_net_revenue"] is None
    # assert item["projected_net_profit"] == m4(projected_net_profit)
    assert item["projected_net_profit"] is None
    # assert item["projected_nc_prime"] == m4(projected_nc_prime)
    assert item["projected_nc_prime"] is None
    # assert item["projected_cogs_kept"] == m4(projected_cogs_kept)
    assert item["projected_cogs_kept"] is None
    # assert item["projected_roi_real"] == m2(projected_roi)
    assert item["projected_roi_real"] is None
    # assert item["projected_roi_breakeven"] is None
    assert item["projected_roi_breakeven"] is None
    # assert item["projected_ad_gmv"] == m4(projected_ad_gmv)
    assert item["projected_ad_gmv"] is None
    # assert item["projected_ad_system_actual_roi"] == "10.00"
    assert item["projected_ad_system_actual_roi"] is None
    # assert item["projected_ad_system_breakeven_roi"] is None
    assert item["projected_ad_system_breakeven_roi"] is None
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：meta.projection 已替换为 offline 说明。
    assert body["meta"]["projection"] == {
        "status": "offline",
        "note": "历史样本用于估计全损等风险。调整回看天数不会改变 V15 预计最终收支。",
    }
    # assert body["meta"]["projection"]["date_attribution"] == (
    #     "COALESCE(order_time, paid_at)"
    # )
    # assert "尚未送达" in body["meta"]["projection"]["target"]
    # assert "到达海外/已送达后最终全额退款" in body["meta"]["projection"][
    #     "full_loss_sample"
    # ]
    # assert body["meta"]["projection"]["full_loss_rate_source"] == (
    #     "全损订单数（已送达全损+退货退款） ÷ 已送达样本订单数"
    # )
    # assert body["meta"]["projection"]["delivered_full_loss_rate"] == "1.0000"
    # assert "不参与当前预测" in body["meta"]["projection"][
    #     "refund_amount_rate_source"
    # ]
    # # 已送达样本的完结退货退款使全损率=1，风险池 600,000 VND 费后收入
    # # 全额折损；已确认的 100,000 VND 退款只扣一次，未来新增退款为差额。
    # assert item["projected_future_refund_amount"] == m4(
    #     Decimal(500_000) * one_minus_fee * vnd_cny
    # )
    # assert item["projected_unsettled_net"] == "0.0000"
    # # 预计净利润 = 当前净利润 + 未结算净收入调整。
    # assert Decimal(item["projected_net_profit"]) == (
    #     Decimal(item["net_profit"])
    #     + Decimal(item["projected_unsettled_net"])
    #     - Decimal(item["unsettled_net"])
    # ).quantize(_Q4, rounding=ROUND_HALF_UP)
    # # Existing COGS already contains all 16 paid units. Predicted loss is not
    # # subtracted again from terminal profit.
    # assert Decimal(item["projected_net_profit"]) == (
    #     Decimal(item["projected_net_revenue"])
    #     - Decimal(item["cogs_total"])
    #     - Decimal(item["spend"])
    # ).quantize(_Q4, rounding=ROUND_HALF_UP)

    for field in (
        "projection_status",
        # 2026-12-13 统计投影下线（逻辑保留待恢复）：行级投影 basis 键已置 None，
        # 大盘 totals 的 basis 计数键保留活值，两侧不再相等，移出相等循环。
        # "projection_basis_order_count",
        # "projection_basis_qty",
        # "projection_basis_sales",
        # "projection_basis_refund_amount",
        # "projection_terminal_basis_order_count",
        # "projection_terminal_basis_sales",
        # "projection_terminal_full_loss_sales",
        # "projection_terminal_full_loss_order_count",
        # "projection_terminal_full_loss_qty",
        # "projection_completed_basis_order_count",
        # "projection_completed_full_loss_order_count",
        # "projection_delivered_basis_order_count",
        # "projection_delivered_full_loss_order_count",
        "projection_refund_amount_rate",
        "completed_full_loss_rate",
        "delivered_full_loss_rate",
        "delivered_unsettled_order_count",
        "full_loss_exposure_unsettled_order_count",
        "full_loss_exposure_unsettled_sales",
        "confirmed_full_loss_exposure_order_count",
        "confirmed_full_loss_exposure_refund_amount",
        "confirmed_full_loss_exposure_qty",
        "unresolved_unsettled_order_count",
        "unresolved_full_loss_exposure_order_count",
        "unresolved_unsettled_qty",
        "unresolved_full_loss_exposure_qty",
        "unresolved_unsettled_sales",
        "confirmed_unsettled_full_loss_order_count",
        "projected_future_refund_amount",
        "projected_terminal_refund_amount",
        "projected_future_full_loss_order_count",
        "projected_future_full_loss_qty",
        "projected_terminal_full_loss_qty",
        "projected_full_loss_cost",
        "projected_unsettled_net",
        "projected_net_revenue",
        "projected_net_profit",
        "projected_roi_real",
        "projected_roi_breakeven",
        "projected_nc_prime",
        "projected_cogs_kept",
        "projected_ad_gmv",
        "projected_ad_system_actual_roi",
        "projected_ad_system_max_ad_spend",
        "projected_ad_system_breakeven_roi",
    ):
        assert body["totals"][field] == item[field], field
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：大盘 basis 计数键保留活值，
    # 该场景含 1 笔已结算 DELIVERED 样本单。
    assert body["totals"]["projection_basis_order_count"] == 1


def test_spu_roi_excludes_delivered_unsettled_orders_from_full_loss_exposure(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as sess:
        _seed(sess, _seed_delivery_aware_projection_scenario)

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_PROJECTION"},
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]

    # Three orders await settlement, but only the partly refunded IN_TRANSIT
    # order remains exposed. The other two are delivery-terminal by independent
    # evidence: one by sales_orders.status and one by shipment facts.
    # assert item["unsettled_order_count"] == 3
    assert item["unsettled_order_count"] == 3
    assert item["delivered_unsettled_order_count"] == 2
    assert item["full_loss_exposure_unsettled_order_count"] == 1
    assert item["unresolved_unsettled_order_count"] == 3
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：统计投影字段不再输出，键保留置 None。
    # # 送达样本：已结算 DELIVERED 单（带完结退货退款，计入全损分子）、
    # # 未结算但物流 DELIVERED 单、状态 DELIVERED 未结算单，共 3 单；全损率 = 1/3。
    # assert item["projection_delivered_basis_order_count"] == 3
    assert item["projection_delivered_basis_order_count"] is None
    # assert item["projection_delivered_full_loss_order_count"] == 1
    assert item["projection_delivered_full_loss_order_count"] is None
    # assert item["delivered_full_loss_rate"] == "0.3333"
    assert item["delivered_full_loss_rate"] is None
    # # 唯一暴露单按 1/3 全损率预测：1 单 × 1/3 的未来全损单、
    # # 在途 2 件 × 1/3 的未来全损件（实现端为 qty×rate，非 2/3 直除）。
    # assert Decimal(item["projected_future_full_loss_order_count"]) == (
    #     Decimal(1) / Decimal(3)
    # )
    assert item["projected_future_full_loss_order_count"] is None
    # assert Decimal(item["projected_future_full_loss_qty"]) == (
    #     Decimal(2) * (Decimal(1) / Decimal(3))
    # )
    assert item["projected_future_full_loss_qty"] is None
    # assert "已送达" in response.json()["meta"]["projection"]["full_loss_target"]
    assert response.json()["meta"]["projection"] == {
        "status": "offline",
        "note": "历史样本用于估计全损等风险。调整回看天数不会改变 V15 预计最终收支。",
    }


def test_spu_roi_projection_with_no_unsettled_orders_matches_current_result(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as sess:
        _seed_projection_scenario(sess)
        unresolved_pk = sess.execute(
            text(
                "SELECT id FROM commerce.sales_orders "
                "WHERE order_id = 'TEST_ORDER_PROJECTION_UNRESOLVED'"
            )
        ).scalar_one()
        partial_pk = sess.execute(
            text(
                "SELECT id FROM commerce.sales_orders "
                "WHERE order_id = 'TEST_ORDER_PROJECTION_PARTIAL'"
            )
        ).scalar_one()
        _seed_settlement(
            sess,
            order_pk=unresolved_pk,
            external_id="TEST_TXN_PROJECTION_UNRESOLVED",
            amount_vnd="400000",
        )
        _seed_settlement(
            sess,
            order_pk=partial_pk,
            external_id="TEST_TXN_PROJECTION_PARTIAL",
            amount_vnd="100000",
        )
        sess.commit()

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_PROJECTION"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    item = body["items"][0]

    # 2026-12-13 统计投影下线（逻辑保留待恢复）：统计投影字段不再输出，键保留置 None。
    # assert item["projection_status"] == "no_unsettled_orders"
    assert item["projection_status"] is None
    assert item["unsettled_order_count"] == 0
    # assert item["projected_future_full_loss_qty"] == "0"
    assert item["projected_future_full_loss_qty"] is None
    # assert item["projected_unsettled_net"] == "0.0000"
    assert item["projected_unsettled_net"] is None
    # assert item["projected_net_revenue"] == item["net_revenue"]
    assert item["projected_net_revenue"] is None
    # assert item["projected_net_profit"] == item["net_profit"]
    assert item["projected_net_profit"] is None
    # assert item["projected_roi_real"] == item["roi_real"]
    assert item["projected_roi_real"] is None
    # assert item["projected_roi_breakeven"] == item["roi_breakeven"]
    assert item["projected_roi_breakeven"] is None
    # assert item["projected_ad_system_actual_roi"] == item["ad_system_actual_roi"]
    assert item["projected_ad_system_actual_roi"] is None
    # assert item["projected_ad_system_breakeven_roi"] == (
    #     item["ad_system_breakeven_roi"]
    # )
    assert item["projected_ad_system_breakeven_roi"] is None
    # assert body["totals"]["projection_status"] == "no_unsettled_orders"
    assert body["totals"]["projection_status"] is None
    # assert body["totals"]["projected_net_profit"] == body["totals"]["net_profit"]
    assert body["totals"]["projected_net_profit"] is None
