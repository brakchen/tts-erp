"""APScheduler wiring for the tts-erp v2 sync worker.

This module owns three concerns:

* The :data:`JOBS` registry — a frozen map of ``job_name`` → ``JobSpec``
  (module path + interval). Every job is registered through this single
  table so :mod:`tts_erp_v2.sync_worker.main` can ``list`` them and
  ``run <job>`` them by name.
* The :func:`_enumerate_tiktok_shops` helper that backs the per-tick
  fan-out: every TikTok job runs once per authorised shop.
* The :func:`build_scheduler` factory that returns a configured
  ``BlockingScheduler`` ready to ``.start()``.

Why we don't reuse the legacy ``sync_cron.py`` table
---------------------------------------------------
``sync_cron.py`` is a 600-line CLI cron-tick wrapper that drives the v1
``POST /sync/*`` HTTP routes. The v2 architecture has no such HTTP
surface (AGENTS.md §3, all ``/sync/*`` are 404 in v2), and the v2 jobs
take a SQLAlchemy session + ``proxy_call`` closure, not an HTTP body.
There is no clean way to share cron-tick logic across the two stacks
without one calling the other — which the design explicitly forbids.
"""

from __future__ import annotations

import importlib
import logging
import random
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.models import ChannelAccount
from tts_erp_v2.db.models.integration import SyncCursor, SyncJob
from tts_erp_v2.proxy.errors import RateLimitedError
from tts_erp_v2.sync_worker.job_runner import (
    run_with_sync_job,
)
from tts_erp_v2.sync_worker.proxy_call import build_proxy_call

log = logging.getLogger("tts_erp_v2.sync_worker.scheduler")


# ─── Registry ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class JobSpec:
    """One entry in the :data:`JOBS` table.

    Attributes:
        job_name: matches the registry key; also the value written to
            ``integration.sync_jobs.job_name``.
        module_path: dotted path to the module exposing ``run(session,
            *, proxy_call, shop_id, page_size, scope) -> JobResult``
            (for tiktok jobs) or ``sync_token_refresh(session, ...)``
            (for ``token.refresh``). The scheduler calls ``run()``
            **without** ``page_size``, so the value that reaches the
            upstream is each job's own default — see
            ``tts_erp_v2/jobs/tiktok/*``; the per-endpoint upstream
            limits are measured in
            ``docs/reference/tiktok-open-api-pagination.md``.
        interval_seconds: how often APScheduler should fire this job.
            Aligned with the legacy ``sync_cron.py`` cadence so the v2
            worker is a drop-in replacement.
        is_tiktok: True if the module's ``run`` accepts ``proxy_call``
            + ``shop_id`` (needs per-shop fan-out). False for
            ``token.refresh`` which is system-wide.
    """

    job_name: str
    module_path: str
    interval_seconds: int
    is_tiktok: bool = True
    #: System-wide jobs (is_tiktok=False) call ``getattr(module, entrypoint)(session)``.
    entrypoint: str = "run"
    #: token.refresh only: pass a real refresher registry into the entrypoint.
    needs_token_registry: bool = False


