"""Contract tests for ``GET /v2/bi/cockpit`` and the cockpit page route.

The cockpit deliberately owns no new financial formula: window totals come from
the SPU profitability engine and the daily series reuses the same paid-order
and product-level ad facts. These tests pin that reconciliation, the shop /
all-shops timezone split, and the request validation.
"""


from __future__ import annotations


from tests.api._cockpit_business_history import (
    test_business_history_matches_live_and_skips_historical_valuation as test_business_history_matches_live_and_skips_historical_valuation,
    test_business_history_round_trip_preserves_forecast_and_nulls as test_business_history_round_trip_preserves_forecast_and_nulls,
)
from tests.api._cockpit_comparison import (
    test_comparison_custom_range_uses_the_explicit_window as test_comparison_custom_range_uses_the_explicit_window,
    test_comparison_http_reconciles_ads_sales_costs_and_missing_data as test_comparison_http_reconciles_ads_sales_costs_and_missing_data,
    test_comparison_missing_model_never_falls_back_to_mature_samples as test_comparison_missing_model_never_falls_back_to_mature_samples,
    test_comparison_prices_variants_by_parent_and_defaults_missing_price as test_comparison_prices_variants_by_parent_and_defaults_missing_price,
)
from tests.api._cockpit_contract import (
    _bootstrap as _bootstrap,
    contextmanager as contextmanager,
    test_cockpit_accepts_open_and_long_windows as test_cockpit_accepts_open_and_long_windows,
    test_cockpit_all_shops_uses_the_engine_vietnam_window as test_cockpit_all_shops_uses_the_engine_vietnam_window,
    test_cockpit_daily_net_profit_includes_full_loss_cancellation as test_cockpit_daily_net_profit_includes_full_loss_cancellation,
    test_cockpit_daily_roi_is_null_on_a_day_without_facts as test_cockpit_daily_roi_is_null_on_a_day_without_facts,
    test_cockpit_daily_roi_matches_the_window_totals_and_the_spu_roi_endpoint as test_cockpit_daily_roi_matches_the_window_totals_and_the_spu_roi_endpoint,
    test_cockpit_page_renders_through_the_react_renderer as test_cockpit_page_renders_through_the_react_renderer,
    test_cockpit_profit_basis_matches_comparison_with_cancelled_loss_and_ads as test_cockpit_profit_basis_matches_comparison_with_cancelled_loss_and_ads,
    test_cockpit_reconciles_totals_series_and_previous_window as test_cockpit_reconciles_totals_series_and_previous_window,
    test_cockpit_totals_match_spu_roi_default_for_a_deactivated_spu as test_cockpit_totals_match_spu_roi_default_for_a_deactivated_spu,
    test_cockpit_without_dates_covers_full_history as test_cockpit_without_dates_covers_full_history,
)
from tests.api._cockpit_shared import (
    ChannelAccount as ChannelAccount,
    Decimal as Decimal,
    FX_TS as FX_TS,
    ProfitScope as ProfitScope,
    Q2 as Q2,
    Q4 as Q4,
    ROI_FIELDS as ROI_FIELDS,
    ROUND_HALF_UP as ROUND_HALF_UP,
    RowView as RowView,
    SELLER as SELLER,
    SPU_ID as SPU_ID,
    Session as Session,
    USD_CNY as USD_CNY,
    USD_VND as USD_VND,
    UTC as UTC,
    VND_PER_CNY as VND_PER_CNY,
    _engine_daily_roi as _engine_daily_roi,
    _engine_window_roi as _engine_window_roi,
    _roi_wire as _roi_wire,
    _seed_ad as _seed_ad,
    _seed_cancelled_full_loss as _seed_cancelled_full_loss,
    _seed_fx as _seed_fx,
    _seed_order as _seed_order,
    _seed_shop as _seed_shop,
    _seed_spu as _seed_spu,
    _wipe as _wipe,
    _wipe_cockpit_rows as _wipe_cockpit_rows,
    annotations as annotations,
    authorize_test_shop as authorize_test_shop,
    consistent_read_snapshot as consistent_read_snapshot,
    date as date,
    datetime as datetime,
    m2 as m2,
    money as money,
    pytest as pytest,
    pytestmark as pytestmark,
    read_daily_roi_in_snapshot as read_daily_roi_in_snapshot,
    read_overview_in_snapshot as read_overview_in_snapshot,
    same_number as same_number,
    same_ratio as same_ratio,
    seeded as seeded,
    text as text,
)
