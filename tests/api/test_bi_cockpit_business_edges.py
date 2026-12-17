"""Adversarial ledgers for scope, fallback, FX and the page's live profit basis.

All amounts are independently worked literals. Corrupting owned test snapshots
is intentional: a fallback must discard their amounts, not just change a label.
"""


from __future__ import annotations


from tests.api._cockpit_edges_fx import (
    UTC as UTC,
    _seed_estimate as _seed_estimate,
    test_ad_campaigns_endpoints_have_exact_spend_and_profit as test_ad_campaigns_endpoints_have_exact_spend_and_profit,
    test_bad_latest_fx_snapshot_returns_explicit_503_even_with_valid_cached_metrics as test_bad_latest_fx_snapshot_returns_explicit_503_even_with_valid_cached_metrics,
    test_fx_change_preserves_stored_daily_components_and_revalues_window_totals as test_fx_change_preserves_stored_daily_components_and_revalues_window_totals,
    test_no_usd_snapshot_returns_the_fx_error_instead_of_zero_totals as test_no_usd_snapshot_returns_the_fx_error_instead_of_zero_totals,
    test_vn_and_gb_on_dst_transition_share_vietnam_midnight_in_all_source_combinations as test_vn_and_gb_on_dst_transition_share_vietnam_midnight_in_all_source_combinations,
)
from tests.api._cockpit_edges_scope import (
    ProfitScope as ProfitScope,
    consistent_read_snapshot as consistent_read_snapshot,
    read_daily_profit_and_roi_in_snapshot as read_daily_profit_and_roi_in_snapshot,
    read_shop_daily_scope_counts_in_snapshot as read_shop_daily_scope_counts_in_snapshot,
    read_spu_daily_facts_in_snapshot as read_spu_daily_facts_in_snapshot,
    seeds as seeds,
    test_bad_preagg_discards_poisoned_amounts_for_the_whole_window as test_bad_preagg_discards_poisoned_amounts_for_the_whole_window,
    test_empty_unbounded_scope_has_no_invented_range_or_previous_period as test_empty_unbounded_scope_has_no_invented_range_or_previous_period,
    test_multiday_roi_uses_window_components_not_daily_average as test_multiday_roi_uses_window_components_not_daily_average,
    test_only_undated_orders_keep_totals_and_have_an_empty_trend as test_only_undated_orders_keep_totals_and_have_an_empty_trend,
    test_open_windows_have_exact_financials_without_inventing_previous_periods as test_open_windows_have_exact_financials_without_inventing_previous_periods,
    test_public_daily_readers_exclude_undated_facts_before_sorting as test_public_daily_readers_exclude_undated_facts_before_sorting,
    test_revoked_shop_with_same_product_id_cannot_pollute_any_response_section as test_revoked_shop_with_same_product_id_cannot_pollute_any_response_section,
    test_undated_paid_order_survives_unbounded_totals_without_an_invented_trend_day as test_undated_paid_order_survives_unbounded_totals_without_an_invented_trend_day,
)
from tests.api._cockpit_edges_shared import (
    Any as Any,
    DAY as DAY,
    Engine as Engine,
    Iterator as Iterator,
    NEXT as NEXT,
    PREVIOUS as PREVIOUS,
    Session as Session,
    _assert_two_days as _assert_two_days,
    _fx as _fx,
    _job as _job,
    _read as _read,
    _response as _response,
    _seed_two_days as _seed_two_days,
    _unavailable_forecast as _unavailable_forecast,
    annotations as annotations,
    bi_preagg as bi_preagg,
    book as book,
    date as date,
    datetime as datetime,
    fx_ids as fx_ids,
    ledger as ledger,
    profit_basis as profit_basis,
    pytest as pytest,
    pytestmark as pytestmark,
    source as source,
    text as text,
)