# Intervals match the legacy ``sync_cron.py`` cadence (see
# ``SYNC_PLANS`` in that file); the v2 worker is a 1:1 replacement.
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
        # 2026-09-05: 6h→10min —— products 同步改为逐 SPU 调 Get Product
        # 补主图(见 fix/spu-product-images)，6h 一次会让新 SPU 的图滞后
        # 最多一个班次；且上游商品/价格/库存变化节奏也需要更及时同步。
        interval_seconds=600,  # 10 min
    ),
    "tiktok.logistics": JobSpec(
        job_name="tiktok.logistics",
        module_path="tts_erp_v2.jobs.tiktok.logistics",
        interval_seconds=600,  # 10 min — the historical pain point
    ),
    "tiktok.after_sales": JobSpec(
        job_name="tiktok.after_sales",
        module_path="tts_erp_v2.jobs.tiktok.after_sales",
        interval_seconds=900,  # 15 min
    ),
    "tiktok.finance": JobSpec(
        job_name="tiktok.finance",
        module_path="tts_erp_v2.jobs.tiktok.finance",
        interval_seconds=3600,  # 1 h — settlement cycles
    ),
    "token.refresh": JobSpec(
        job_name="token.refresh",
        module_path="tts_erp_v2.jobs.token_refresh",
        interval_seconds=21600,  # 6 h — covers 24 h expiry window
        is_tiktok=False,
        entrypoint="sync_token_refresh",
        needs_token_registry=True,
    ),
    # ── Exchange-rate cache (2026-09-06) ──────────────────────────
    # Third-party ExchangeRate-API (v6.exchangerate-api.com), Free plan
    # 1500 req/month + billed overage. The job is HORIZON-GATED: it
    # fetches only after the upstream's published ``time_next_update_utc``
    # (stored as fx.exchange_rate_snapshots.next_update_at) passes, so a
    # healthy install makes ~1 request/day. The API process never dials
    # upstream — all reads serve the cached fx.* tables
    # (docs/design/fx-exchange-rates.md).
    "fx.sync": JobSpec(
        job_name="fx.sync",
        module_path="tts_erp_v2.jobs.exchangerate.sync",
        interval_seconds=3600,  # 1 h — early-skips until next_update_at
        is_tiktok=False,
        entrypoint="run_scheduled",
    ),
    # ── Miaoshou procurement jobs (registered 2026-09-01 — code has been
    # in the tree since the v2 cutover but was never scheduled) ─────────
    "miaoshou.shops": JobSpec(
        job_name="miaoshou.shops",
        module_path="tts_erp_v2.jobs.miaoshou.shops",
        interval_seconds=21600,  # 6 h — shop list rarely changes
        is_tiktok=False,
        entrypoint="sync_shops",
    ),
    "miaoshou.collect_box": JobSpec(
        job_name="miaoshou.collect_box",
        module_path="tts_erp_v2.jobs.miaoshou.collect_box",
        interval_seconds=1800,  # 30 min — 采集箱是联动证据源
        is_tiktok=False,
        entrypoint="sync_collect_box",
    ),
    "miaoshou.move_collect": JobSpec(
        job_name="miaoshou.move_collect",
        module_path="tts_erp_v2.jobs.miaoshou.move_collect",
        interval_seconds=1800,  # 30 min
        is_tiktok=False,
        entrypoint="sync_move_collect",
    ),
    # 公共采集箱（货源采集箱）→ procurement_products 货源价列
    # (source_unit_cost/min/max)。货源价可信位在公共采集箱 price
    # （TK 采集箱 originPrice 会被人工改坏，2026-09-06 实测差 7×），
    # 仅供挂牌价参考与成交价核验，不参与成本计算。6h 更新一次。
    "miaoshou.common_collect_box": JobSpec(
        job_name="miaoshou.common_collect_box",
        module_path="tts_erp_v2.jobs.miaoshou.common_collect_box",
        interval_seconds=21600,  # 6 h — 货源价变化慢
        is_tiktok=False,
        entrypoint="sync_common_collect_box",
    ),
    # TK 侧 procurement_products (external=spu_id) 的 source_unit_cost 等列
    # 由 move_collect / collect_box 写,但只填 source_item_id 不填 cost。
    # 本 job 从公共采集箱行(同 source_item_id 桥) latest-by-synced_at
    # 回填 3 个 cost 列到 TK 侧行,让 spu_id→source_price 直读成立。
    # 与 common_collect_box 同频(6h),在其后跑所以 offer 数据新鲜;
    # IS DISTINCT FROM 守卫保证幂等。
    "miaoshou.sync_source_cost_to_master": JobSpec(
        job_name="miaoshou.sync_source_cost_to_master",
        module_path="tts_erp_v2.jobs.miaoshou.sync_source_cost_to_master",
        interval_seconds=21600,  # 6 h — after common_collect_box so offer is fresh
        is_tiktok=False,
        entrypoint="sync_source_cost_to_master",
    ),
    # 2026-11-26：采购价改由人工维护，停用妙手 API 采购价同步（JOBS 19 → 18）。
    # 注释注册入口，同时阻止定时调度、启动补跑和操作员手动触发；保留历史数据
    # 与清洗实现供复核。重新启用须经产品决定，不得仅恢复历史 enabled 开关。
    # "miaoshou.purchase_price_clean": JobSpec(
    #     job_name="miaoshou.purchase_price_clean",
    #     module_path="tts_erp_v2.jobs.miaoshou.purchase_price_clean",
    #     interval_seconds=3600,
    #     is_tiktok=False,
    #     entrypoint="sync_purchase_prices",
    # ),
    # 妙手包裹列表按 gmtModified watermark 增量拉取，source-owned 数据只写
    # miaoshou.*；包裹详情 endpoint 作为单包修复入口。
    "miaoshou.packages": JobSpec(
        job_name="miaoshou.packages",
        module_path="tts_erp_v2.jobs.miaoshou.packages",
        interval_seconds=1800,  # 30 min — tracks shipment/status changes
        is_tiktok=False,
        entrypoint="sync_packages",
    ),
    # ── Reporting recompute jobs (library functions since cutover; never
    # scheduled — reporting.* tables stayed empty in prod) ──────────────
    "reporting.cost_snapshots": JobSpec(
        job_name="reporting.cost_snapshots",
        module_path="tts_erp_v2.jobs.reporting",
        interval_seconds=21600,  # 6 h — cost inputs change slowly
        is_tiktok=False,
        entrypoint="run_cost_snapshots",
    ),
    "reporting.profit_daily": JobSpec(
        job_name="reporting.profit_daily",
        module_path="tts_erp_v2.jobs.reporting",
        interval_seconds=3600,  # 1 h — rebuild today+yesterday (UTC)
        is_tiktok=False,
        entrypoint="run_profit_daily",
    ),
    # ── SPU image mirror (2026-09-05 page-rework lane) ───────────────
    # Mirrors products_spu.main_image_url into local MinIO so the
    # manual-costs page renders from our own bucket, not the TikTok CDN.
    # System-wide (no per-shop fan-out): scans every SPU with a main
    # image and skips ones whose derived object key already matches
    # mirror_object_key (key embeds a URL hash = the dedupe).
    "spu.image_mirror": JobSpec(
        job_name="spu.image_mirror",
        module_path="tts_erp_v2.jobs.tiktok.spu_image_mirror",
        interval_seconds=1800,  # 30 min — images change rarely
        is_tiktok=False,
        entrypoint="run_scheduled",
    ),
    # ── Analytics retention 已于 2026-09-05 reorg（docs/archive/
    # reorg-plan.md 决策 #1-#4）摘除：ad_records / ad_audit_log / 等 4 张
    # 表已 drop,审计改文件日志,无对象可 purge。JOBS 数 13 → 12。
    # 2026-09-05 晚：spu.image_mirror 加入 → 12 → 13（见 coverage 测试）。
    # 2026-09-19：plugin.ad_merge_today2daily 已停用（ad_today→ad_daily 跨天固化
    # 同步逻辑删除；保留 plugin.ad_today 表作为未来重新启用后的回填目标；17 → 16）。
    # 完整历史见 tests/sync_worker/test_scheduler_jobs_coverage.py:85。
    # ── 店铺级平台抽成费率（2026-09-29 feature/shop-fee-rate）─────────
    # 近 180 天未退款已结算订单 Σ|FEE|/Σ行GMV（行GMV=客户实付；一单即可，
    # kept_share 仅供观测、不作门槛）→ reporting.shop_fee_rate_estimates 日快照，
    # 供 spu-roi 未结算订单
    # 净额估算（替代全局 0.308 基线）。
    # 系统级：一条聚合 SQL 全店铺算完，无 per-shop fan-out。
    "analytics.shop_fee_rate": JobSpec(
        job_name="analytics.shop_fee_rate",
        module_path="tts_erp_v2.jobs.finance_fee_rate",
        interval_seconds=86400,  # 24 h — 费率变化慢
        is_tiktok=False,
        entrypoint="run_scheduled",
    ),
    # ── Raw cold archive (upload + pointer only; never purges payloads) ──
    # Runs on the API/Worker host. Object writes go to the private
    # tts-erp-raw-archive bucket. Payload NULLing is a separate CLI.
    "raw.cold_archive": JobSpec(
        job_name="raw.cold_archive",
        module_path="tts_erp_v2.jobs.raw_cold_archive",
        interval_seconds=1800,  # 30 min — small batches, tight worker memory
        is_tiktok=False,
        entrypoint="run_scheduled",
    ),
    # ── 旧阈值告警 evaluator 已于 2026-11-09 停写 ──────────────────────
    # `analytics.spu_profit_deterioration_alert` 不再注册。PRD v3 的对比页
    # 直接读 `analytics.spu_profitability`，从不读 `analytics.spu_deterioration_alerts`；
    # 旧 evaluator 每天算出的 severity / sample_status 判定已无任何读取方
    # （`read_alerts()` 零调用方）。JOBS 数 20 → 19。
    # 2026-12-02：raw.cold_archive 加入（上传+写指针，不抽空）→ 18 → 19。
    # 只撤销注册：不删 `tts_erp_v2/jobs/spu_deterioration_alert.py`，也不删
    # 快照表 —— 删表属破坏性操作，需用户授权后另开 migration 处置。
    # 重新启用属产品决定，不接受在注册表里静默改回。
}


