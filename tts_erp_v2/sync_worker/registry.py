"""Single job-definition registry, independent of scheduler and database setup.

Keep job order, cadence and entrypoints here. Consumers such as the CLI, API
and watchdog read this table; importing it must not load job implementations.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class JobSpec:
    """One job's identity, entrypoint and scheduling cadence.

    TikTok jobs expose ``run(session, *, proxy_call, shop_id, ...)`` and own
    their page-size defaults (see docs/reference/tiktok-open-api-pagination.md).
    System jobs receive a session through ``entrypoint``; token.refresh also
    receives the real token refresher registry. Business modules own their
    transactions; this declaration never creates sessions or imports them.
    """

    job_name: str
    module_path: str
    interval_seconds: int
    is_tiktok: bool = True
    entrypoint: str = "run"
    needs_token_registry: bool = False


JOBS: dict[str, JobSpec] = {
    "tiktok.orders": JobSpec(
        job_name="tiktok.orders",
        module_path="tts_erp_v2.jobs.tiktok.orders",
        interval_seconds=600,  # 10 min — orders change all day
    ),
    "tiktok.order_detail": JobSpec(
        job_name="tiktok.order_detail",
        module_path="tts_erp_v2.jobs.tiktok.order_detail",
        interval_seconds=1800,  # 30 min — gap-filler
    ),
    "tiktok.products": JobSpec(
        job_name="tiktok.products",
        module_path="tts_erp_v2.jobs.tiktok.products",
        # 6h→10min since 2026-09-05: refresh per-SPU product details and images.
        interval_seconds=600,
    ),
    "tiktok.logistics": JobSpec(
        job_name="tiktok.logistics",
        module_path="tts_erp_v2.jobs.tiktok.logistics",
        interval_seconds=600,
    ),
    "tiktok.after_sales": JobSpec(
        job_name="tiktok.after_sales",
        module_path="tts_erp_v2.jobs.tiktok.after_sales",
        interval_seconds=900,
    ),
    "tiktok.finance": JobSpec(
        job_name="tiktok.finance",
        module_path="tts_erp_v2.jobs.tiktok.finance",
        interval_seconds=3600,
    ),
    "token.refresh": JobSpec(
        job_name="token.refresh",
        module_path="tts_erp_v2.jobs.token_refresh",
        interval_seconds=21600,
        is_tiktok=False,
        entrypoint="sync_token_refresh",
        needs_token_registry=True,
    ),
    # Horizon-gated by next_update_at: the hourly tick normally makes one
    # upstream call/day. API reads use fx.* only (docs/design/fx-exchange-rates.md).
    "fx.sync": JobSpec(
        job_name="fx.sync",
        module_path="tts_erp_v2.jobs.exchangerate.sync",
        interval_seconds=3600,
        is_tiktok=False,
        entrypoint="run_scheduled",
    ),
    "miaoshou.shops": JobSpec(
        job_name="miaoshou.shops",
        module_path="tts_erp_v2.jobs.miaoshou.shops",
        interval_seconds=21600,
        is_tiktok=False,
        entrypoint="sync_shops",
    ),
    "miaoshou.collect_box": JobSpec(
        job_name="miaoshou.collect_box",
        module_path="tts_erp_v2.jobs.miaoshou.collect_box",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="sync_collect_box",
    ),
    "miaoshou.move_collect": JobSpec(
        job_name="miaoshou.move_collect",
        module_path="tts_erp_v2.jobs.miaoshou.move_collect",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="sync_move_collect",
    ),
    # Common-box prices populate source_unit_cost/min/max for reference, not
    # cost calculation. TK collect-box originPrice can be manually corrupted.
    "miaoshou.common_collect_box": JobSpec(
        job_name="miaoshou.common_collect_box",
        module_path="tts_erp_v2.jobs.miaoshou.common_collect_box",
        interval_seconds=21600,
        is_tiktok=False,
        entrypoint="sync_common_collect_box",
    ),
    # Bridge latest common-box prices to TK rows by source_item_id; the job
    # uses IS DISTINCT FROM to keep writes idempotent.
    "miaoshou.sync_source_cost_to_master": JobSpec(
        job_name="miaoshou.sync_source_cost_to_master",
        module_path="tts_erp_v2.jobs.miaoshou.sync_source_cost_to_master",
        interval_seconds=21600,
        is_tiktok=False,
        entrypoint="sync_source_cost_to_master",
    ),
    # 2026-11-26: purchase prices are manually maintained. Do not re-register
    # miaoshou.purchase_price_clean without a product decision; an old enabled
    # control must not restore scheduled, catch-up or manual execution.
    "miaoshou.packages": JobSpec(
        job_name="miaoshou.packages",
        module_path="tts_erp_v2.jobs.miaoshou.packages",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="sync_packages",
    ),
    "reporting.cost_snapshots": JobSpec(
        job_name="reporting.cost_snapshots",
        module_path="tts_erp_v2.jobs.reporting",
        interval_seconds=21600,
        is_tiktok=False,
        entrypoint="run_cost_snapshots",
    ),
    "reporting.profit_daily": JobSpec(
        job_name="reporting.profit_daily",
        module_path="tts_erp_v2.jobs.reporting",
        interval_seconds=3600,
        is_tiktok=False,
        entrypoint="run_profit_daily",
    ),
    # Mirrors source images to MinIO; source-URL hashes provide deduplication.
    "spu.image_mirror": JobSpec(
        job_name="spu.image_mirror",
        module_path="tts_erp_v2.jobs.tiktok.spu_image_mirror",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="run_scheduled",
    ),
    # Daily shop-level fee estimate over the last 180 days of settled orders.
    "analytics.shop_fee_rate": JobSpec(
        job_name="analytics.shop_fee_rate",
        module_path="tts_erp_v2.jobs.finance_fee_rate",
        interval_seconds=86400,
        is_tiktok=False,
        entrypoint="run_scheduled",
    ),
    # Upload + pointer only; payload NULLing is a separate guarded CLI.
    "raw.cold_archive": JobSpec(
        job_name="raw.cold_archive",
        module_path="tts_erp_v2.jobs.raw_cold_archive",
        interval_seconds=1800,
        is_tiktok=False,
        entrypoint="run_scheduled",
    ),
    # Retired registrations stay absent: analytics retention (2026-09-05),
    # plugin.ad_merge_today2daily (2026-09-19), and the unconsumed legacy
    # analytics.spu_profit_deterioration_alert evaluator (2026-11-09).
    # No historical tables or implementations are removed by this registry.
}

__all__ = ["JOBS", "JobSpec"]
