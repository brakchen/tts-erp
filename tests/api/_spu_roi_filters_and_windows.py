"""行范围/状态过滤、时间窗与广告查询范围用例（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api._spu_roi_scenarios import _seed_status_mix, _seed_window_spu
from tests.api._spu_roi_seed import (
    _seed,
    _seed_ad_dump,
    _seed_order_line,
    _seed_scenario_a,
    _seed_shop,
    _seed_spu,
)
from tests.api._spu_roi_support import PAID_ORDER_STATUS, Q, cny4_from_usd
from tts_erp_v2.analytics.spu_profitability import (
    _context,
    _sql,
)

# ─── 行范围(include_all)──────────────────────────────────────────────


def test_spu_roi_exact_selection_keeps_idle_rows(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as sess:
        spu_pk = _seed(sess, _seed_scenario_a)
        shop_pk = sess.execute(
            text("SELECT shop_pk FROM commerce.products_spu WHERE id = :id"),
            {"id": spu_pk},
        ).scalar_one()
        inactive_pk = _seed(
            sess, lambda session: _seed_spu(session, shop_pk, "TEST_ROI_SPU_INACTIVE")
        )

    # 默认:无活动 SPU 不在行范围
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "q": Q},
    )
    body = r.json()
    assert body["total"] == 1
    assert [i["spu_id"] for i in body["items"]] == ["TEST_ROI_SPU_A"]

    # 精确选择无活动商品：金额全 0、ROI null
    r2 = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"shop_pk": shop_pk,
                "profit_basis": "model",
                "spu_ids": "TEST_ROI_SPU_A,TEST_ROI_SPU_INACTIVE"},
    )
    body2 = r2.json()
    assert body2["total"] == 2
    by_id = {i["spu_id"]: i for i in body2["items"]}
    assert inactive_pk == by_id["TEST_ROI_SPU_INACTIVE"]["spu_pk"]
    zero = by_id["TEST_ROI_SPU_INACTIVE"]
    assert zero["ad_count"] == 0
    assert zero["spend"] == "0.0000"
    assert zero["sales"] == "0.0000"
    assert zero["units_sold"] == 0
    assert zero["refund_net_amount"] == "0.0000"
    assert zero["net_profit"] == "0.0000"
    assert zero["roi_real"] is None
    assert zero["roi_breakeven"] is None
    assert zero["roi_l0"] is None
    assert zero["refund_rate"] is None
    assert zero["cpa"] is None


def test_spu_roi_retired_include_all_cannot_expand_activity_scope(
    api_client, readonly_key, db_engine
):
    """默认搜索覆盖所有状态；已移除的 include_all 不能添加无活动目录行。"""
    with Session(db_engine) as sess:
        _seed(sess, _seed_status_mix)

    h = {"Authorization": f"Bearer {readonly_key}"}
    # 默认:所有状态且有活动的行
    r = api_client.get("/v2/analytics/spu-roi", headers=h, params={"scope": "all", "profit_basis": "model", "q": Q})
    body = r.json()
    assert body["total"] == 2
    by_id = {i["spu_id"] for i in body["items"]}
    assert by_id == {"TEST_ROI_SPU_ACTIVE_ON", "TEST_ROI_SPU_DEACTIVE_ON"}

    # 旧参数不再拓宽默认活动范围
    r2 = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": Q, "include_all": "true"},
    )
    body2 = r2.json()
    assert body2["total"] == 2
    assert {i["spu_id"] for i in body2["items"]} == by_id


def test_spu_roi_default_includes_deactivated_spu_with_sales(
    api_client, readonly_key, db_engine
):
    """默认明细包含有活动的下架商品，且不改变整店大盘汇总。"""
    seller = "TEST_SELLER_ALIGNED"

    def _seed_aligned(sess):
        shop_pk = _seed_shop(sess, seller)
        active_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_ALIGNED_ACTIVE")
        deactivated_pk = _seed_spu(
            sess, shop_pk, "TEST_ROI_SPU_ALIGNED_DEACTIVE", status="DEACTIVATE"
        )
        for suffix, spu_pk in (
            ("ACTIVE", active_pk),
            ("DEACTIVE", deactivated_pk),
        ):
            _seed_order_line(
                sess,
                shop_pk=shop_pk,
                spu_pk=spu_pk,
                order_id=f"TEST_ORDER_ALIGNED_{suffix}",
                status=PAID_ORDER_STATUS,
                line_ext=f"TEST_LINE_ALIGNED_{suffix}",
                qty="1",
                unit_price="263300",
                paid=True,
            )
        return shop_pk

    with Session(db_engine) as sess:
        shop_pk = _seed(sess, _seed_aligned)

    h = {"Authorization": f"Bearer {readonly_key}"}
    default = api_client.get(
        "/v2/analytics/spu-roi", headers=h, params={"shop_pk": shop_pk, "profit_basis": "model"}
    )
    assert default.status_code == 200, default.text
    body = default.json()
    assert {i["spu_id"] for i in body["items"]} == {
        "TEST_ROI_SPU_ALIGNED_ACTIVE", "TEST_ROI_SPU_ALIGNED_DEACTIVE"
    }
    # 大盘 totals 用宽集合:同店铺、窗口内有活动的全部 SPU(两个 SPU 各有一张已付款单)
    # → 2 个 SPU、2 张单。
    assert body["totals"]["row_count"] == 2
    assert body["totals"]["total_orders"] == 2

    every = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"shop_pk": shop_pk, "profit_basis": "model", "include_all": "true"},
    )
    assert every.status_code == 200, every.text
    every_body = every.json()
    assert {i["spu_id"] for i in every_body["items"]} == {
        "TEST_ROI_SPU_ALIGNED_ACTIVE", "TEST_ROI_SPU_ALIGNED_DEACTIVE"
    }
    # include_all 不改大盘口径:仍是宽集合的 2 个 SPU、2 张单。
    assert every_body["totals"]["row_count"] == 2
    assert every_body["totals"]["total_orders"] == 2


def test_spu_roi_listed_only_filters_active_rows(
    api_client, readonly_key, db_engine
):
    """listed_only=true 仅返回已上架且有活动的商品，旧参数不改变范围。"""
    with Session(db_engine) as sess:
        _seed(sess, _seed_status_mix)

    h = {"Authorization": f"Bearer {readonly_key}"}
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": Q, "listed_only": "true"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    assert {i["spu_id"] for i in body["items"]} == {"TEST_ROI_SPU_ACTIVE_ON"}

    r2 = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": Q, "listed_only": "true", "include_all": "true"},
    )
    assert r2.status_code == 200, r2.text
    body2 = r2.json()
    assert body2["total"] == 1
    assert {i["spu_id"] for i in body2["items"]} == {"TEST_ROI_SPU_ACTIVE_ON"}


@pytest.mark.parametrize("selection", ["activity", "exact", "focused"])
@pytest.mark.parametrize("listing", ["all", "listed", "delisted"])
def test_spu_roi_status_filters_catalog_and_preserves_totals(
    api_client, readonly_key, db_engine, selection, listing
):
    """只有明确选择状态时才按状态过滤，默认接受全部状态。

    下架白名单在分页前只限定明细行;汇总是宽集合口径。

    下架白名单不再收窄 totals:totals 用同店铺、窗口内有活动的全部 SPU,与
    无活动/精确/关注范围的选择无关。种子里只有 IDLE 没有下单。
    """
    statuses = {
        "DEACTIVATE": "DEACTIVATE", "DELETED": "DELETED",
        "SUSPENDED": "SUSPENDED", "ARCHIVED": "ARCHIVED",
        "LOWER": "deactivate", "ACTIVE": "ACTIVATE", "DRAFT": "DRAFT",
        "UNKNOWN": "TEST_UNKNOWN", "NULL": None, "IDLE": "SELLER_DEACTIVATED",
        "SELLER": "SELLER_DEACTIVATED", "SELLER_LOWER": "seller_deactivated",
    }
    selected = set(statuses) - {"ARCHIVED"} if selection != "activity" else set(statuses)
    with Session(db_engine) as sess:
        shop_pk = _seed_shop(sess, "TEST_SELLER_DELISTED")
        for suffix, status in statuses.items():
            spu_id = f"TEST_ROI_DELISTED_{suffix}"
            spu_pk = _seed_spu(sess, shop_pk, spu_id, status=status)
            if suffix != "IDLE":
                _seed_order_line(
                    sess, shop_pk=shop_pk, spu_pk=spu_pk,
                    order_id=f"TEST_ORDER_DELISTED_{suffix}",
                    status=PAID_ORDER_STATUS, line_ext=f"TEST_LINE_DELISTED_{suffix}",
                    qty="1", unit_price="263300", paid=True,
                )
            if selection == "focused" and suffix in selected:
                sess.execute(
                    text("INSERT INTO reporting.focused_spus (shop_pk, spu_id, active) "
                         "VALUES (:shop_pk, :spu_id, true)"),
                    {"shop_pk": shop_pk, "spu_id": spu_id},
                )
        sess.commit()

    params = {
        "shop_pk": shop_pk, "listed_only": str(listing == "listed").lower(),
        "delisted_only": str(listing == "delisted").lower(),
        "profit_basis": "model",
    }
    if selection == "exact":
        params["spu_ids"] = ",".join(f"TEST_ROI_DELISTED_{suffix}" for suffix in sorted(selected))
    elif selection == "focused":
        params["scope"] = "focused"
    headers = {"Authorization": f"Bearer {readonly_key}"}
    response = api_client.get("/v2/analytics/spu-roi", headers=headers, params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    if listing == "listed":
        expected = {"ACTIVE"} & selected
    elif listing == "delisted":
        expected = {
            "DEACTIVATE", "DELETED", "SUSPENDED", "ARCHIVED", "LOWER",
            "SELLER", "SELLER_LOWER", "IDLE",
        } & selected
    else:
        expected = set(selected)
    if selection == "activity":
        expected.discard("IDLE")
    # 宽集合 = 同店铺、授权范围内的全部 SPU(不受目录过滤与活动范围裁剪):
    # 所有状态都计入 row_count，仅 IDLE 没有已付款单。状态筛选不收窄它。
    # 2026-12-18 固定 V2 契约（#14）：关注大盘只汇总关注清单本身。
    if selection == "focused":
        wide_row_count = len(selected)
        wide_total_orders = len(selected) - 1  # IDLE 在关注清单内但没有已付款单
    else:
        wide_row_count = len(statuses)
        wide_total_orders = len(statuses) - 1
    assert {item["spu_id"] for item in body["items"]} == {
        f"TEST_ROI_DELISTED_{suffix}" for suffix in expected
    }
    assert body["total"] == len(expected)
    assert body["totals"]["row_count"] == wide_row_count
    assert body["totals"]["total_orders"] == wide_total_orders
    page = api_client.get(
        "/v2/analytics/spu-roi", headers=headers, params={**params, "limit": 1, "offset": 1}
    )
    assert page.status_code == 200, page.text
    assert len(page.json()["items"]) == min(1, max(0, len(expected) - 1))
    assert page.json()["total"] == body["total"]
    assert page.json()["totals"] == body["totals"]


def test_spu_roi_rejects_conflicting_listing_filters(api_client, readonly_key):
    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={"scope": "all", "profit_basis": "model", "listed_only": "true", "delisted_only": "true"},
    )
    assert response.status_code == 422
    assert "cannot be combined" in response.json()["detail"]


def test_spu_roi_window_params_clip_sales_and_refunds_by_order_time(
    api_client, readonly_key, db_engine
):
    """退款金额、件数、订单数统一跟随原订单时间归属。"""
    with Session(db_engine) as sess:
        _seed(sess, _seed_window_spu)
        win_shop_pk = sess.execute(
            text("SELECT id FROM commerce.shops WHERE shop_id = 'TEST_SELLER_WIN'")
        ).scalar_one()

    h = {"Authorization": f"Bearer {readonly_key}"}
    # 默认(无窗口参数):全历史累计 → 两单两退款都在(带 shop_pk:coverage 只算本店,
    # 断言确定性,不受共享库其它店铺真实数据影响)
    r = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"q": "TEST_ROI_SPU_WIN", "shop_pk": win_shop_pk, "profit_basis": "model"},
    )
    body = r.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["order_count"] == 2
    assert item["units_sold"] == 5
    assert item["sales"] == cny4_from_usd("100")
    assert item["refund_order_count"] == 2
    assert item["refund_return_qty"] == 2
    assert item["refund_return_amount"] == cny4_from_usd("40")
    assert body["totals"]["refund_order_count"] == 2
    assert "ad=视图全窗口累计" not in body["meta"]["window"]["note"]
    assert "未裁剪" in body["meta"]["window"]["note"]
    # 可裁剪数据覆盖范围也按订单时间，而不是售后发生时间。
    w = body["meta"]["window"]
    assert w["coverage_first_day"] == "2026-08-01"
    assert w["coverage_last_day"] == "2026-09-01"

    # 9 月窗口只纳入 9 月订单 W1；W2 虽在 9 月退款，仍归属 8 月而被排除。
    r2 = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={
            "q": "TEST_ROI_SPU_WIN",
            "shop_pk": win_shop_pk,
            "profit_basis": "model",
            "w_start": "2026-09-01",
            "w_end": "2026-09-30",
        },
    )
    body2 = r2.json()
    assert body2["total"] == 1
    item2 = body2["items"][0]
    assert item2["order_count"] == 1, item2
    assert item2["units_sold"] == 3
    assert item2["sales"] == cny4_from_usd("60")
    assert item2["refund_order_count"] == 1
    assert item2["refund_return_qty"] == 1
    assert item2["refund_return_amount"] == cny4_from_usd("20")
    assert item2["strict_full_loss_qty"] == 0
    assert body2["totals"]["refund_order_count"] == 1
    assert body2["totals"]["strict_full_loss_order_count"] == 0
    assert "跟随原订单" in body2["meta"]["window"]["note"]
    assert body2["totals"]["sales"] == cny4_from_usd("60")
    assert body2["totals"]["gmv"] == cny4_from_usd("60")
    assert body2["totals"]["order_count"] == 1
    assert body2["totals"]["cancelled_order_count"] == 0
    assert body2["totals"]["total_orders"] == 1

    # 精确到 9 月 1 日：9 月 10 日才退款的 W1 仍完整归入订单日。
    order_day = {"w_start": "2026-09-01", "w_end": "2026-09-01"}
    r3 = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={
            "scope": "all",
            "profit_basis": "model",
            "q": "TEST_ROI_SPU_WIN",
            **order_day,
        },
    )
    item3 = r3.json()["items"][0]
    assert item3["refund_order_count"] == 1
    assert item3["refund_return_qty"] == 1
    assert item3["refund_return_amount"] == cny4_from_usd("20")
    assert item3["strict_full_loss_qty"] == 0

    # 退款发生日 9 月 10 日没有订单，不能单独把退款计入该日。
    refund_day = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={
            "q": "TEST_ROI_SPU_WIN",
            "shop_pk": win_shop_pk,
            "profit_basis": "model",
            "w_start": "2026-09-10",
            "w_end": "2026-09-10",
        },
    ).json()
    assert refund_day["total"] == 0
    assert refund_day["totals"]["refund_order_count"] == 0

    # 不传窗口 = 全历史:两单都在(与上面 item 断言同源)
    assert body["totals"]["sales"] == cny4_from_usd("100")
    assert body["totals"]["gmv"] == cny4_from_usd("100")
    assert body["totals"]["order_count"] == 2
    assert body["totals"]["total_orders"] == 2


def test_spu_roi_ad_query_pushes_shop_scope_and_index_contract():
    """SPU ROI 广告事实查询显式按店铺 seller_id 下推，并有配套索引。"""
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "0051_spu_roi_query_indexes.py"
    ).read_text(encoding="utf-8")

    ad_sql = _sql._SQL_ROI_AD.text
    assert "d.seller_id = ANY(CAST(:selected_seller_ids AS text[]))" in ad_sql
    assert "cp.id = ANY(CAST(:selected_pks AS bigint[]))" in ad_sql
    assert "ix_ad_daily_roi_seller_product_day" in migration
    assert "ON plugin.ad_daily (seller_id, product_id, day)" in migration
    assert "WHERE endpoint = '/oec_ads/shopping/v1/oec/stat/post_product_list'" in migration
    assert "ix_sales_order_lines_spu_order" in migration
    assert "ix_tracking_events_shipment_action" in migration
    assert "CONCURRENTLY IF NOT EXISTS" in migration


@pytest.mark.parametrize("region", ["VN", "CN", "GB", "US", None])
@pytest.mark.parametrize("single_shop", [False, True])
def test_spu_roi_date_window_always_uses_vietnam_midnights(
    api_client, readonly_key, db_engine, region, single_shop
):
    """Every region and cross-shop query uses complete Vietnam calendar days."""
    local_day = date(2026, 9, 1)
    start, end = _context._window_dates(
        local_day, local_day, ZoneInfo("Asia/Ho_Chi_Minh")
    )
    assert start == datetime(2026, 8, 31, 17, tzinfo=UTC)
    assert end == datetime(2026, 9, 1, 17, tzinfo=UTC)

    spring_forward = date(2026, 3, 29)
    gb_start, gb_end = _context._window_dates(
        spring_forward, spring_forward, ZoneInfo("Europe/London")
    )
    assert gb_start is not None and gb_end is not None
    assert gb_end - gb_start == timedelta(hours=23)

    with Session(db_engine) as sess:
        shop_pk = _seed_shop(sess, "TEST_SELLER_LOCAL_DAY", region=region)
        spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_LOCAL_DAY")
        for order_id, order_iso in (
            ("BEFORE", "2026-08-31T16:59:59+00:00"),
            ("AT_START", "2026-08-31T17:00:00+00:00"),
            ("BEFORE_END", "2026-09-01T16:59:59+00:00"),
            ("AT_END", "2026-09-01T17:00:00+00:00"),
        ):
            _seed_order_line(
                sess,
                shop_pk=shop_pk,
                spu_pk=spu_pk,
                order_id=f"TEST_ORDER_LOCAL_DAY_{order_id}",
                status=PAID_ORDER_STATUS,
                line_ext=f"TEST_LINE_LOCAL_DAY_{order_id}",
                qty="1",
                unit_price="100000",
                paid=True,
                order_iso=order_iso,
            )
        sess.commit()

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={
            **({"shop_pk": shop_pk} if single_shop else {"scope": "all"}),
            "profit_basis": "model",
            "q": "TEST_ROI_SPU_LOCAL_DAY",
            "w_start": local_day.isoformat(),
            "w_end": local_day.isoformat(),
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["totals"]["total_orders"] == 2
    assert response.json()["meta"]["window"]["timezone"] == "Asia/Ho_Chi_Minh"
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：meta.projection 已替换为 offline 说明。
    # assert response.json()["meta"]["projection"]["timezone"] == "Asia/Ho_Chi_Minh"
    assert response.json()["meta"]["projection"]["status"] == "offline"


def test_spu_roi_date_window_accepts_a_shop_without_a_region_timezone(
    api_client, readonly_key, db_engine
):
    with Session(db_engine) as sess:
        shop_pk = _seed_shop(sess, "TEST_SELLER_UNKNOWN_REGION", region="US")
        _seed_spu(sess, shop_pk, "TEST_ROI_SPU_UNKNOWN_REGION")
        sess.commit()

    response = api_client.get(
        "/v2/analytics/spu-roi",
        headers={"Authorization": f"Bearer {readonly_key}"},
        params={
            "shop_pk": shop_pk,
            "profit_basis": "model",
            "w_start": "2026-09-01",
            "w_end": "2026-09-01",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["meta"]["window"]["timezone"] == "Asia/Ho_Chi_Minh"


def test_spu_roi_date_window_clips_ad(api_client, readonly_key, db_engine):
    """v8 (2026-09-15 fix/spu-roi-ad-window-clip)：起始/截止日同时裁剪广告。

    v8 主动从 _SQL_ROI_AD / _SQL_DETAIL_ADS 删 ad_daily ∪ ad_today 的“全窗
    累计”逻辑，改成 ad_daily.day 按请求日期范围裁剪 — 选日期范围时
    spend / gmv_ad / ad_count 全部随窗口变化，与销售/退款同语义。

    场景：VN 本地窗口 09-01~09-30；窗外 ad (08-31 spend=25) + 窗内 ad
    (09-10 spend=15)。若把本地午夜错当 UTC，08-31 会被误纳入。
    """
    with Session(db_engine) as sess:
        shop_pk = _seed_shop(sess, "TEST_SELLER_WAD")
        spu_pk = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_WAD")
        # 窗外 ad：v7 会计入 spend=25，v8 被裁掉
        _seed_ad_dump(
            sess,
            seller="TEST_SELLER_WAD",
            product_id="TEST_ROI_SPU_WAD",
            campaign_id="CAMP_OUTSIDE_WINDOW",
            spend="25",
            orders="0",
            gmv="30",
            day="2026-08-31",
        )
        # 窗内 ad：保留 spend=15、orders=2
        _seed_ad_dump(
            sess,
            seller="TEST_SELLER_WAD",
            product_id="TEST_ROI_SPU_WAD",
            campaign_id="CAMP_INSIDE_WINDOW",
            spend="15",
            orders="2",
            gmv="20",
            day="2026-09-10",
        )
        # 两笔销售：窗内(09-10)与窗外(08-10)各 $20
        _seed_order_line(
            sess,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_ORDER_WAD1",
            status=PAID_ORDER_STATUS,
            line_ext="TEST_LINE_WAD1",
            qty="1",
            unit_price="526600",  # $20
            paid=True,
            order_iso="2026-09-10T08:00:00+00:00",
            paid_iso="2026-09-10T08:00:00+00:00",
        )
        _seed_order_line(
            sess,
            shop_pk=shop_pk,
            spu_pk=spu_pk,
            order_id="TEST_ORDER_WAD2",
            status=PAID_ORDER_STATUS,
            line_ext="TEST_LINE_WAD2",
            qty="1",
            unit_price="526600",
            paid=True,
            order_iso="2026-08-10T08:00:00+00:00",
            paid_iso="2026-08-10T08:00:00+00:00",
        )
        sess.commit()  # handler 用独立连接读,必须真提交(SQLAlchemy 2 上下文不自动 commit)
    h = {"Authorization": f"Bearer {readonly_key}"}
    # 不限窗口:ad spend=25+15=40 (两条都在),sales=40,2 单
    r_all = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_WAD"},
    )
    item_all = r_all.json()["items"][0]
    assert item_all["ad_count"] == 2
    assert item_all["spend"] == cny4_from_usd("40")
    assert item_all["sales"] == cny4_from_usd("40")
    assert item_all["order_count"] == 2
    # 裁剪到 09-01~09-30：销售只 1 单 $20；ad 只留窗内 spend=15 / ad_count=1
    r_crop = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={
            "q": "TEST_ROI_SPU_WAD",
            "shop_pk": shop_pk,
            "profit_basis": "model",
            "w_start": "2026-09-01",
            "w_end": "2026-09-30",
        },
    )
    item_crop = r_crop.json()["items"][0]
    assert item_crop["ad_count"] == 1, item_crop  # v8：窗外 ad 被裁
    assert item_crop["spend"] == cny4_from_usd("15")
    assert item_crop["sales"] == cny4_from_usd("20")
    assert item_crop["order_count"] == 1
    assert "已裁剪" in r_crop.json()["meta"]["window"]["note"]
    assert "ad 同窗口裁剪" in r_crop.json()["meta"]["window"]["note"]


def test_spu_roi_ad_window_single_side_only(api_client, readonly_key, db_engine):
    """v8 §6.4 覆盖：仅传 :ws 或 :we 时 NULL 短路另一侧。

    _SQL_ROI_AD (tts_erp_v2/analytics/spu_roi.py:101) 使用：
      AND (CAST(:ws AS timestamptz) IS NULL OR t.day >= :ws::date)
      AND (CAST(:we AS timestamptz) IS NULL OR t.day <  :we::date)
    仅传 w_start → 仅下界过滤，上界短路 = 不卡上界；仅传 w_end 同理。

    场景：4 条 ad 跨 06-01 / 09-10 / 09-25 / 10-05 四个日期；验证：
    - 仅 w_start=09-01 → 留 09-10+09-25+10-05（10-05 无上界束缚）
    - 仅 w_end=09-30 → 留 06-01+09-10+09-25（10-05 被上界裁）
    - 双边界 w_start=09-01 & w_end=09-30 → 仅 09-10+09-25（边界全开）
    """
    with Session(db_engine) as sess:
        shop_pk = _seed_shop(sess, "TEST_SELLER_WADSS")
        _seed_spu(sess, shop_pk, "TEST_ROI_SPU_WADSS")
        # 4 天 ad：过远过去 / 窗内早 / 窗内晚 / 过远未来
        for day, camp, spend in (
            ("2026-06-01", "CAMP_D1", "10"),
            ("2026-09-10", "CAMP_D2", "20"),
            ("2026-09-25", "CAMP_D3", "30"),
            ("2026-10-05", "CAMP_D4", "40"),
        ):
            _seed_ad_dump(
                sess,
                seller="TEST_SELLER_WADSS",
                product_id="TEST_ROI_SPU_WADSS",
                campaign_id=camp,
                spend=spend,
                orders="0",
                gmv="0",
                day=day,
            )
        sess.commit()
    h = {"Authorization": f"Bearer {readonly_key}"}
    base = {"scope": "all", "profit_basis": "model", "q": "TEST_ROI_SPU_WADSS"}

    # 仅 w_start=09-01：无上界束缚，09-10/09-25/10-05 留下
    r_ws = api_client.get(
        "/v2/analytics/spu-roi", headers=h, params={**base, "w_start": "2026-09-01"}
    )
    item_ws = r_ws.json()["items"][0]
    assert item_ws["ad_count"] == 3, item_ws  # 10+30+40 = 90
    assert item_ws["spend"] == cny4_from_usd("90")

    # 仅 w_end=09-30：无下界束缚，06-01/09-10/09-25 留下（10-05 被上界裁）
    r_we = api_client.get(
        "/v2/analytics/spu-roi", headers=h, params={**base, "w_end": "2026-09-30"}
    )
    item_we = r_we.json()["items"][0]
    assert item_we["ad_count"] == 3, item_we  # 10+20+30 = 60
    assert item_we["spend"] == cny4_from_usd("60")

    # 双边界：09-01~09-30，仅 09-10/09-25
    r_both = api_client.get(
        "/v2/analytics/spu-roi",
        headers=h,
        params={**base, "w_start": "2026-09-01", "w_end": "2026-09-30"},
    )
    item_both = r_both.json()["items"][0]
    assert item_both["ad_count"] == 2, item_both  # 20+30 = 50
    assert item_both["spend"] == cny4_from_usd("50")