# ─── Shop enumerator ───────────────────────────────────────────────


# Non-production external_account_id prefixes that must never be dialed
# upstream. ``MOCK_`` dates to the 2026-08-25 leak (1008 wasted upstream
# calls/day); ``TEST_`` covers dev/OAuth-test credentials that land in the
# shared DB (e.g. the shop-oauth-auth lane's ``TEST_OAUTH_SHOP_API_1`` —
# 2026-09-05 it made every tiktok job retry ~10s per tick against a shop
# that has no commerce.shops row). Production shop ids are numeric
# TikTok strings, so neither prefix can collide with a real shop.
#
# These are a SECONDARY guard. The primary filter is that the credential
# must own a row in ``commerce.shops`` (see :func:`_enumerate_tiktok_shops`):
# a shop row is the "ready to sync" marker — the jobs fail hard on
# shop-less credentials (``orders._ensure_channel_account`` raises).
NON_PRODUCTION_SHOP_PREFIXES = ("MOCK_", "TEST_")

# Reserved row namespace in integration.sync_cursors for operator controls.
# No job uses this as a real cursor name; scope = controlled JOBS key and
# cursor_value = enabled|disabled.  This keeps the control plane persistent
# without introducing a new production table during a scheduler-only feature.
SCHEDULER_CONTROL_JOB = "scheduler.job_controls"
CONTROL_ENABLED = "enabled"
CONTROL_DISABLED = "disabled"


