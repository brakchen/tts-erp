"""profitability 公共接口与 focused / include_inactive 选择语义用例（由 tests/api/test_spu_roi_api.py 无损拆分而来）。"""


from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

# 2026-12-13 统计投影下线（逻辑保留待恢复）：event 仅被注释保留的查询计数用例使用，
# 恢复时改回 `from sqlalchemy import event, text`。
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api._spu_roi_seed import (
    _seed,
    _seed_order_line,
    _seed_scenario_a,
    _seed_shop,
    _seed_spu,
)
from tests.api._spu_roi_support import (
    _Q4,
    PAID_ORDER_STATUS,
    m4,
    scenario_a_max_ad_spend_cny,
    scenario_a_net_profit_cny,
)
from tts_erp_v2.analytics.spu_profitability import (
    ExactIdsSelection,
    FocusedSelection,
    ProfitScope,
    RowView,
    read_overview,
)

# 2026-12-13 统计投影下线（逻辑保留待恢复）：以下用例验证的统计投影行为已下线，整体注释保留。
# def test_projection_sample_keeps_selected_spus_when_one_has_no_window_activity(
#     api_client, readonly_key, db_engine
# ):
#     with Session(db_engine) as sess:
#         first_spu = _seed_projection_scenario(sess)
#         shop_pk = sess.execute(
#             text("SELECT shop_pk FROM commerce.products_spu WHERE id = :spu_pk"),
#             {"spu_pk": first_spu},
#         ).scalar_one()
#         second_spu = _seed_spu(sess, shop_pk, "TEST_ROI_SPU_PROJECTION_SECOND")
#         second_order = _seed_order_line(
#             sess,
#             shop_pk=shop_pk,
#             spu_pk=second_spu,
#             order_id="TEST_ORDER_PROJECTION_SECOND",
#             status=PAID_ORDER_STATUS,
#             line_ext="TEST_LINE_PROJECTION_SECOND",
#             qty="1",
#             unit_price="100000",
#             paid=True,
#         )
#         sess.execute(
#             text(
#                 "UPDATE commerce.sales_orders SET order_time = "
#                 "'2026-08-01T08:00:00+00:00' WHERE id = :order_pk"
#             ),
#             {"order_pk": second_order},
#         )
#         _seed_settlement(
#             sess,
#             order_pk=second_order,
#             external_id="TEST_TXN_PROJECTION_SECOND",
#             amount_vnd="100000",
#         )
#         sess.commit()
#
#     headers = {"Authorization": f"Bearer {readonly_key}"}
#     base_params = {
#         "shop_pk": shop_pk,
#         "projection_lookback_days": 90,
#     }
#     query_count = 0
#     auth_query_count = 0
#
#     def count_query(_conn, _cursor, statement, *_args) -> None:
#         nonlocal query_count, auth_query_count
#         query_count += 1
#         if (
#             statement.lstrip().startswith("SELECT 1 FROM commerce.shops s WHERE s.id = ")
#             and "shop_credential" in statement
#             and "shop_app" in statement
#         ):
#             auth_query_count += 1
#
#     event.listen(db_engine, "before_cursor_execute", count_query)
#     try:
#         all_dates = api_client.get(
#             "/v2/analytics/spu-roi", headers=headers, params=base_params
#         ).json()
#     finally:
#         event.remove(db_engine, "before_cursor_execute", count_query)
#     # b8a64dc5 在时区和目录读取各加一条固定授权 SELECT，独立限制以拦住授权 N+1。
#     # 其他所有 SQL 保留原 31 条预算（30 条既有语句 + 一条价格观察表 capability 探测）。
#     assert auth_query_count <= 2, (query_count, auth_query_count)
#     assert query_count - auth_query_count <= 31, (query_count, auth_query_count)
#     narrowed = api_client.get(
#         "/v2/analytics/spu-roi",
#         headers=headers,
#         params={
#             **base_params,
#             "w_start": "2026-09-01",
#             "w_end": "2026-09-30",
#         },
#     ).json()
#
#     # The second SPU still contributes to the selected-scope mature sample, but
#     # its August current facts do not enter September projected final results.
#     for key in (
#         "sample_start",
#         "sample_end",
#         "lookback_days",
#         "basis_order_count",
#         "basis_full_loss_order_count",
#         "completed_full_loss_rate",
#         "delivered_full_loss_rate",
#     ):
#         assert all_dates["meta"]["projection"][key] == narrowed["meta"][
#             "projection"
#         ][key]
#     assert narrowed["totals"]["projection_basis_order_count"] == all_dates[
#         "totals"
#     ]["projection_basis_order_count"]
#     assert narrowed["totals"]["unsettled_order_count"] == all_dates["totals"][
#         "unsettled_order_count"
#     ]
#     assert narrowed["totals"]["projected_net_profit"] != all_dates["totals"][
#         "projected_net_profit"
#     ]


