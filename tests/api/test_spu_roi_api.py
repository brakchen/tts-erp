"""TDD 契约测试:GET /v2/analytics/spu-roi(SPU 实际 ROI 看板只读端点)+ /v2/pages/spu-roi。

口径唯一真相 = docs/business/spu-profitability.md v10（汇率必须来自
数据库快照、K1=40 CNY/件、平台佣金基线 0.308）。
本文件锁定:
1. auth:无 key 401 / readonly 200 / admin 200(端点挂 _READONLY_EXACT)
2. 分页 / spu_id 子串搜索 / 默认排序实际 ROI 升序 / sort+order
3. 业务口径:单 SPU 场景(1 有效订单 + 1 已完结退货退款 + 1 已付被取消订单
   的取消退款 case)按 §4.2 公式精确断言 sales/refund_return/net_profit/
   roi_real/roi_breakeven/platform_fee/strict_full_loss_cost/cpa/unit_cost_used;
   取消桶只进信息列不进净额(DEFAULT_K1 + MANUAL 两分支);
   UNPAID 等异常订单的已完结退款按 §4.2 rule 0 防御性进未归属
   (不进 refund_* 桶/行内金额,meta.unattributed_refund_lines +1);
   已移除的 fee_rate 参数不影响自动费率解析
4. 行范围:默认排除无活动 SPU；精确/关注选择保留无活动行
5. totals(跨分页)与行加总一致;meta 字段齐全
6. 页面 GET 200 text/html + 标题 + 静态资源引用 + 设计 token

数据隔离:共享 api conftest 只自动 wipe shops/products_spu/manual_costs/
api_keys;sales_orders/cases/case_lines/ad_raw 需本模块自清(TEST_ 前缀 +
module autouse 前后各 wipe 一次,依赖 api conftest 的 _isolate_state 保证
teardown 顺序:先清子表,再由 conftest 清父表)。
"""


from __future__ import annotations