def is_job_enabled(session: Session, job_name: str) -> bool:
    """Return whether scheduled ticks should run for *job_name*.

    Missing rows default to enabled. Unknown cursor values fail open rather
    than silently stopping sync jobs because of a typo/manual edit.
    """
    value = session.execute(
        select(SyncCursor.cursor_value).where(
            SyncCursor.job_name == SCHEDULER_CONTROL_JOB,
            SyncCursor.scope == job_name,
        )
    ).scalar_one_or_none()
    return value != CONTROL_DISABLED


def set_job_enabled(session: Session, job_name: str, enabled: bool) -> None:
    """Persist an operator enable/disable decision for a registered job."""
    if job_name not in JOBS:
        supported = ", ".join(sorted(JOBS.keys()))
        raise KeyError(f"unknown job {job_name!r}; available: {supported}")
    session.execute(
        text(
            "INSERT INTO integration.sync_cursors (job_name, scope, cursor_value) "
            "VALUES (:control_job, :job_name, :value) "
            "ON CONFLICT (job_name, scope) DO UPDATE SET "
            "  cursor_value = EXCLUDED.cursor_value, "
            "  cursor_epoch_ms = NULL, "
            "  updated_at = now()"
        ),
        {
            "control_job": SCHEDULER_CONTROL_JOB,
            "job_name": job_name,
            "value": CONTROL_ENABLED if enabled else CONTROL_DISABLED,
        },
    )


