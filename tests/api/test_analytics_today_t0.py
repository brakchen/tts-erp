"""Advertising T+0 snapshots, chunk assembly, and collection-run contracts."""


from __future__ import annotations


from tests.api._analytics_t0_chunks import (
    test_assembled_last_chunk_replay_recovers_lost_response as test_assembled_last_chunk_replay_recovers_lost_response,
    test_chunk_conflicts_and_cross_chunk_duplicate_never_apply as test_chunk_conflicts_and_cross_chunk_duplicate_never_apply,
    test_chunk_total_count_mismatch_never_assembles as test_chunk_total_count_mismatch_never_assembles,
    test_chunk_total_count_must_be_declared_consistently_on_every_part as test_chunk_total_count_must_be_declared_consistently_on_every_part,
    test_chunks_assemble_out_of_order_and_replay_parts as test_chunks_assemble_out_of_order_and_replay_parts,
)
from tests.api._analytics_t0_collectors import (
    ThreadPoolExecutor as ThreadPoolExecutor,
    test_mixed_collectors_keep_only_compatible_hourly_fields as test_mixed_collectors_keep_only_compatible_hourly_fields,
    test_simultaneous_installations_share_facts_but_keep_raw_identity as test_simultaneous_installations_share_facts_but_keep_raw_identity,
)
from tests.api._analytics_t0_invariants import (
    CheckConstraint as CheckConstraint,
    date as date,
    test_completed_runs_drive_ad_freshness_without_replay_regression as test_completed_runs_drive_ad_freshness_without_replay_regression,
    test_orm_check_constraints_match_migration as test_orm_check_constraints_match_migration,
    timedelta as timedelta,
)
from tests.api._analytics_t0_leases import (
    _device as _device,
    _lease as _lease,
    test_lease_competition_is_scoped_and_expiry_fences_old_work as test_lease_competition_is_scoped_and_expiry_fences_old_work,
    test_lease_legacy_rollout_and_bad_headers as test_lease_legacy_rollout_and_bad_headers,
)
from tests.api._analytics_t0_runs import (
    test_run_replay_conflict_and_auth_scope as test_run_replay_conflict_and_auth_scope,
    test_run_start_replays_original_body_after_newer_complete as test_run_start_replays_original_body_after_newer_complete,
    test_run_waits_for_selected_snapshot_and_empty_selection_completes as test_run_waits_for_selected_snapshot_and_empty_selection_completes,
    test_second_installation_can_supersede_first_before_completion as test_second_installation_can_supersede_first_before_completion,
)
from tests.api._analytics_t0_snapshots import (
    Decimal as Decimal,
    UTC as UTC,
    datetime as datetime,
    test_ad_daily_source_metadata_comes_from_latest_empty_snapshot as test_ad_daily_source_metadata_comes_from_latest_empty_snapshot,
    test_daily_coverage_excludes_today_and_t1_same_content_advances_source as test_daily_coverage_excludes_today_and_t1_same_content_advances_source,
    test_empty_snapshot_is_a_heartbeat_without_fake_zero_fact as test_empty_snapshot_is_a_heartbeat_without_fake_zero_fact,
    test_legacy_daily_uses_request_id_or_deterministic_id as test_legacy_daily_uses_request_id_or_deterministic_id,
    test_legacy_fact_uses_created_at_for_observation_ordering as test_legacy_fact_uses_created_at_for_observation_ordering,
    test_legacy_stale_chunk_reports_raw_only_without_fake_part_storage as test_legacy_stale_chunk_reports_raw_only_without_fake_part_storage,
    test_snapshot_conflict_old_observation_and_consecutive_hours as test_snapshot_conflict_old_observation_and_consecutive_hours,
    test_today_refresh_fills_product_status_and_source_roi_without_double_counting as test_today_refresh_fills_product_status_and_source_roi_without_double_counting,
    test_today_requires_snapshot_and_validates_day_rows_and_total_count as test_today_requires_snapshot_and_validates_day_rows_and_total_count,
    test_today_superseded_observation_returns_raw_only_for_state as test_today_superseded_observation_returns_raw_only_for_state,
    test_today_writes_ad_daily_and_replay_only_touches_replay_metadata as test_today_writes_ad_daily_and_replay_only_touches_replay_metadata,
)
from tests.api._analytics_t0_support import (
    ADVERTISER as ADVERTISER,
    CAMPAIGN as CAMPAIGN,
    DAY as DAY,
    ENDPOINT as ENDPOINT,
    SELLER as SELLER,
    _cleanup as _cleanup,
    _dump as _dump,
    _one as _one,
    _post as _post,
    _post_run as _post_run,
    _row as _row,
    _run_complete as _run_complete,
    _run_start as _run_start,
    _scalar as _scalar,
    annotations as annotations,
    pytest as pytest,
    pytestmark as pytestmark,
    text as text,
)
