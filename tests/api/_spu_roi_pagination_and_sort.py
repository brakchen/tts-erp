"""排序、分页、搜索、参数校验与空结果 / meta 用例（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy.orm import Session

from tests.api._spu_roi_page import _react_profitability_source
from tests.api._spu_roi_scenarios import _seed_spu_b, _seed_spu_c
from tests.api._spu_roi_seed import _seed, _seed_scenario_a, _seed_shop
from tests.api._spu_roi_support import (
    _Q4,
    K1_CNY,
    USD_CNY,
    USD_VND,
    Q,
    cny4_from_usd,
    m2,
    m4,
)


def test_spu_roi_sort_binding_is_declarative_and_delegated():
    """HeroUI's declared metric fields drive the backend remote-sort callback."""
    table = _react_profitability_source("ProfitabilityTable.tsx")
    query = _react_profitability_source("query.ts")
    page = _react_profitability_source("index.tsx")
    assert "export const columns = [" in table and "columns.map(([title, field])" in table
    assert "allowsSorting" in table and "sortDescriptor=" in table
    assert "onSortChange=" in table and "onSort(String(column), direction" in table
    assert "onSort={(sort, order) => update({ sort, order })}" in page
    assert "sort: q.sort, order: q.order" in query
    assert "priceStats." in table and "priceGroups.flatMap" in table


def test_spu_roi_totals_roi_real_native_reconciliation(
    api_client, readonly_key, db_engine
):
    """totals.roi_real 对账：(Σnet_revenue − Σstrict_full_loss_cost)/Σspend，CNY 口径。

    net_revenue 已含汇率换算，Σ跨 SPU 累加后除 Σspend；比例换币前后不变。
    """
    with Session(db_engine) as sess:
        _seed(sess, _seed_scenario_a)  # spend 10
        _seed(sess, _seed_spu_b)  # spend 50
        _seed(sess, _seed_spu_c)  # spend 10

    h = {"Authorization": f"Bearer {readonly_key}"}
    r = api_client.get("/v2/analytics/spu-roi", headers=h, params={"scope": "all", "profit_basis": "model", "q": Q})
    body = r.json()
    assert body["total"] == 3

    items = {it["spu_id"]: it for it in body["items"]}
    # 场景 B/C 走默认 DEFAULT_K1 = 40 CNY
    # v7：net_revenue = sales × (1−0.308) × (1−refund_rate_spu)
    # 严格全损成本按服务端订单级判定后的件数与单位成本计算。
    # 三 SPU 默认成本 × 5件（unit_cost = 40 × 0.14774 = 5.9096）
    # A：sales=$100, refund=$20, units=5；net=100×0.692×0.80=55.36
    # B：sales=?, refund=?, units=? （按 _seed_spu_b）
    # C：sales=?, refund=?, units=? （按 _seed_spu_c）
    # 统一验证：totals.roi_real == (Σnet_revenue − Σstrict_full_loss_cost) / Σspend
    total_net_revenue_cny = sum(Decimal(it["net_revenue"]) for it in items.values())
    total_strict_full_loss_cost_cny = sum(Decimal(it["strict_full_loss_cost"]) for it in items.values())
    total_spend_cny = sum(Decimal(it["spend"]) for it in items.values())
    expected = (total_net_revenue_cny - total_strict_full_loss_cost_cny) / total_spend_cny
    assert body["totals"]["roi_real"] == m2(Decimal(expected))


def test_spu_roi_totals_roi_real_single_row_matches_item(
    api_client, readonly_key, db_engine
):
    """单行场景:totals.roi_real == 该行 roi_real(同源同公式)。

    v7 单 SPU：净收入按已结算/未结算分层，D1 DEFAULT=40 CNY 后 net_profit
    同步变动；此处仅断言 totals == items[0].roi_real。
    """
    with Session(db_engine) as sess:
        _seed(sess, _seed_scenario_a)
    r2 = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_A"},
    )
    body2 = r2.json()
    assert body2["total"] == 1
    assert body2["totals"]["roi_real"] == body2["items"][0]["roi_real"]