def get_job_control_values(session: Session) -> dict[str, str]:
    """Return raw persisted controls for registered jobs."""
    rows = session.execute(
        select(SyncCursor.scope, SyncCursor.cursor_value).where(
            SyncCursor.job_name == SCHEDULER_CONTROL_JOB,
            SyncCursor.scope.in_(JOBS.keys()),
        )
    ).all()
    return {str(scope): str(value) for scope, value in rows}


def _is_job_enabled_in_factory(
    session_factory: sessionmaker[Session], job_name: str
) -> bool:
    try:
        with session_factory() as session, session.begin():
            return is_job_enabled(session, job_name)
    except Exception:
        log.exception("[%s] could not read scheduler control; failing open", job_name)
        return True


def _enumerate_tiktok_shops(session: Session) -> list[str]:
    """Return TikTok shops with their own linked credential and App config.

    Plugin discovery alone cannot enable API jobs. Eligibility requires the
    shop's credential_id, external ID, selected Service and owned App pair to
    match; an unrelated historical token with the same shop ID is insufficient.

    Secondary guard: :data:`NON_PRODUCTION_SHOP_PREFIXES`` (``MOCK_*`` /
    ``TEST_*``) are still excluded even if a shop row exists, so a
    dev/test shop that was mistakenly fully bootstrapped can never be
    dialed. ``MOCK_*`` was the 2026-08-25 leak that triggered 1008
    wasted upstream calls / day until fixed.

    Returns ``[]`` on DB error so a single transient PG blip does NOT
    abort the worker. APScheduler will simply log an empty tick and
    try again on the next interval.
    """
    try:
        rows = session.execute(
            select(ChannelAccount.shop_id)
            .where(
                ChannelAccount.platform == "tiktok",
                text(authorized_shop_clause()),
            )
            .order_by(ChannelAccount.shop_id)
        ).all()
    except Exception:
        log.exception("_enumerate_tiktok_shops failed; returning empty list")
        return []
    return [
        row[0]
        for row in rows
        if row[0] and not row[0].startswith(NON_PRODUCTION_SHOP_PREFIXES)
    ]


# ─── Per-tick executor ─────────────────────────────────────────────


def _run_tiktok_job(
    spec: JobSpec,
    session_factory: sessionmaker[Session],
) -> None:
    """Run ``spec`` once per authorised TikTok shop.

    Each (shop, run) pair writes its own ``integration.sync_jobs`` row
    via :func:`run_with_sync_job`, so a failure on shop A doesn't pollute
    shop B's bookkeeping.
    """
    mod = importlib.import_module(spec.module_path)
    shop_ids = _enumerate_tiktok_shops_in_factory(session_factory)
    if not shop_ids:
        log.info("[%s] no authorised TikTok shops — skipping tick", spec.job_name)
        return

    failures = []
    for shop_id in shop_ids:
        try:
            _run_tiktok_job_for_shop(spec, session_factory, shop_id=shop_id, mod=mod)
        except Exception:  # noqa: BLE001 — per-shop tick must continue
            failures.append(shop_id)
    if failures:
        raise RuntimeError(f"{spec.job_name}: {len(failures)} shop runs failed")


def _run_tiktok_job_for_shop(
    spec: JobSpec,
    session_factory: sessionmaker[Session],
    *,
    shop_id: str,
    mod=None,
) -> None:
    """Run one TikTok job for one explicit shop.

    Used by the normal fan-out path and by the operator "run now" API.
    """
    if mod is None:
        mod = importlib.import_module(spec.module_path)
    for attempt in range(2):
        try:
            with session_factory() as session:

                def inner(business_session: Session) -> object:
                    proxy_call = build_proxy_call(business_session, shop_id=shop_id)
                    return mod.run(
                        business_session, proxy_call=proxy_call, shop_id=shop_id
                    )

                _row, result = run_with_sync_job(
                    session,
                    job_name=spec.job_name,
                    extra={"shop_id": shop_id},
                    inner=inner,
                )
            log.info(
                "[%s] shop=%s ok total=%d inserted=%d failed=%d",
                spec.job_name,
                shop_id,
                result.rows_total,
                result.rows_inserted,
                result.rows_failed,
            )
            return
        except Exception as exc:
            if attempt:
                log.exception(
                    "[%s] shop=%s giving up after 2 attempts", spec.job_name, shop_id
                )
                raise
            delay = 60 if isinstance(exc, RateLimitedError) else 5
            log.warning(
                "[%s] shop=%s retrying in %ds",
                spec.job_name,
                shop_id,
                delay,
                exc_info=True,
            )
        # The failed session/transaction is closed BEFORE backoff.
        time.sleep(delay)