def test_profitability_public_interface_returns_typed_consistent_result(
    db_engine,
):
    with Session(db_engine) as seed_session:
        spu_pk = _seed(seed_session, _seed_scenario_a)
        shop_pk = seed_session.execute(
            text("SELECT shop_pk FROM commerce.products_spu WHERE id = :pk"),
            {"pk": spu_pk},
        ).scalar_one()

    with Session(db_engine) as session:
        result = read_overview(
            session,
            scope=ProfitScope(shop_pk=shop_pk),
            view=RowView(search="TEST_ROI_SPU_A"),
        )
        assert session.execute(text("SHOW transaction_isolation")).scalar_one() == (
            "repeatable read"
        )
        assert session.execute(text("SHOW transaction_read_only")).scalar_one() == "on"

    assert result.total == 1
    assert isinstance(result.items[0].net_profit, Decimal)
    assert result.items[0].net_profit.quantize(_Q4, rounding=ROUND_HALF_UP) == Decimal(
        m4(scenario_a_net_profit_cny())
    )
    assert isinstance(result.totals.net_profit, Decimal)
    assert result.items[0].ad_system_actual_roi == Decimal(5)
    assert result.items[0].ad_system_max_ad_spend.quantize(
        _Q4, rounding=ROUND_HALF_UP
    ) == Decimal(m4(scenario_a_max_ad_spend_cny()))
    assert result.totals.ad_system_breakeven_roi is not None
    assert result.totals.ad_system_remaining_ad_spend_capacity.quantize(
        _Q4, rounding=ROUND_HALF_UP
    ) == Decimal(m4(scenario_a_net_profit_cny()))
    assert result.basis.rubric_version == "v10"
    assert result.basis.display_currency == "CNY"
    assert result.basis.fx.snapshot_id > 0
    assert result.basis.calculated_at.tzinfo is not None


def test_profitability_focused_selection_matches_exact_scope(db_engine) -> None:
    with Session(db_engine) as seed_session:
        spu_pk = _seed(seed_session, _seed_scenario_a)
        row = seed_session.execute(
            text("SELECT shop_pk, spu_id FROM commerce.products_spu WHERE id = :pk"),
            {"pk": spu_pk},
        ).one()
        shop_pk, spu_id = int(row.shop_pk), str(row.spu_id)
        seed_session.execute(
            text(
                "INSERT INTO reporting.focused_spus (shop_pk, spu_id) "
                "VALUES (:shop_pk, :spu_id)"
            ),
            {"shop_pk": shop_pk, "spu_id": spu_id},
        )
        seed_session.commit()

    with Session(db_engine) as session:
        exact = read_overview(
            session,
            scope=ProfitScope(
                shop_pk=shop_pk,
                selection=ExactIdsSelection((spu_id,)),
            ),
            view=RowView(),
        )
    with Session(db_engine) as session:
        focused = read_overview(
            session,
            scope=ProfitScope(shop_pk=shop_pk, selection=FocusedSelection()),
            view=RowView(),
        )

    assert focused.items == exact.items
    assert focused.totals == exact.totals
    assert focused.basis.rubric_version == exact.basis.rubric_version


def test_profitability_empty_focused_selection_never_falls_back(db_engine) -> None:
    """2026-12-18 固定 V2 契约（#14）：空关注清单返回 EmptyFocusedOverview。"""
    from tts_erp_v2.analytics.spu_profitability._types import EmptyFocusedOverview

    with Session(db_engine) as seed_session:
        spu_pk = _seed(seed_session, _seed_scenario_a)
        shop_pk = int(
            seed_session.execute(
                text("SELECT shop_pk FROM commerce.products_spu WHERE id = :pk"),
                {"pk": spu_pk},
            ).scalar_one()
        )

    with Session(db_engine) as session:
        result = read_overview(
            session,
            scope=ProfitScope(shop_pk=shop_pk, selection=FocusedSelection()),
            view=RowView(),
        )

    # 空关注清单不生成商品行，也不回退到整店关注外的大盘。
    assert isinstance(result, EmptyFocusedOverview)
    assert result.shop_pk == shop_pk
    assert result.start_date is None and result.end_date is None


def test_spu_roi_focused_scope_validation(api_client, readonly_key) -> None:
    headers = {"Authorization": f"Bearer {readonly_key}"}
    missing_shop = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={"scope": "focused", "profit_basis": "model"},
    )
    assert missing_shop.status_code == 422
    conflict = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={
            "scope": "focused",
            "profit_basis": "model",
            "shop_pk": 1,
            "spu_ids": "TEST_ROI_SPU_A",
        },
    )
    assert conflict.status_code == 422
    unknown = api_client.get(
        "/v2/analytics/spu-roi",
        headers=headers,
        params={"scope": "unknown", "shop_pk": 1, "profit_basis": "model"},
    )
    assert unknown.status_code == 422


def test_profitability_public_include_inactive_semantics(db_engine) -> None:
    with Session(db_engine) as session:
        shop_pk = _seed_shop(session, "TEST_SELLER_PUBLIC_SCOPE")
        active_pk = _seed_spu(
            session, shop_pk, "TEST_ROI_PUBLIC_ACTIVE", status="ACTIVATE"
        )
        inactive_pk = _seed_spu(
            session, shop_pk, "TEST_ROI_PUBLIC_INACTIVE", status="DEACTIVATE"
        )
        for spu_pk, suffix in ((active_pk, "A"), (inactive_pk, "I")):
            _seed_order_line(
                session,
                shop_pk=shop_pk,
                spu_pk=spu_pk,
                order_id=f"TEST_ORDER_PUBLIC_{suffix}",
                status=PAID_ORDER_STATUS,
                line_ext=f"TEST_LINE_PUBLIC_{suffix}",
                qty="1",
                unit_price="263300",
                paid=True,
            )
        session.commit()

    with Session(db_engine) as session:
        active_only = read_overview(
            session,
            scope=ProfitScope(shop_pk=shop_pk, include_inactive=False),
            view=RowView(),
        )
    assert {row.spu_pk for row in active_only.items} == {active_pk}

    with Session(db_engine) as session:
        including_inactive = read_overview(
            session,
            scope=ProfitScope(shop_pk=shop_pk, include_inactive=True),
            view=RowView(),
        )
    assert {row.spu_pk for row in including_inactive.items} == {
        active_pk,
        inactive_pk,
    }