def test_spu_roi_single_spu_row_metrics_align_with_dashboard_totals(
    api_client, readonly_key, db_engine
):
    """单 SPU 范围内，行级明细和盈利大盘必须使用完全相同的 v10 口径。

    多 SPU 大盘仍需按订单全局去重，不能简单累加行；单 SPU 是排除跨 SPU
    重复后的最小对齐反馈环。
    """
    with Session(db_engine) as sess:
        _seed(sess, _seed_scenario_a)

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_A"},
    )
    body = response.json()
    assert response.status_code == 200
    assert body["total"] == 1
    row = body["items"][0]
    totals = body["totals"]

    for field in (
        "total_orders",
        "effective_order_count",
        "refund_order_count",
        "strict_full_loss_order_count",
        "domestic_cancelled_order_count",
        "overseas_cancelled_order_count",
    ):
        assert row[field] == totals[field], field

    assert Decimal(row["effective_sales"]) == Decimal(totals["effective_sales"])
    for field in ("effective_order_rate", "refund_rate", "strict_full_loss_rate", "cancel_rate"):
        assert Decimal(row[field]) == Decimal(totals[field]), field


# ─── 分页 / 搜索 / 排序 ───────────────────────────────────────────────


def test_spu_roi_default_sort_roi_asc_pagination_and_totals(
    api_client, readonly_key, db_engine
):
    """3 个活动 SPU:v7 默认 ROI 升序(D8 保留端点默认 sort=roi_real 不动);
    分页 limit/offset;totals 跨分页加总。

    v7 ROI 值变动（成本默认 40 CNY + 未结算 ×(1−r̂)×(1−rate)）。校验 ROI
    排序顺序与具体数值一同产出（不写死数字，从 net_revenue/strict_full_loss_cost/
    spend 反推）。
    """
    with Session(db_engine) as sess:
        _seed(sess, _seed_scenario_a)
        _seed(sess, _seed_spu_b)
        _seed(sess, _seed_spu_c)

    h = {"Authorization": f"Bearer {readonly_key}"}
    r = api_client.get(
        "/v2/analytics/spu-roi", headers=h, params={"scope": "all", "profit_basis": "model", "q": Q, "sort": "roi_real"}
    )
    body = r.json()
    assert body["total"] == 3

    # 从实际响应推导期望顺序与值
    items = body["items"]
    spu_roi = {it["spu_id"]: Decimal(it["roi_real"]) for it in items}
    # A spend=10, B=50, C=10（已知常数）
    expected_order = sorted(spu_roi, key=lambda k: spu_roi[k])
    assert [i["spu_id"] for i in items] == expected_order
    for spu_id in spu_roi:
        # 不再写死：从行 net_revenue/strict_full_loss_cost/spend 反推（舍入到 2dp）
        row = next(it for it in items if it["spu_id"] == spu_id)
        nc = Decimal(row["net_revenue"])
        rl = Decimal(row["strict_full_loss_cost"])
        sp = Decimal(row["spend"])
        if sp != 0:
            expected = (nc - rl) / sp
            # 服务端 quantize 2dp（HALF_UP）
            assert Decimal(row["roi_real"]) == expected.quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )

    totals = body["totals"]
    assert totals["row_count"] == 3
    assert totals["order_count"] == 3
    assert totals["cancelled_order_count"] == 1
    assert totals["total_orders"] == 4
    assert totals["spend"] == m4(
        sum((Decimal(v) * USD_CNY for v in (10, 50, 10)), Decimal(0))
    )
    assert totals["sales"] == cny4_from_usd("220")
    assert totals["gmv"] == cny4_from_usd("260")
    assert totals["refund_net_amount"] == cny4_from_usd("20")

    # totals = 行加总（money 4 位）
    row_sum = {
        "spend": sum((Decimal(i["spend"]) for i in items), Decimal(0)),
        "sales": sum((Decimal(i["sales"]) for i in items), Decimal(0)),
        "refund_net_amount": sum(
            (Decimal(i["refund_net_amount"]) for i in items), Decimal(0)
        ),
        "current_net_profit": sum(
            (Decimal(i["current_net_profit"]) for i in items), Decimal(0)
        ),
        "cogs_total": sum((Decimal(i["cogs_total"]) for i in items), Decimal(0)),
        "net_revenue": sum((Decimal(i["net_revenue"]) for i in items), Decimal(0)),
    }
    # totals 按服务端未量化 Decimal 加总；逐行 wire 值已量化 4 位，允许 1 个最小单位尾差。
    for field, value in row_sum.items():
        assert abs(value - Decimal(totals[field])) <= _Q4

    # 分页：limit=2 → B,C;offset=2 → A
    r2 = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": Q, "sort": "roi_real", "limit": 2, "offset": 0},
    )
    b2 = r2.json()
    assert [i["spu_id"] for i in b2["items"]] == expected_order[:2]
    assert b2["total"] == 3
    assert b2["totals"]["row_count"] == 3

    r3 = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": Q, "sort": "roi_real", "limit": 2, "offset": 2},
    )
    b3 = r3.json()
    assert [i["spu_id"] for i in b3["items"]] == expected_order[2:]
    for page in (b2, b3):
        for field in ("cogs_total", "net_revenue"):
            assert page["totals"][field] == totals[field]