def _run_system_job(
    spec: JobSpec,
    session_factory: sessionmaker[Session],
) -> None:
    """Run a system-wide job once (no per-shop fan-out, no proxy_call).

    Covers ``token.refresh`` (real TikTok refresher registry wired in),
    the seven ``miaoshou.*`` jobs and the two ``reporting.*`` recompute jobs.

    Transaction contract: each entrypoint owns its short begin contexts and
    durable lifecycle. This layer owns only Session lifetime and propagates
    failures to the one-shot process; it never commits business data."""
    mod = importlib.import_module(spec.module_path)

    kwargs: dict = {}
    if spec.needs_token_registry:
        # Lazy import: avoid hard dependency when scheduler.py is imported
        # just for the JOBS registry (e.g. ``list`` mode).
        from tts_erp_v2.proxy.tiktok_auth import build_token_registry

        kwargs["registry"] = build_token_registry(session_factory=session_factory)

    try:
        with session_factory() as session:
            entrypoint = getattr(mod, spec.entrypoint)
            result = entrypoint(session, **kwargs)
            if isinstance(result, dict) and result.get("status") == "failed":
                raise RuntimeError(f"{spec.job_name}: job reported failure")
        log.info("[%s] ok result=%s", spec.job_name, result)
    except Exception:
        log.exception("[%s] tick failed", spec.job_name)
        raise


def _enumerate_tiktok_shops_in_factory(
    session_factory: sessionmaker[Session],
) -> list[str]:
    """Open a session, enumerate, close. Used by ``_run_tiktok_job``."""
    with session_factory() as session, session.begin():
        return _enumerate_tiktok_shops(session)


def _record_failed_tick(
    session_factory: sessionmaker[Session],
    spec: JobSpec,
    reason: str,
) -> None:
    """Write a sentinel 'failed' sync_jobs row in a fresh transaction.

    Used by :func:`_run_token_refresh_job`'s exception path when the
    inner :func:`sync_token_refresh` raised before its own
    ``run_job`` context manager could mark the row. Operators MUST be
    able to see the tick happened even when the inner code crashed —
    silent loss of bookkeeping is exactly the bug this whole
    Lane-1 fix is meant to eliminate.
    """
    from tts_erp_v2.db.models.integration import SyncJob as _SyncJob

    with session_factory() as session, session.begin():
        session.add(
            _SyncJob(
                job_name=spec.job_name,
                status="failed",
                started_at=datetime.now(UTC),
                finished_at=datetime.now(UTC),
                error_message=reason[:2000],
            )
        )


def _scheduled_child_command(job_name: str) -> list[str]:
    """One-shot CLI that exits when the tick finishes.

    The daemon must not run the job in-process. A finished tick is a dead
    process, so the kernel reclaims its heap. The parent only schedules.
    """
    return [sys.executable, "-m", "tts_erp_v2.sync_worker.main", "run", job_name]