from tests.api._spu_roi_access_and_math import (
    test_spu_roi_excludes_delivered_unsettled_orders_from_full_loss_exposure,
    test_spu_roi_math_single_spu_default_k1,
    test_spu_roi_projection_with_no_unsettled_orders_matches_current_result,
    test_spu_roi_projects_undelivered_loss_from_terminal_delivery_outcomes,
    test_spu_roi_projects_unsettled_orders_from_independent_samples,
    test_spu_roi_readonly_and_admin_ok,
    test_spu_roi_rejects_invalid_projection_lookback,
    test_spu_roi_requires_auth,
)
from tests.api._spu_roi_edge_cases import (
    _seed_refund_only_breakeven,
    _seed_strict_exclusion_scenario,
    _seed_tracking_event_overseas,
    test_all_shops_rejects_ambiguous_scope_and_accepts_unknown_region,
    test_all_shops_uses_vietnam_days_and_preserves_authorized_scope,
    test_partial_refund_keeps_row_and_global_breakeven_cogs,
    test_spu_roi_all_date_preset_clears_both_bounds,
    test_spu_roi_strict_full_loss_excludes_partial_refund_and_unrefunded_cancel,
    test_spu_roi_without_purchase_price_uses_default,
    test_table_view_exact_idle_search_and_empty_page,
    test_table_view_keeps_global_order_and_enriches_only_requested_page,
    test_table_view_matches_current_overview_without_prediction_or_totals,
)
from tests.api._spu_roi_filters_and_windows import (
    ZoneInfo,
    _context,
    _sql,
    date,
    test_spu_roi_ad_query_pushes_shop_scope_and_index_contract,
    test_spu_roi_ad_window_single_side_only,
    test_spu_roi_date_window_accepts_a_shop_without_a_region_timezone,
    test_spu_roi_date_window_always_uses_vietnam_midnights,
    test_spu_roi_date_window_clips_ad,
    test_spu_roi_default_includes_deactivated_spu_with_sales,
    test_spu_roi_exact_selection_keeps_idle_rows,
    test_spu_roi_listed_only_filters_active_rows,
    test_spu_roi_rejects_conflicting_listing_filters,
    test_spu_roi_retired_include_all_cannot_expand_activity_scope,
    test_spu_roi_status_filters_catalog_and_preserves_totals,
    test_spu_roi_window_params_clip_sales_and_refunds_by_order_time,
    timedelta,
)
from tests.api._spu_roi_full_loss import (
    test_overseas_terminal_cod_cancelled_order_is_strict_full_loss,
    test_paid_cancelled_returned_order_is_strict_full_loss_sample,
    test_paid_non_cancelled_returned_order_is_completed_full_loss_not_risk,
    test_projection_excludes_unpaid_cancelled_returned_order_from_strict_sample,
    test_purchase_cost_totals_include_all_full_loss_once,
)
from tests.api._spu_roi_fx import (
    _fx_meta_of_empty_query,
    test_spu_roi_fails_closed_when_no_fx_snapshot,
    test_spu_roi_meta_uses_live_fx_rates,
    test_spu_roi_rejects_malformed_fx_snapshot_as_unavailable,
)
from tests.api._spu_roi_page import (
    _react_profitability_metrics,
    _react_profitability_source,
    _shared_realtime_source,
    _spu_react_document,
    re,
    test_spu_roi_cost_and_refund_warnings_use_distinct_badges,
    test_spu_roi_dashboard_metrics_are_never_truncated,
    test_spu_roi_drill_summary_excludes_projection_metrics,
    test_spu_roi_drill_summary_matches_actual_dashboard_metrics,
    test_spu_roi_filter_actions_keep_a_stable_mobile_layout,
    test_spu_roi_frontend_only_displays_backend_profitability,
    test_spu_roi_heroui_does_not_mark_loss_rows_with_borders,
    test_spu_roi_heroui_fills_container_width,
    test_spu_roi_hidden_state_overrides_bootstrap_display_utilities,
    test_spu_roi_js_review_fixes_present,
    test_spu_roi_js_shop_switch_listener_before_early_return,
    test_spu_roi_js_targets_dashboard_hooks,
    test_spu_roi_mobile_sticky_product_cells_use_opaque_backgrounds,
    test_spu_roi_page_cache_busts_css_and_js_from_their_own_content,
    test_spu_roi_page_d8_no_column_toggles,
    test_spu_roi_page_header_summary_extended_band,
    test_spu_roi_page_no_old_columns,
    test_spu_roi_page_remembers_filters_and_enhances_date_range,
    test_spu_roi_page_requires_auth,
    test_spu_roi_page_returns_html,
    test_spu_roi_page_shell_contract,
    test_spu_roi_page_sortable_headers_within_endpoint_whitelist,
    test_spu_roi_page_toolbar_shop_and_date_filters,
    test_spu_roi_page_uses_bootstrap_responsive_layout,
    test_spu_roi_pagination_uses_shared_heroui_navigation,
    test_spu_roi_projection_render_tolerates_stale_html_shell,
    test_spu_roi_table_wrap_content_insets_match_toolbar,
    test_spu_roi_zero_net_settlement_with_refund_stays_settled,
)
from tests.api._spu_roi_pagination_and_sort import (
    json,
    test_spu_roi_default_sort_roi_asc_pagination_and_totals,
    test_spu_roi_empty_result_and_meta,
    test_spu_roi_rejects_bad_params,
    test_spu_roi_retired_fee_rate_uses_baseline,
    test_spu_roi_single_spu_row_metrics_align_with_dashboard_totals,
    test_spu_roi_sort_binding_is_declarative_and_delegated,
    test_spu_roi_sort_order_desc_and_search,
    test_spu_roi_totals_roi_real_native_reconciliation,
    test_spu_roi_totals_roi_real_single_row_matches_item,
)
from tests.api._spu_roi_profitability import (
    ExactIdsSelection,
    FocusedSelection,
    ProfitScope,
    RowView,
    read_overview,
    test_profitability_empty_focused_selection_never_falls_back,
    test_profitability_focused_selection_matches_exact_scope,
    test_profitability_public_include_inactive_semantics,
    test_profitability_public_interface_returns_typed_consistent_result,
    test_spu_roi_focused_scope_validation,
)
from tests.api._spu_roi_scenarios import (
    _seed_delivery_aware_projection_scenario,
    _seed_inactive_spu,
    _seed_projection_scenario,
    _seed_spu_b,
    _seed_spu_c,
    _seed_spu_manual,
    _seed_status_mix,
    _seed_terminal_delivery_risk_scenario,
    _seed_unpaid_refund_spu,
    _seed_window_spu,
)
from tests.api._spu_roi_seed import (
    Callable,
    Session,
    _commit_all,
    _fetch_spu_line_id,
    _seed,
    _seed_ad_dump,
    _seed_case,
    _seed_cross_spu_orders,
    _seed_extra_order_line,
    _seed_order_line,
    _seed_scenario_a,
    _seed_settlement,
    _seed_shop,
    _seed_spu,
    authorize_test_shop,
)
from tests.api._spu_roi_support import (
    _PROJECTION_FROZEN_NOW,
    _Q2,
    _Q4,
    DAY,
    FEE_BASELINE,
    FEE_NOTE_V7,
    K1_CNY,
    PAID_ORDER_STATUS,
    ROUND_HALF_UP,
    RUBRIC_VERSION,
    USD_CNY,
    USD_VND,
    UTC,
    Decimal,
    Q,
    _freeze_projection_clock,
    _FrozenDateTime,
    _wipe,
    _wipe_spu_roi_rows,
    cny4_from_usd,
    datetime,
    m2,
    m4,
    profitability_snapshot,
    pytest,
    scenario_a_max_ad_spend_cny,
    scenario_a_net_profit_cny,
    scenario_a_net_revenue_cny,
    text,
)
from tests.api._spu_roi_totals import (
    _seed_cod_and_unpaid_cancelled,
    _seed_refund_on_shared_order_y_line,
    test_spu_roi_ignores_retained_miaoshou_purchase_price,
    test_spu_roi_manual_cost_source,
    test_spu_roi_refund_order_count_attributed_to_own_line,
    test_spu_roi_totals_cross_spu_dedup_and_gmv_split,
    test_spu_roi_totals_order_status_scope_cod_shop,
    test_spu_roi_unpaid_order_refund_defensive_unattributed,
)