def test_spu_roi_sort_order_desc_and_search(api_client, readonly_key, db_engine):
    with Session(db_engine) as sess:
        _seed(sess, _seed_scenario_a)
        _seed(sess, _seed_spu_b)
        _seed(sess, _seed_spu_c)

    h = {"Authorization": f"Bearer {readonly_key}"}
    # 搜索 spu_id 子串
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_C"},
    )
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["spu_id"] == "TEST_ROI_SPU_C"

    # sort=net_profit + order=desc
    r2 = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={
            "scope": "all",
            "profit_basis": "model",
            "q": Q,
            "sort": "current_net_profit",
            "order": "desc",
        },
    )
    body2 = r2.json()
    profits = [Decimal(i["current_net_profit"]) for i in body2["items"]]
    assert profits == sorted(profits, reverse=True)
    # A 17.0390(新基线 30.8%)… 排序断言见下(以实际为准)
    assert body2["items"][0]["spu_id"] == "TEST_ROI_SPU_A"

    # sort=spend desc 与 sort=sales asc
    r3 = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": Q, "sort": "spend", "order": "desc"},
    )
    b3 = r3.json()
    assert [i["spu_id"] for i in b3["items"]] == [
        "TEST_ROI_SPU_B",  # spend 50
        "TEST_ROI_SPU_A",
        "TEST_ROI_SPU_C",
    ]


def test_spu_roi_rejects_bad_params(api_client, readonly_key, db_engine):
    with Session(db_engine) as sess:
        shop_pk = _seed_shop(sess, "TEST_SELLER_BAD_PARAMS")
        sess.commit()

    h = {"Authorization": f"Bearer {readonly_key}"}
    # 未知 sort → 422;limit 超上限 → 422
    assert (
        api_client.get(
            "/v2/analytics/spu-roi",
            headers=h,
            params={"scope": "all", "profit_basis": "model", "sort": "bogus"},
        ).status_code
        == 422
    )
    assert (
        api_client.get(
            "/v2/analytics/spu-roi",
            headers=h,
            params={"scope": "all", "profit_basis": "model", "limit": 99999},
        ).status_code
        == 422
    )
    # 旧费率参数不再进入 Decimal 解析，也不能覆写店铺费率。
    for value in ("abc", "NaN", "Infinity", "1e9999999"):
        response = api_client.get(
            "/v2/analytics/spu-roi", headers=h,
            params={"shop_pk": shop_pk, "profit_basis": "model", "fee_rate": value},
        )
        assert response.status_code == 200, response.text
        assert response.json()["meta"]["fee"]["override"] is None
    parameters = api_client.get("/openapi.json").json()["paths"][
        "/v2/analytics/spu-roi"
    ]["get"]["parameters"]
    assert {"fee_rate", "include_all"}.isdisjoint(p["name"] for p in parameters)
    # 精确 SPU scope 必须有有效值、有界，且不能和展示层 q 混用。
    bad_spu_params = [
        {"profit_basis": "model", "shop_pk": shop_pk, "spu_ids": ",，，"},
        {"profit_basis": "model", "spu_ids": "TEST_ROI_SPU_A"},  # 精确 scope 必须绑定内部 shop_pk
        {"profit_basis": "model", "shop_pk": shop_pk, "spu_ids": "X" * 129},
        {"profit_basis": "model", "shop_pk": shop_pk,
         "spu_ids": ",".join(f"TEST_{index}" for index in range(101))},
        {"profit_basis": "model", "shop_pk": shop_pk, "q": "TEST", "spu_ids": "TEST_ROI_SPU_A"},
    ]
    for params in bad_spu_params:
        response = api_client.get(
            "/v2/analytics/spu-roi",
            headers=h,
            params=params,
        )
        assert response.status_code == 422, (params, response.text)

    invalid_options = api_client.get(
        "/v2/commerce/channel-product-options",
        headers=h,
        params={"shop_pk": shop_pk, "spu_ids": "，，"},
    )
    assert invalid_options.status_code == 422


