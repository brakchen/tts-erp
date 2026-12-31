"""Single job-definition registry, independent of scheduler and database setup.

Keep job order, cadence, entrypoints and per-job behaviour here. Consumers such
as the CLI, API and watchdog read this table; importing it must not load job
implementations.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from tts_erp_v2.sync_worker import job_policies
from tts_erp_v2.sync_worker.run_status import RunStatus


class Schedule(StrEnum):
    """Trigger shape build_scheduler arms for a job."""

    # IntervalTrigger from interval_seconds, plus startup catch-up staggering.
    INTERVAL = "interval"
    # CronTrigger every five minutes on the Vietnam reporting clock; the job's
    # own tick_gate decides whether the slot actually needs work.
    FORECAST_SLOT = "forecast_slot"
    # CronTrigger inside the Beijing business window, checked immediately on
    # every start, gated by the job's own tick_gate.
    DAILY_WINDOW = "daily_window"


@dataclass(frozen=True)
class JobSpec:
    """One job's identity, entrypoint, scheduling cadence and behaviour.

    TikTok jobs expose ``run(session, *, proxy_call, shop_id, ...)`` and own
    their page-size defaults (see docs/reference/tiktok-open-api-pagination.md).
    System jobs receive a session through ``entrypoint``; token.refresh also
    receives the real token refresher registry. Business modules own their
    transactions; this declaration never creates sessions or imports them.

    The trailing fields absorb the per-job rules that used to be written as job
    name comparisons at each call site:
    * ``pool`` — named thread pool; None means the tiktok pool for shop jobs and
      the system pool otherwise.
    * ``schedule`` — APScheduler trigger shape (see ``Schedule``).
    * ``tick_gate`` — the job's own clock gate; None means every tick may run.
    * ``submit_forecast_tick`` — submit() freezes the gate's instant as the
      forecast tick.
    * ``pacing_gate`` — the queue run installs the pacing gate before shops.
    * ``classify_result`` — verdict for the dict the job returned.
    * ``map_exception`` — job-specific exception ruling; None defers to the
      shared retryable/deterministic rule.
    * ``outcome_uncertain`` — a raised error may still have reached the
      upstream, so the run is neither retried nor reported as a clean failure.
    """

    job_name: str
    module_path: str
    interval_seconds: int
    is_tiktok: bool = True
    entrypoint: str = "run"
    needs_token_registry: bool = False
    queued: bool = False
    pool: str | None = None
    schedule: Schedule = Schedule.INTERVAL
    tick_gate: Callable[[Any, datetime], job_policies.TickGate] | None = None
    submit_forecast_tick: bool = False
    pacing_gate: bool = False
    classify_result: Callable[[object], RunStatus] | None = None
    map_exception: Callable[[BaseException], RunStatus | None] | None = None
    outcome_uncertain: bool = False


JOBS: dict[str, JobSpec] = {
    "tiktok.orders": JobSpec(
        job_name="tiktok.orders",
        queued=True,
        module_path="tts_erp_v2.jobs.tiktok.orders",
        interval_seconds=600,  # 10 min — orders change all day
    ),
    "tiktok.order_detail": JobSpec(
        job_name="tiktok.order_detail",
        queued=True,
        module_path="tts_erp_v2.jobs.tiktok.order_detail",
        interval_seconds=1800,  # 30 min — gap-filler
    ),
    "tiktok.products": JobSpec(
        job_name="tiktok.products",
        queued=True,
        module_path="tts_erp_v2.jobs.tiktok.products",
        # 6h→10min since 2026-09-05: refresh per-SPU product details and images.
        interval_seconds=600,
    ),
    "tiktok.logistics": JobSpec(
        job_name="tiktok.logistics",
        queued=True,
        module_path="tts_erp_v2.jobs.tiktok.logistics",
        interval_seconds=600,
        # Only this job consumes the logisticsV2 pacing cooldown.
        pacing_gate=True,
    ),
    "tiktok.after_sales": JobSpec(
        job_name="tiktok.after_sales",
        queued=True,
        module_path="tts_erp_v2.jobs.tiktok.after_sales",
        interval_seconds=900,
    ),
    "tiktok.finance": JobSpec(
        job_name="tiktok.finance",
        queued=True,
        module_path="tts_erp_v2.jobs.tiktok.finance",
        interval_seconds=3600,
    ),
    # A raised token-refresh error may already have reached TikTok, so the run
    # stays needs_review instead of being retried or called a clean failure.
    "token.refresh": JobSpec(
        job_name="token.refresh",
        queued=True,
        module_path="tts_erp_v2.jobs.token_refresh",
        interval_seconds=21600,
        is_tiktok=False,
        entrypoint="sync_token_refresh",
        needs_token_registry=True,
        classify_result=job_policies.classify_token_refresh,
        outcome_uncertain=True,
    ),
    # Horizon-gated by next_update_at: the hourly tick normally makes one
    # upstream call/day. API reads use fx.* only (docs/design/fx-exchange-rates.md).
    "fx.sync": JobSpec(
        job_name="fx.sync",
        queued=True,
        module_path="tts_erp_v2.jobs.exchangerate.sync",
        interval_seconds=3600,
        is_tiktok=False,
        entrypoint="run_scheduled",
        classify_result=job_policies.classify_fx_sync,
    ),
    "miaoshou.collect_box": JobSpec(
        job_name="miaoshou.collect_box",
        module_path="tts_erp_v2.jobs.miaoshou.collect_box",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="sync_collect_box",
        pool="miaoshou",
    ),
    "miaoshou.move_collect": JobSpec(
        job_name="miaoshou.move_collect",
        module_path="tts_erp_v2.jobs.miaoshou.move_collect",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="sync_move_collect",
        pool="miaoshou",
    ),
    "miaoshou.packages": JobSpec(
        job_name="miaoshou.packages",
        module_path="tts_erp_v2.jobs.miaoshou.packages",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="sync_packages",
        pool="miaoshou",
    ),
    "miaoshou.purchase_order_links": JobSpec(
        job_name="miaoshou.purchase_order_links",
        module_path="tts_erp_v2.jobs.miaoshou.purchase_order_links",
        interval_seconds=3600,
        is_tiktok=False,
        entrypoint="sync_purchase_order_links",
        queued=False,
        pool="miaoshou",
    ),
    # Mirrors source images to MinIO; source-URL hashes provide deduplication.
    "spu.image_mirror": JobSpec(
        job_name="spu.image_mirror",
        queued=True,
        module_path="tts_erp_v2.jobs.tiktok.spu_image_mirror",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="run_scheduled",
        classify_result=job_policies.classify_image_mirror,
    ),
    # Daily shop-level fee estimate over the last 180 days of settled orders.
    "analytics.shop_fee_rate": JobSpec(
        job_name="analytics.shop_fee_rate",
        queued=True,
        module_path="tts_erp_v2.jobs.finance_fee_rate",
        interval_seconds=86400,
        is_tiktok=False,
        entrypoint="run_scheduled",
        classify_result=job_policies.classify_shop_fee_rate,
    ),
    # Freeze one V15 intraday pool per hour, retain daily closes and reconcile outcomes.
    "analytics.profit_forecast": JobSpec(
        job_name="analytics.profit_forecast",
        queued=True,
        module_path="tts_erp_v2.jobs.profit_forecast",
        interval_seconds=3600,
        is_tiktok=False,
        entrypoint="run_scheduled",
        schedule=Schedule.FORECAST_SLOT,
        tick_gate=job_policies.forecast_tick_gate,
        submit_forecast_tick=True,
        classify_result=job_policies.classify_profit_forecast,
        map_exception=job_policies.map_profit_forecast_exception,
    ),
    # Daily shadow comparison. The watchdog tracks publication, not retry ticks.
    "analytics.profit_parallel": JobSpec(
        job_name="analytics.profit_parallel",
        queued=True,
        module_path="tts_erp_v2.jobs.profit_parallel",
        interval_seconds=86400,
        is_tiktok=False,
        schedule=Schedule.DAILY_WINDOW,
        tick_gate=job_policies.profit_parallel_tick_gate,
        classify_result=job_policies.classify_profit_parallel,
        map_exception=job_policies.map_profit_parallel_exception,
    ),
    # Upload + pointer only; payload NULLing is a separate guarded CLI.
    "raw.cold_archive": JobSpec(
        job_name="raw.cold_archive",
        queued=True,
        module_path="tts_erp_v2.jobs.raw_cold_archive",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="run_scheduled",
        classify_result=job_policies.classify_cold_archive,
    ),
    # Feishu alerts for configured after-sales reason hits (货不对板/尺码等);
    # cadence matches the tiktok.after_sales sync that produces the cases.
    # A raised alert error may already have delivered a message, so the run
    # stays needs_review rather than being retried or called a clean failure.
    "after_sales.reason_alert": JobSpec(
        job_name="after_sales.reason_alert",
        module_path="tts_erp_v2.jobs.after_sales_reason_alert",
        queued=True,
        interval_seconds=900,
        is_tiktok=False,
        entrypoint="run_scheduled",
        classify_result=job_policies.classify_reason_alert,
        outcome_uncertain=True,
    ),
    # 支揽率数据 7 天有效：每小时把 updated_at 早于 7 天前的台账行软删，
    # 插件重新上报同一身份时自动复活（见 jobs/buy_assistant_supplier_retention）。
    "buy_assistant.supplier_retention": JobSpec(
        job_name="buy_assistant.supplier_retention",
        queued=True,
        module_path="tts_erp_v2.jobs.buy_assistant_supplier_retention",
        interval_seconds=3600,
        is_tiktok=False,
        entrypoint="run_scheduled",
        classify_result=job_policies.classify_supplier_retention,
    ),
    # Retired registrations stay absent: analytics retention (2026-09-05),
    # plugin.ad_merge_today2daily (2026-09-19), and retired SPU comparisons.
    # Historical database state is retained.
}

__all__ = ["JOBS", "JobSpec", "Schedule"]