__all__ = [
    "DAY",
    "FEE_BASELINE",
    "FEE_NOTE_V7",
    "K1_CNY",
    "PAID_ORDER_STATUS",
    "ROUND_HALF_UP",
    "RUBRIC_VERSION",
    "USD_CNY",
    "USD_VND",
    "UTC",
    "_PROJECTION_FROZEN_NOW",
    "_Q2",
    "_Q4",
    "Callable",
    "Decimal",
    "ExactIdsSelection",
    "FocusedSelection",
    "ProfitScope",
    "Q",
    "RowView",
    "Session",
    "ZoneInfo",
    "_FrozenDateTime",
    "_commit_all",
    "_context",
    "_fetch_spu_line_id",
    "_freeze_projection_clock",
    "_fx_meta_of_empty_query",
    "_react_profitability_metrics",
    "_react_profitability_source",
    "_seed",
    "_seed_ad_dump",
    "_seed_case",
    "_seed_cod_and_unpaid_cancelled",
    "_seed_cross_spu_orders",
    "_seed_delivery_aware_projection_scenario",
    "_seed_extra_order_line",
    "_seed_inactive_spu",
    "_seed_order_line",
    "_seed_projection_scenario",
    "_seed_refund_on_shared_order_y_line",
    "_seed_refund_only_breakeven",
    "_seed_scenario_a",
    "_seed_settlement",
    "_seed_shop",
    "_seed_spu",
    "_seed_spu_b",
    "_seed_spu_c",
    "_seed_spu_manual",
    "_seed_status_mix",
    "_seed_strict_exclusion_scenario",
    "_seed_terminal_delivery_risk_scenario",
    "_seed_tracking_event_overseas",
    "_seed_unpaid_refund_spu",
    "_seed_window_spu",
    "_shared_realtime_source",
    "_spu_react_document",
    "_sql",
    "_wipe",
    "_wipe_spu_roi_rows",
    "authorize_test_shop",
    "cny4_from_usd",
    "date",
    "datetime",
    "json",
    "m2",
    "m4",
    "profitability_snapshot",
    "pytest",
    "re",
    "read_overview",
    "scenario_a_max_ad_spend_cny",
    "scenario_a_net_profit_cny",
    "scenario_a_net_revenue_cny",
    "test_all_shops_rejects_ambiguous_scope_and_accepts_unknown_region",
    "test_all_shops_uses_vietnam_days_and_preserves_authorized_scope",
    "test_overseas_terminal_cod_cancelled_order_is_strict_full_loss",
    "test_paid_cancelled_returned_order_is_strict_full_loss_sample",
    "test_paid_non_cancelled_returned_order_is_completed_full_loss_not_risk",
    "test_partial_refund_keeps_row_and_global_breakeven_cogs",
    "test_profitability_empty_focused_selection_never_falls_back",
    "test_profitability_focused_selection_matches_exact_scope",
    "test_profitability_public_include_inactive_semantics",
    "test_profitability_public_interface_returns_typed_consistent_result",
    "test_projection_excludes_unpaid_cancelled_returned_order_from_strict_sample",
    "test_purchase_cost_totals_include_all_full_loss_once",
    "test_spu_roi_ad_query_pushes_shop_scope_and_index_contract",
    "test_spu_roi_ad_window_single_side_only",
    "test_spu_roi_all_date_preset_clears_both_bounds",
    "test_spu_roi_cost_and_refund_warnings_use_distinct_badges",
    "test_spu_roi_dashboard_metrics_are_never_truncated",
    "test_spu_roi_date_window_accepts_a_shop_without_a_region_timezone",
    "test_spu_roi_date_window_always_uses_vietnam_midnights",
    "test_spu_roi_date_window_clips_ad",
    "test_spu_roi_default_includes_deactivated_spu_with_sales",
    "test_spu_roi_default_sort_roi_asc_pagination_and_totals",
    "test_spu_roi_drill_summary_excludes_projection_metrics",
    "test_spu_roi_drill_summary_matches_actual_dashboard_metrics",
    "test_spu_roi_empty_result_and_meta",
    "test_spu_roi_exact_selection_keeps_idle_rows",
    "test_spu_roi_excludes_delivered_unsettled_orders_from_full_loss_exposure",
    "test_spu_roi_fails_closed_when_no_fx_snapshot",
    "test_spu_roi_filter_actions_keep_a_stable_mobile_layout",
    "test_spu_roi_focused_scope_validation",
    "test_spu_roi_frontend_only_displays_backend_profitability",
    "test_spu_roi_heroui_does_not_mark_loss_rows_with_borders",
    "test_spu_roi_heroui_fills_container_width",
    "test_spu_roi_hidden_state_overrides_bootstrap_display_utilities",
    "test_spu_roi_ignores_retained_miaoshou_purchase_price",
    "test_spu_roi_js_review_fixes_present",
    "test_spu_roi_js_shop_switch_listener_before_early_return",
    "test_spu_roi_js_targets_dashboard_hooks",
    "test_spu_roi_listed_only_filters_active_rows",
    "test_spu_roi_manual_cost_source",
    "test_spu_roi_math_single_spu_default_k1",
    "test_spu_roi_meta_uses_live_fx_rates",
    "test_spu_roi_mobile_sticky_product_cells_use_opaque_backgrounds",
    "test_spu_roi_page_cache_busts_css_and_js_from_their_own_content",
    "test_spu_roi_page_d8_no_column_toggles",
    "test_spu_roi_page_header_summary_extended_band",
    "test_spu_roi_page_no_old_columns",
    "test_spu_roi_page_remembers_filters_and_enhances_date_range",
    "test_spu_roi_page_requires_auth",
    "test_spu_roi_page_returns_html",
    "test_spu_roi_page_shell_contract",
    "test_spu_roi_page_sortable_headers_within_endpoint_whitelist",
    "test_spu_roi_page_toolbar_shop_and_date_filters",
    "test_spu_roi_page_uses_bootstrap_responsive_layout",
    "test_spu_roi_pagination_uses_shared_heroui_navigation",
    "test_spu_roi_projection_render_tolerates_stale_html_shell",
    "test_spu_roi_projection_with_no_unsettled_orders_matches_current_result",
    "test_spu_roi_projects_undelivered_loss_from_terminal_delivery_outcomes",
    "test_spu_roi_projects_unsettled_orders_from_independent_samples",
    "test_spu_roi_readonly_and_admin_ok",
    "test_spu_roi_refund_order_count_attributed_to_own_line",
    "test_spu_roi_rejects_bad_params",
    "test_spu_roi_rejects_conflicting_listing_filters",
    "test_spu_roi_rejects_invalid_projection_lookback",
    "test_spu_roi_rejects_malformed_fx_snapshot_as_unavailable",
    "test_spu_roi_requires_auth",
    "test_spu_roi_retired_fee_rate_uses_baseline",
    "test_spu_roi_retired_include_all_cannot_expand_activity_scope",
    "test_spu_roi_single_spu_row_metrics_align_with_dashboard_totals",
    "test_spu_roi_sort_binding_is_declarative_and_delegated",
    "test_spu_roi_sort_order_desc_and_search",
    "test_spu_roi_status_filters_catalog_and_preserves_totals",
    "test_spu_roi_strict_full_loss_excludes_partial_refund_and_unrefunded_cancel",
    "test_spu_roi_table_wrap_content_insets_match_toolbar",
    "test_spu_roi_totals_cross_spu_dedup_and_gmv_split",
    "test_spu_roi_totals_order_status_scope_cod_shop",
    "test_spu_roi_totals_roi_real_native_reconciliation",
    "test_spu_roi_totals_roi_real_single_row_matches_item",
    "test_spu_roi_unpaid_order_refund_defensive_unattributed",
    "test_spu_roi_window_params_clip_sales_and_refunds_by_order_time",
    "test_spu_roi_without_purchase_price_uses_default",
    "test_spu_roi_zero_net_settlement_with_refund_stays_settled",
    "test_table_view_exact_idle_search_and_empty_page",
    "test_table_view_keeps_global_order_and_enriches_only_requested_page",
    "test_table_view_matches_current_overview_without_prediction_or_totals",
    "text",
    "timedelta",
]


pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


FX_SEED_TS = "2099-09-06T00:00:00+00:00"


FX_SEED_VND = "26330"


FX_SEED_CNY = str(USD_CNY)  # CNY per USD；反向 cny_usd → .4f 0.1477


def _seed_fx(db_engine) -> None:
    with db_engine.begin() as conn:
        # pi-lens-ignore: python-sql-injection — literal insert, bound params
        sid = conn.execute(
            text(
                "INSERT INTO fx.exchange_rate_snapshots "
                "(base_code, upstream_last_update, next_update_at, fetched_at, rates_count) "
                "VALUES ('USD', :ts, :ts2, now(), 3) RETURNING id"
            ),
            {"ts": FX_SEED_TS, "ts2": "2099-09-07T00:00:00+00:00"},
        ).scalar()
        for code, rate in [("USD", "1"), ("VND", FX_SEED_VND), ("CNY", FX_SEED_CNY)]:
            # pi-lens-ignore: python-sql-injection — literal insert, bound params
            conn.execute(
                text(
                    "INSERT INTO fx.exchange_rates "
                    "(snapshot_id, base_code, target_code, rate) "
                    "VALUES (:sid, 'USD', :c, :r)"
                ),
                {"sid": sid, "c": code, "r": rate},
            )


def _del_fx(db_engine) -> None:
    with db_engine.begin() as conn:
        # pi-lens-ignore: python-sql-injection — literal delete, bound param
        conn.execute(
            text(
                "DELETE FROM fx.exchange_rate_snapshots "
                "WHERE base_code = 'USD' AND upstream_last_update = :ts"
            ),
            {"ts": FX_SEED_TS},
        )


@pytest.fixture(autouse=True)
def _fx_online_consts(db_engine, _isolate_state):
    """ROI 换算走在线 fx 缓存:注入匹配常量快照;teardown 先于 _wipe 移除。"""
    _seed_fx(db_engine)
    yield
    _del_fx(db_engine)