def _close_orphaned_running_row(
    job_name: str,
    returncode: int,
    session_factory: sessionmaker[Session],
) -> None:
    """Close the ``sync_jobs`` row a killed child left behind.

    A child that dies on SIGKILL (the cgroup OOM killer) or SIGTERM never
    reaches ``jobs.runner.run_job``'s failure branch — the signal is not an
    exception — so its row stays ``status='running'`` forever. Such a row
    hides the death: the job looks stuck, is never reported as failed, and
    the watchdog can only emit a finding. The parent knows the child died
    abnormally, so it writes the verdict the child could not.

    Only a row that is still ``running`` is touched: a child that finished
    already closed its own row, and ``max_instances=1`` means at most one
    child per job runs at a time.
    """
    try:
        with session_factory() as session, session.begin():
            row = session.execute(
                select(SyncJob)
                .where(
                    SyncJob.job_name == job_name,
                    SyncJob.status == "running",
                )
                .order_by(SyncJob.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            if row is None:
                return
            row.status = "failed"
            row.finished_at = datetime.now(UTC)
            row.error_message = (
                f"one-shot child exited {returncode} before it could finish its "
                "sync_jobs row (worker killed — OOM/SIGTERM); closed by the parent"
            )
            log.error(
                "[%s] closed orphaned running sync_jobs row id=%s after child exit %s",
                job_name,
                row.id,
                returncode,
            )
    except Exception:  # bookkeeping must never break the tick
        log.exception("[%s] could not close orphaned running row", job_name)


def _run_scheduled_job_child(
    job_name: str, session_factory: sessionmaker[Session]
) -> None:
    """Run one tick in a short-lived child and wait for it to exit."""
    completed = subprocess.run(_scheduled_child_command(job_name), check=False)
    if completed.returncode != 0:
        log.error("[%s] one-shot child exited %s", job_name, completed.returncode)
        _close_orphaned_running_row(job_name, completed.returncode, session_factory)


def _make_executor(
    spec: JobSpec,
    session_factory: sessionmaker[Session],
) -> Callable[[], None]:
    """Wrap a job into a no-arg callable APScheduler can fire.

    The callable only checks the operator switch, then starts a child
    process. Job work does not stay in the scheduler process.
    """

    def run() -> None:
        if not _is_job_enabled_in_factory(session_factory, spec.job_name):
            log.info("[%s] disabled by operator — skipping tick", spec.job_name)
            return
        _run_scheduled_job_child(spec.job_name, session_factory)

    return run


# ─── Scheduler factory ──────────────────────────────────────────

#: Catch-up fires are staggered over at most this many seconds after
#: startup so a restart after a long outage doesn't launch every overdue
#: job in the same instant.
_MAX_CATCHUP_SPREAD = 300
_MAX_CONCURRENT_JOBS = 2


def _overdue_first_runs(
    session_factory: sessionmaker[Session],
    *,
    now: datetime,
    jitter_seconds: int,
) -> dict[str, datetime]:
    """First-fire overrides for jobs that owe a run.

    ``IntervalTrigger``'s first fire is ``start + interval`` — every
    worker restart resets that timer. A 24 h job under a worker that
    restarts several times a day (``analytics.shop_fee_rate``, observed
    starving 2026-10-03) therefore never fires: the watchdog flags it
    stale while the trigger keeps re-arming 24 h into a future that
    never arrives. Anchoring the first fire to ``sync_jobs`` success
    history fixes that class: overdue jobs fire within
    ``min(interval, _MAX_CATCHUP_SPREAD)`` seconds of startup instead of
    a full interval later, while jobs that are still within cadence keep
    the default ``start + interval`` behaviour.

    A job with no ``succeeded`` row at all owes a run just as much as one
    whose last success has aged past its interval — it has produced
    nothing yet. Anchoring only to the history rows left those jobs on
    ``start + interval``, so a newly registered 24 h job stayed silent for
    a full day after every deploy: observed 2026-10-06 with
    ``analytics.spu_profit_deterioration_alert``, whose first fire was
    deferred to 2026-10-07 21:17 and left its snapshot table empty (the
    read API answers 503 "materialized alert snapshot is unavailable").
    Never-run jobs therefore get the same catch-up first fire.

    Returns an empty mapping when history is unavailable (``list``
    mode's raising factory, test doubles, DB errors) — callers then fall
    back to plain interval scheduling. That fallback is deliberate: an
    unreadable history cannot distinguish "never ran" from "ran recently".
    """
    try:
        with session_factory() as session, session.begin():
            rows = session.execute(
                select(SyncJob.job_name, func.max(SyncJob.finished_at))
                .where(
                    SyncJob.status == "succeeded",
                    SyncJob.job_name.in_(list(JOBS)),
                )
                .group_by(SyncJob.job_name)
            ).all()
    except Exception:
        log.debug("catch-up scheduling: sync_jobs history unavailable", exc_info=True)
        return {}

    overdue: dict[str, datetime] = {}
    history = dict(rows)
    for name, spec in JOBS.items():
        last = history.get(name)
        if last is not None:
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            if last + timedelta(seconds=spec.interval_seconds) > now:
                continue  # still within cadence — keep start + interval
        # Either past due, or never succeeded: both owe a run. Spread the
        # catch-up fires so a restart doesn't launch everything at t=0.
        spread = min(spec.interval_seconds, _MAX_CATCHUP_SPREAD)
        overdue[name] = now + timedelta(seconds=random.uniform(0, spread))
    return overdue


def build_scheduler(
    session_factory: sessionmaker[Session] | None = None,
    *,
    jitter_seconds: int = 30,
) -> BlockingScheduler:
    """Return a configured ``BlockingScheduler`` with every :data:`JOBS` entry.

    Args:
        session_factory: SQLAlchemy ``sessionmaker``. Defaults to
            :func:`tts_erp_v2.db.base.get_session_factory` so callers
            (the daemon + ``list`` introspection) don't have to plumb
            it through.
        jitter_seconds: random delay added to each job's first-fire time
            so the 7 jobs don't all thunder at t=0. Subsequent fires are
            at fixed intervals. Defaults to 30s — matches the
            legacy cron's ``random.uniform(2, 8)`` per-call jitter.

    The returned scheduler is NOT started; the caller decides between
    ``.start()`` (daemon mode) and ``.get_jobs()`` (introspection).
    """
    if session_factory is None:
        # Lazy import: avoid pulling SQLAlchemy + the engine at module
        # import time (lets ``scheduler.JOBS`` be readable from tools
        # that don't have ``TTS_ERP_DB_URL`` configured, e.g. ``list``).
        from tts_erp_v2.db.base import get_session_factory

        session_factory = get_session_factory()

    # Each scheduler thread waits for a separate Python child. Limit the
    # *global* number of children; max_instances below only limits one job.
    sched = BlockingScheduler(
        timezone="UTC",
        executors={"default": ThreadPoolExecutor(max_workers=_MAX_CONCURRENT_JOBS)},
    )
    now = datetime.now(UTC)
    overdue_runs = _overdue_first_runs(
        session_factory, now=now, jitter_seconds=jitter_seconds
    )
    for name, spec in JOBS.items():
        extra: dict = {}
        first_fire = overdue_runs.get(name)
        if first_fire is not None:
            # Catch-up: this job is past due since its last success —
            # fire it (staggered) instead of re-arming the full interval
            # from process start, which is what starved the 24 h job.
            extra["next_run_time"] = first_fire
        sched.add_job(
            _make_executor(spec, session_factory),
            trigger=IntervalTrigger(
                seconds=spec.interval_seconds,
                jitter=jitter_seconds,
            ),
            id=name,
            name=name,
            max_instances=1,  # no overlapping runs of the same job
            coalesce=True,  # if we miss fires, run only once on resume
            misfire_grace_time=spec.interval_seconds,
            replace_existing=True,
            **extra,
        )
    return sched


def run_scheduled_job_once(job_name: str, *, shop_id: str | None = None) -> None:
    """Run one registered job immediately for the operator API.

    Disabled scheduled ticks can still be run manually.  For TikTok jobs,
    ``shop_id=None`` keeps the normal all-authorised-shops fan-out; passing a
    shop id runs only that store.
    """
    if job_name not in JOBS:
        supported = ", ".join(sorted(JOBS.keys()))
        raise KeyError(f"unknown job {job_name!r}; available: {supported}")

    from tts_erp_v2.db.base import get_session_factory

    session_factory = get_session_factory()
    spec = JOBS[job_name]
    if spec.is_tiktok:
        if shop_id:
            _run_tiktok_job_for_shop(spec, session_factory, shop_id=shop_id)
        else:
            _run_tiktok_job(spec, session_factory)
        return
    if shop_id:
        raise ValueError(f"job {job_name!r} is not shop-scoped")
    _run_system_job(spec, session_factory)


__all__ = [
    "CONTROL_DISABLED",
    "CONTROL_ENABLED",
    "JOBS",
    "SCHEDULER_CONTROL_JOB",
    "JobSpec",
    "_enumerate_tiktok_shops",
    "build_scheduler",
    "get_job_control_values",
    "is_job_enabled",
    "run_scheduled_job_once",
    "set_job_enabled",
]
