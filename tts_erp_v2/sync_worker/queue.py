"""Single-flight shop and system runs. Only the worker launches business processes."""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from datetime import datetime

from sqlalchemy import text

from .ownership import claim, execution_guard, progress
from .registry import JOBS, JobSpec
from .shops import _enumerate_tiktok_shops

log = logging.getLogger(__name__)


class Busy(RuntimeError):
    pass


class InvalidScope(ValueError):
    pass


def submit(
    factory,
    name: str,
    source: str,
    shop_id: str | None = None,
    *,
    forecast_tick: datetime | None = None,
) -> int:
    # Freeze the instant used by due(), even if its queries span an hour.
    if forecast_tick is not None and (
        name != "analytics.profit_forecast"
        or source != "scheduled"
        or forecast_tick.utcoffset() is None
    ):
        raise ValueError("invalid forecast tick")
    if not JOBS[name].queued:
        raise ValueError(name)
    with factory() as session, session.begin():
        if JOBS[name].is_tiktok:
            targets = _enumerate_tiktok_shops(session, strict=True)
            if shop_id is not None:
                if shop_id not in targets:
                    raise InvalidScope(name)
                targets = [shop_id]
        else:
            if shop_id:
                raise InvalidScope(name)
            targets = ["system"]
        run_id = session.scalar(
            text("""
            INSERT INTO integration.sync_runs(job_name, source, targets, status, finished_at, queued_at)
            VALUES (:name, :source, :targets, :status, CASE WHEN :empty THEN now() END,
                    COALESCE(:forecast_tick, now()))
            ON CONFLICT DO NOTHING RETURNING id
        """),
            {
                "name": name,
                "source": source,
                "targets": targets,
                "status": "queued" if targets else "skipped",
                "empty": not targets,
                "forecast_tick": forecast_tick,
            },
        )
        if run_id is None:
            raise Busy(name)
        return run_id


def wait_for_run(factory, run_id: int, timeout: int = 3600) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with factory() as session:
            status = session.scalar(
                text("SELECT status FROM integration.sync_runs WHERE id=:id"),
                {"id": run_id},
            )
        if status in ("succeeded", "skipped"):
            return
        if status not in ("queued", "running"):
            raise RuntimeError(f"run {run_id}: {status}")
        time.sleep(2)
    raise TimeoutError(f"run {run_id} still pending; check sync worker before retrying")


def dispatch(factory, name: str, stopping=None) -> None:
    if stopping is not None and stopping.is_set():
        return
    acquired = claim(factory, name)
    if not acquired:
        return
    run_id, token = acquired
    try:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "tts_erp_v2.sync_worker.execute_run",
                token,
                str(run_id),
            ],
            check=True,
        )
    finally:
        # An interrupted parent cannot release a live child. The session lock
        # also serializes this transition with child startup.
        with factory() as session, session.begin():
            if session.scalar(
                text("SELECT pg_try_advisory_xact_lock(-CAST(:id AS bigint))"),
                {"id": run_id},
            ):
                unresolved = session.scalar(
                    text("""
                    UPDATE integration.sync_runs SET status='needs_review'
                    WHERE id=:id AND status='running' AND claim_id=:token RETURNING id
                """),
                    {"id": run_id, "token": token},
                )
                if unresolved:
                    log.error("run %s needs review; further dispatch blocked", run_id)


def _system_status(name: str, result: object) -> str:
    if not isinstance(result, dict):
        return "needs_review"
    if name == "token.refresh":
        counts = [
            result.get(key)
            for key in ("scanned", "refreshed", "skipped", "failed", "uncertain")
        ]
        if not all(type(n) is int and n >= 0 for n in counts):
            return "needs_review"
        scanned, refreshed, skipped, failed, uncertain = counts
        if uncertain or scanned != refreshed + skipped + failed:
            return "needs_review"
        return "failed" if failed else "succeeded"
    status = result.get("status")
    if status == "failed":
        return "failed"
    if name == "after_sales.reason_alert":
        if status == "skipped" and result.get("reason") in (
            "disabled",
            "config_missing",
            "channel_missing",
            "preview",
            "no_delivery",
            "no_hits",
            "busy",
        ):
            return "skipped"
        sent = result.get("sent")
        if (
            status == "succeeded"
            and type(sent) is int
            and sent > 0
            and result.get("failed") == 0
        ):
            return "succeeded"
        return "needs_review"
    if name == "analytics.profit_forecast":
        from .forecast_schedule import result_status

        return result_status(result)
    if name == "analytics.profit_parallel":
        return status if status in ("succeeded", "skipped") else "needs_review"
    if name == "fx.sync":
        if status in ("fetched", "upstream_unchanged"):
            return "succeeded"
        if status == "skipped":
            return "skipped"
    if name == "buy_assistant.supplier_retention" and "status" not in result:
        # The job reports only rows soft-deleted in its single transaction.
        total = result.get("rows_total")
        updated = result.get("rows_updated")
        inserted = result.get("rows_inserted")
        failed = result.get("rows_failed")
        if (
            all(type(n) is int for n in (total, updated, inserted, failed))
            and total == updated >= 0
            and inserted == failed == 0
        ):
            return "succeeded"
        return "needs_review"
    if name in {"spu.image_mirror", "raw.cold_archive"} and "status" not in result:
        total = result.get("rows_total")
        inserted = result.get("rows_inserted")
        failed = result.get("rows_failed")
        if not all(type(n) is int and n >= 0 for n in (total, inserted, failed)):
            return "needs_review"
        if inserted + failed > total:
            return "needs_review"
        if not failed:
            return "succeeded"
        # Rows skipped after scanning have no new archive pointer.
        if name == "raw.cold_archive":
            return "partial" if inserted else "failed"
        # A partial system target contributes neither a full success nor a full failure.
        return "failed" if failed == total else "partial"
    if name == "analytics.shop_fee_rate" and "status" not in result:
        seen = result.get("shops_seen")
        written = result.get("shops_upserted")
        skipped = result.get("shops_skipped")
        if (
            all(type(n) is int and n >= 0 for n in (seen, written, skipped))
            and seen == written + skipped
        ):
            if not written:
                log.warning("shop fee rate produced no rows (seen=%s)", seen)
            return "succeeded"
    return "needs_review"