def test_spu_roi_empty_result_and_meta(api_client, readonly_key):
    """q 不命中 → items 空 + envelope 结构 + meta 字段齐全。"""
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_NO_MATCH_XYZ"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["items"] == []
    assert body["total"] == 0
    assert body["totals"] == {
        "row_count": 0,
        "order_count": 0,
        "cancelled_order_count": 0,
        "total_orders": 0,
        "spend": "0.0000",
        "sales": "0.0000",
        "gmv": "0.0000",
        "refund_net_amount": "0.0000",
        "strict_full_loss_cost": "0.0000",
        "cogs_total": "0.0000",
        "net_revenue": "0.0000",
        "net_profit": "0.0000",
        "roi_real": None,  # Σspend=0 → null(页面显示 —)
        "refund_order_count": 0,
        "strict_full_loss_qty": 0,
        "strict_full_loss_cancelled_qty": 0,
        "domestic_cancelled_order_count": 0,
        "overseas_cancelled_order_count": 0,
        "roi_breakeven": None,
        "effective_sales": "0.0000",
        "effective_order_count": 0,
        "effective_order_rate": None,
        "strict_full_loss_order_count": 0,
        "refund_rate": None,
        "strict_full_loss_rate": None,
        "cancel_rate": None,
        "ad_system_actual_roi": None,
        "ad_system_breakeven_roi": None,
        "ad_system_max_ad_spend": "0.0000",
        "ad_system_remaining_ad_spend_capacity": "0.0000",
        "ad_system_breakeven_roi_status": "estimated_known_costs",
        # 2026-12-13 统计投影下线（逻辑保留待恢复）：totals 活值仅保留 basis 计数与当前事实，
        # projection_status 与全部 projected_* 置 None。
        "projection_status": None,
        "projection_basis_order_count": 0,
        "projection_basis_qty": 0,
        "projection_basis_sales": "0.0000",
        "projection_basis_refund_amount": "0.0000",
        "projection_terminal_basis_order_count": 0,
        "projection_terminal_basis_sales": "0.0000",
        "projection_terminal_full_loss_sales": "0.0000",
        "projection_terminal_full_loss_order_count": 0,
        "projection_terminal_full_loss_qty": 0,
        "projection_completed_basis_order_count": 0,
        "projection_completed_full_loss_order_count": 0,
        "projection_delivered_basis_order_count": 0,
        "projection_delivered_full_loss_order_count": 0,
        "projection_refund_amount_rate": None,
        "completed_full_loss_rate": None,
        "delivered_full_loss_rate": None,
        "unsettled_order_count": 0,
        "delivered_unsettled_order_count": 0,
        "full_loss_exposure_unsettled_order_count": 0,
        "full_loss_exposure_unsettled_sales": "0.0000",
        "confirmed_full_loss_exposure_order_count": 0,
        "confirmed_full_loss_exposure_qty": 0,
        "confirmed_full_loss_exposure_refund_amount": "0.0000",
        "unresolved_unsettled_order_count": 0,
        "unresolved_full_loss_exposure_order_count": 0,
        "unresolved_unsettled_qty": 0,
        "unresolved_full_loss_exposure_qty": 0,
        "unresolved_unsettled_sales": "0.0000",
        "confirmed_unsettled_refund_amount": "0.0000",
        "confirmed_unsettled_full_loss_order_count": 0,
        "confirmed_unsettled_full_loss_qty": 0,
        "projected_future_refund_amount": None,
        "projected_terminal_refund_amount": None,
        "projected_future_full_loss_order_count": None,
        "projected_future_full_loss_qty": None,
        "projected_terminal_full_loss_qty": None,
        "projected_full_loss_cost": None,
        "projected_unsettled_net": None,
        "projected_net_revenue": "0.0000",
        "projected_net_profit": "0.0000",
        "projected_roi_real": None,
        "projected_roi_breakeven": None,
        "projected_nc_prime": None,
        "projected_cogs_kept": None,
        "projected_ad_gmv": None,
        "projected_ad_system_actual_roi": None,
        "projected_ad_system_max_ad_spend": None,
        "projected_ad_system_breakeven_roi": None,
        "profit_status": "break_even",
        "roi_status": "unavailable",
        # V2 model 口径追加的对比字段（无订单/无广告时全部为 0）。
        "current_net_profit": "0.0000",
        "projected_cogs_total": "0.0000",
        "forecast_ad_spend": "0.0000",
        "forecast_quality": {
            "total_count": 0,
            "covered_count": 0,
            "estimated_count": 0,
            "missing_count": 0,
            "coverage_rate": None,
        },
        "returnRefundOrderCount": 0,
        "returnRefundRate": None,
    }
    meta = body["meta"]
    assert meta["fx"]["usd_vnd"] == "26330.0000"
    assert meta["fx"]["cny_usd"] == "0.1477"
    assert Decimal(meta["fx"]["usd_cny"]) == USD_CNY
    assert meta["fx"]["cny_vnd"] == format(USD_VND / USD_CNY, "f")
    assert meta["fx"]["vnd_cny"] == format(USD_CNY / USD_VND, "f")
    assert meta["fx"]["as_of"] == "2099-09-06"
    assert meta["fx"]["source"] == "fx-cache"
    assert isinstance(meta["fx"]["snapshot_id"], int)
    # ``mode`` 是 stable API 的兼容别名；``source`` 提供细化后的逐店来源。
    assert meta["fee"]["mode"] == "baseline"
    assert meta["fee"]["source"] == "baseline"
    assert meta["fee"]["rate"] == "0.3080"
    assert meta["fee"]["override"] is None
    assert meta["cost_assumption"]
    assert "first_day" in meta["window"]
    assert "last_day" in meta["window"]
    # meta.window (v8)：销售/退款默认不裁剪，但 ad 不再是“视图全窗口”
    assert "ad=视图全窗口累计" not in meta["window"]["note"]
    assert "w_start/w_end" in meta["window"]["note"]
    assert meta["unattributed_refund_lines"] >= 0
    assert meta["computed_at"]
    assert meta["currency"] == {
        "display": "CNY",
        "native": {"ad": "USD", "sales_refund": "VND", "cost": "CNY"},
    }
    assert meta["ad_system_roi"]["actual_formula"] == "广告归因GMV ÷ 广告实际消耗"
    assert meta["ad_system_roi"]["additional_costs_status"] == "not_modeled"
    assert meta["ad_system_roi"]["advertising_credit_status"] == (
        "not_available_separately"
    )
    assert "不混入广告赠金" in meta["ad_system_roi"]["spend_basis"]
    assert "已知成本下限估算" in meta["ad_system_roi"]["warning"]
    assert "ad_system_other_necessary_costs_not_modeled" in meta["warnings"]
    # 金额列可 JSON 序列化(Decimal 已转字符串)
    json.dumps(body)


def test_spu_roi_retired_fee_rate_uses_baseline(api_client, readonly_key, db_engine):
    with Session(db_engine) as sess:
        _seed(sess, _seed_scenario_a)

    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_A", "fee_rate": "0.20"},
    )
    body = r.json()
    assert body["total"] == 1
    meta = body["meta"]
    assert meta["fee"]["source"] == "baseline"
    assert meta["fee"]["rate"] == "0.3080"
    assert meta["fee"]["override"] is None
    # 旧参数不再覆写基线 0.308；金额统一输出 CNY。
    item = body["items"][0]
    assert item["platform_fee"] == cny4_from_usd("30.8")
    expected_net_profit = (
        Decimal(2633000) / (USD_VND / USD_CNY) * Decimal("0.692") * Decimal("0.8")
        - Decimal(5) * K1_CNY
        - Decimal(10) * USD_CNY
    )
    assert item["current_net_profit"] == m4(expected_net_profit)
