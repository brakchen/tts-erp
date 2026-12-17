"""驾驶舱读侧：店铺日级预聚合（``analytics.bi_shop_daily``）契约测试。

覆盖：
* 覆盖完整且快照新鲜时，series / shops / previous 读指标表，totals / top_spus 仍由
  利润引擎现算；
* 单店口径下预聚合值与现算路径逐字段一致；
* 单店和全店的现算及预聚合均按越南日界，``timezone_source`` 为 ``vietnam``；
* 窗口覆盖不全、快照过旧、开关关闭时整窗回退现算，不做混合；
* 零填充行不会把没有业务的店铺带进 shops，也不会把「不传日期」的有效区间撑大。
"""


from __future__ import annotations


from tests.analytics._cockpit_preagg_shared import (
    DAY_A as DAY_A,
    DAY_B as DAY_B,
    Decimal as Decimal,
    EARLY_AT as EARLY_AT,
    Engine as Engine,
    FROZEN_NOW as FROZEN_NOW,
    IDLE_SELLER as IDLE_SELLER,
    LATE_AT as LATE_AT,
    MORNING_AT as MORNING_AT,
    SELLER as SELLER,
    Session as Session,
    UTC as UTC,
    _ROI_KEYS as _ROI_KEYS,
    _assert_facts_match as _assert_facts_match,
    _assert_same_ratio as _assert_same_ratio,
    _authorized_shop_pks as _authorized_shop_pks,
    _cleanup as _cleanup,
    _delete_fx as _delete_fx,
    _ensure_preagg_migration as _ensure_preagg_migration,
    _expected_roi as _expected_roi,
    _freeze as _freeze,
    _payload as _payload,
    _run_job as _run_job,
    _seed_fx as _seed_fx,
    _seed_order_at as _seed_order_at,
    _seed_shop as _seed_shop,
    _seed_spu as _seed_spu,
    _snapshot as _snapshot,
    _stored_day as _stored_day,
    _stored_shop_day as _stored_shop_day,
    annotations as annotations,
    bi_preagg as bi_preagg,
    cockpit_mod as cockpit_mod,
    consistent_read_snapshot as consistent_read_snapshot,
    date as date,
    datetime as datetime,
    env as env,
    pytest as pytest,
    pytestmark as pytestmark,
    text as text,
)
from tests.analytics._cockpit_preagg_shop import (
    _seed_ad as _seed_ad,
    _seed_single_order as _seed_single_order,
    test_all_shops_preagg_and_engine_share_the_vietnam_day as test_all_shops_preagg_and_engine_share_the_vietnam_day,
    test_all_shops_roi_sums_the_components_across_shops as test_all_shops_roi_sums_the_components_across_shops,
    test_kill_switch_forces_the_engine_path as test_kill_switch_forces_the_engine_path,
    test_preagg_recent_days_advance_at_vietnam_midnight as test_preagg_recent_days_advance_at_vietnam_midnight,
    test_preagg_series_roi_and_net_profit_come_from_the_same_metric_rows as test_preagg_series_roi_and_net_profit_come_from_the_same_metric_rows,
    test_preagg_serves_facts_and_matches_the_engine_path as test_preagg_serves_facts_and_matches_the_engine_path,
    test_stale_snapshot_falls_back_to_the_engine as test_stale_snapshot_falls_back_to_the_engine,
    test_totals_and_top_spus_match_the_engine_path as test_totals_and_top_spus_match_the_engine_path,
    test_uncovered_window_falls_back_to_the_engine as test_uncovered_window_falls_back_to_the_engine,
    test_zero_filled_rows_do_not_widen_the_open_window_or_list_idle_shops as test_zero_filled_rows_do_not_widen_the_open_window_or_list_idle_shops,
    timedelta as timedelta,
)
from tests.analytics._cockpit_preagg_spu import (
    _seed_undated_paid_order as _seed_undated_paid_order,
    test_all_shops_preagg_totals_equal_the_sum_of_per_shop_engine_totals as test_all_shops_preagg_totals_equal_the_sum_of_per_shop_engine_totals,
    test_bounded_window_keeps_the_preagg_path_with_an_undated_paid_order as test_bounded_window_keeps_the_preagg_path_with_an_undated_paid_order,
    test_spu_preagg_falls_back_when_the_scope_table_has_a_hole as test_spu_preagg_falls_back_when_the_scope_table_has_a_hole,
    test_spu_preagg_falls_back_when_the_scope_version_is_out_of_date as test_spu_preagg_falls_back_when_the_scope_version_is_out_of_date,
    test_spu_preagg_falls_back_when_the_snapshot_is_too_old as test_spu_preagg_falls_back_when_the_snapshot_is_too_old,
    test_spu_preagg_totals_label_follows_the_totals_source as test_spu_preagg_totals_label_follows_the_totals_source,
    test_unbounded_window_falls_back_when_a_paid_order_has_no_day as test_unbounded_window_falls_back_when_a_paid_order_has_no_day,
)
