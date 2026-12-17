"""Coverage-lift tests for ``tts_erp_v2.sync_worker.scheduler``.

Complements ``test_scheduler_system_jobs.py`` (miaoshou + token.refresh) and ``test_scheduler_token_refresh.py``
(token.refresh durability). Here we focus on:

* The :data:`JOBS` registry is complete and the intervals match the
  legacy ``sync_cron.py`` cadence.
* :func:`build_scheduler` registers every job with the right trigger,
  jitter, max_instances=1, and coalesce=True.
* :func:`_make_executor` starts a short-lived ``sync_worker.main run``
  child for both TikTok and system jobs. The child exits so the kernel
  reclaims the tick heap. ``_run_tiktok_job`` / ``_run_system_job`` stay
  the in-process implementation used by that child and by manual runs.
* :func:`_enumerate_tiktok_shops` only returns credentials that own a
  commerce.shops row (EXISTS filter) and skips MOCK_*/TEST_* prefixes; it
  tolerates DB errors.
* :func:`_record_failed_tick` writes a sentinel ``SyncJob`` row.
* :func:`_run_tiktok_job` retry loop, no-shop early return, and the
  shop fan-out.

Why a separate file
-------------------
The existing scheduler tests cluster around one feature (miaoshou /
token.refresh). This file is a horizontal sweep meant to lift coverage
on every branch that wasn't already exercised.
"""


from __future__ import annotations

from tests.sync_worker._scheduler_registry import (
    EXPECTED_JOB_INTERVALS,
    JOBS,
    JobSpec,
    MagicMock,
    _make_executor,
    _make_history_factory,
    _overdue_first_runs,
    build_scheduler,
    child_process,
    pytest,
    scheduler,
    subprocess,
    test_build_scheduler_interval_trigger_uses_spec_seconds,
    test_build_scheduler_limits_child_concurrency_by_category,
    test_build_scheduler_marks_jobs_singleton_and_coalesce,
    test_build_scheduler_passes_catchup_next_run_time,
    test_build_scheduler_registers_every_job,
    test_build_scheduler_uses_default_session_factory_when_none,
    test_build_scheduler_uses_utc_timezone,
    test_jobs_registry_excludes_retired_purchase_price_clean,
    test_jobs_registry_has_expected_count,
    test_jobs_registry_includes_miaoshou_packages,
    test_jobs_registry_intervals,
    test_jobs_registry_tiktok_jobs_default_to_is_tiktok_true,
    test_legacy_threshold_alert_job_stays_unregistered,
    test_make_executor_for_system_starts_one_shot_child,
    test_make_executor_for_tiktok_starts_one_shot_child,
    test_overdue_first_runs_fires_job_that_never_succeeded,
    test_overdue_first_runs_fires_soon_after_long_outage,
    test_overdue_first_runs_never_run_job_respects_short_interval_spread,
    test_overdue_first_runs_skips_jobs_still_within_cadence,
    test_overdue_first_runs_tolerates_unavailable_history,
)
from tests.sync_worker._scheduler_shops_and_jobs import (
    ChannelAccount,
    Credentials,
    OperationalError,
    _cleanup_credentials,
    _enumerate_tiktok_shops,
    _factory,
    _record_failed_tick,
    _run_system_job,
    _run_tiktok_job,
    _seed_credentials_for_enum,
    execution,
    get_engine,
    test_enumerate_tiktok_shops_filters_mocks_and_returns_sorted,
    test_enumerate_tiktok_shops_returns_empty_on_db_error,
    test_enumerate_tiktok_shops_skips_prefix_and_orphan_credentials,
    test_record_failed_tick_writes_a_failed_row,
    test_run_system_job_propagates_commit_error,
    test_run_system_job_skips_registry_when_needs_token_registry_false,
    test_run_system_job_swallows_rollback_error,
    test_run_tiktok_job_retries_once_then_gives_up,
    test_run_tiktok_job_runs_per_shop_and_closes_session,
    test_run_tiktok_job_skips_when_no_shops,
    test_run_tiktok_job_waits_one_minute_only_on_rate_limit,
    text,
)

__all__ = [
    "EXPECTED_JOB_INTERVALS",
    "JOBS",
    "ChannelAccount",
    "Credentials",
    "JobSpec",
    "MagicMock",
    "OperationalError",
    "_cleanup_credentials",
    "_enumerate_tiktok_shops",
    "_factory",
    "_make_executor",
    "_make_history_factory",
    "_overdue_first_runs",
    "_record_failed_tick",
    "_run_system_job",
    "_run_tiktok_job",
    "_seed_credentials_for_enum",
    "build_scheduler",
    "child_process",
    "execution",
    "get_engine",
    "pytest",
    "scheduler",
    "subprocess",
    "test_build_scheduler_interval_trigger_uses_spec_seconds",
    "test_build_scheduler_limits_child_concurrency_by_category",
    "test_build_scheduler_marks_jobs_singleton_and_coalesce",
    "test_build_scheduler_passes_catchup_next_run_time",
    "test_build_scheduler_registers_every_job",
    "test_build_scheduler_uses_default_session_factory_when_none",
    "test_build_scheduler_uses_utc_timezone",
    "test_enumerate_tiktok_shops_filters_mocks_and_returns_sorted",
    "test_enumerate_tiktok_shops_returns_empty_on_db_error",
    "test_enumerate_tiktok_shops_skips_prefix_and_orphan_credentials",
    "test_jobs_registry_excludes_retired_purchase_price_clean",
    "test_jobs_registry_has_expected_count",
    "test_jobs_registry_includes_miaoshou_packages",
    "test_jobs_registry_intervals",
    "test_jobs_registry_tiktok_jobs_default_to_is_tiktok_true",
    "test_legacy_threshold_alert_job_stays_unregistered",
    "test_make_executor_for_system_starts_one_shot_child",
    "test_make_executor_for_tiktok_starts_one_shot_child",
    "test_overdue_first_runs_fires_job_that_never_succeeded",
    "test_overdue_first_runs_fires_soon_after_long_outage",
    "test_overdue_first_runs_never_run_job_respects_short_interval_spread",
    "test_overdue_first_runs_skips_jobs_still_within_cadence",
    "test_overdue_first_runs_tolerates_unavailable_history",
    "test_record_failed_tick_writes_a_failed_row",
    "test_run_system_job_propagates_commit_error",
    "test_run_system_job_skips_registry_when_needs_token_registry_false",
    "test_run_system_job_swallows_rollback_error",
    "test_run_tiktok_job_retries_once_then_gives_up",
    "test_run_tiktok_job_runs_per_shop_and_closes_session",
    "test_run_tiktok_job_skips_when_no_shops",
    "test_run_tiktok_job_waits_one_minute_only_on_rate_limit",
    "text",
]


pytestmark = [pytest.mark.domain_sync]