def _execute_system(spec: JobSpec, factory, run_id: int, targets: list[str]) -> str:
    from tts_erp_v2.jobs.exchangerate.sync import MissingAPIKeyError
    from tts_erp_v2.proxy.exchangerate import ExchangeRateAPIError

    from .execution import _is_retryable_system_error, _run_system_job

    if targets != ["system"]:
        log.error("run %s invalid system targets", run_id)
        return "needs_review"
    try:
        result = _run_system_job(spec, factory, run_id=run_id)
    except Exception as exc:  # noqa: BLE001 - unknown outcomes must block replay
        if spec.job_name in ("token.refresh", "after_sales.reason_alert"):
            return "needs_review"
        if spec.job_name == "analytics.profit_forecast":
            from tts_erp_v2.jobs.profit_forecast import ForecastStageError

            if isinstance(exc, ForecastStageError):
                return "failed"
        if spec.job_name == "analytics.profit_parallel":
            from tts_erp_v2.jobs.profit_parallel import ParallelError

            if isinstance(exc, ParallelError):
                return "failed"
        if isinstance(
            exc, (ValueError, ExchangeRateAPIError, MissingAPIKeyError)
        ) or _is_retryable_system_error(exc):
            return "failed"
        log.error("run %s uncertain outcome (%s)", run_id, type(exc).__name__)
        return "needs_review"
    status = _system_status(spec.job_name, result)
    if status == "needs_review":
        log.error("run %s unrecognized system result", run_id)
    return status


def _execute_shops(
    spec: JobSpec, factory, run_id: int, targets: list[str], token: str
) -> tuple[str, int, int]:
    from tts_erp_v2.proxy.tts_shop.tracking_pacing import Gate, round_gate

    from .execution import _run_tiktok_job_for_shop

    gate = Gate()
    if spec.job_name == "tiktok.logistics":

        def check(session, shop, *, publishing=False):
            if not progress(factory, run_id, token):
                raise RuntimeError("Lost run ownership")
            if shop not in _enumerate_tiktok_shops(session, strict=True):
                raise RuntimeError("Shop authorization revoked")
            if publishing and not session.scalar(
                text("""
                SELECT id FROM integration.sync_runs
                WHERE id=:rid AND status='running' AND claim_id=:claim FOR UPDATE
            """),
                {"rid": run_id, "claim": token},
            ):
                raise RuntimeError("Lost run ownership")

        gate.check = check
        with factory() as session:
            remaining = session.scalar(
                text("""
                SELECT extract(epoch FROM max((extra->'logisticsV2'->>'cooldownUntil')::timestamptz)
                       - clock_timestamp())
                FROM integration.sync_jobs
                WHERE job_name='tiktok.logistics' AND extra->'logisticsV2'->>'cooldownUntil' IS NOT NULL
            """)
            )
            if remaining and remaining > 0:
                gate.stopped = True
                gate.blocked_until = gate.clock() + float(remaining)
    successes = 0
    for index, shop in enumerate(targets, 1):
        if not progress(factory, run_id, token, f"shop {index}/{len(targets)}"):
            raise RuntimeError("Lost run ownership")
        with factory() as session:
            eligible = _enumerate_tiktok_shops(session, strict=True)
        if shop not in eligible:
            continue
        marker = round_gate.set(gate if spec.job_name == "tiktok.logistics" else None)
        try:
            result = _run_tiktok_job_for_shop(
                spec, factory, shop_id=shop, run_id=run_id
            )
            if not result.rows_failed:
                successes += 1
        except Exception:
            log.exception("run %s failed one shop", run_id)
        finally:
            round_gate.reset(marker)
    failures = len(targets) - successes
    status = "succeeded" if not failures else ("partial" if successes else "failed")
    return status, successes, failures


def execute(factory, run_id: int, token: str) -> None:
    with execution_guard(factory, run_id, token) as (name, targets):
        spec = JOBS[name]
        if not spec.queued:
            raise ValueError(name)
        if spec.is_tiktok:
            status, successes, failures = _execute_shops(
                spec, factory, run_id, targets, token
            )
        else:
            if not progress(factory, run_id, token, "system"):
                raise RuntimeError("Lost run ownership")
            status = _execute_system(spec, factory, run_id, targets)
            successes = int(status == "succeeded")
            failures = int(status == "failed")
        finish(factory, run_id, token, status, successes, failures)


def finish(
    factory, run_id: int, token: str, status: str, successes: int, failures: int
) -> bool:
    with factory() as session, session.begin():
        updated = session.scalar(
            text("""
            UPDATE integration.sync_runs SET status=:status,
                finished_at=CASE WHEN :status='needs_review' THEN NULL ELSE now() END,
                successes=:ok, failures=:bad WHERE id=:id AND status='running' AND claim_id=:token RETURNING id
        """),
            {
                "status": status,
                "ok": successes,
                "bad": failures,
                "token": token,
                "id": run_id,
            },
        )
    if updated is None:
        log.warning("run %s no longer running", run_id)
    elif failures:
        log.error("run %s: %s failures", run_id, failures)
    return updated is not None
