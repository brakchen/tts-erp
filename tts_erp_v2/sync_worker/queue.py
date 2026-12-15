"""Single-flight shop runs. Only the worker launches business processes."""

from __future__ import annotations

import logging
import subprocess
import sys
import time

from sqlalchemy import text

from .registry import JOBS
from .shops import _enumerate_tiktok_shops

log = logging.getLogger(__name__)


class Busy(RuntimeError):
    pass


class InvalidScope(ValueError):
    pass


def submit(factory, name: str, source: str, shop_id: str | None = None) -> int:
    if not JOBS[name].queued:
        raise ValueError(name)
    with factory() as session, session.begin():
        targets = _enumerate_tiktok_shops(session, strict=True)
        if shop_id is not None:
            if shop_id not in targets:
                raise InvalidScope(name)
            targets = [shop_id]
        run_id = session.scalar(
            text("""
            INSERT INTO integration.sync_runs(job_name, source, targets, status, finished_at)
            VALUES (:name, :source, :targets, :status, CASE WHEN :empty THEN now() END)
            ON CONFLICT DO NOTHING RETURNING id
        """),
            {
                "name": name,
                "source": source,
                "targets": targets,
                "status": "queued" if targets else "skipped",
                "empty": not targets,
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


def dispatch(factory, name: str) -> None:
    with factory() as session, session.begin():
        run_id = session.scalar(
            text("""
            UPDATE integration.sync_runs SET status='running', started_at=now()
            WHERE job_name=:name AND status='queued' RETURNING id
        """),
            {"name": name},
        )
    if run_id is None:
        return
    try:
        subprocess.run(
            [sys.executable, "-m", "tts_erp_v2.sync_worker.execute_run", str(run_id)],
            check=True,
        )
    finally:
        with factory() as session, session.begin():
            unresolved = session.scalar(
                text("""
                UPDATE integration.sync_runs SET status='needs_review'
                WHERE id=:id AND status='running' RETURNING id
            """),
                {"id": run_id},
            )
            if unresolved:
                log.error("run %s needs review; further dispatch blocked", run_id)


def execute(factory, run_id: int) -> None:
    from .execution import _run_tiktok_job_for_shop

    with factory() as session:
        name, targets = session.execute(
            text("""
            SELECT job_name, targets FROM integration.sync_runs
            WHERE id=:id AND status='running'
        """),
            {"id": run_id},
        ).one()
    spec = JOBS[name]
    if not spec.queued:
        raise ValueError(name)
    successes = 0
    for shop in targets:
        with factory() as session:
            eligible = _enumerate_tiktok_shops(session, strict=True)
        if shop not in eligible:
            continue
        try:
            result = _run_tiktok_job_for_shop(
                spec, factory, shop_id=shop, run_id=run_id
            )
            if not result.rows_failed:
                successes += 1
        except Exception:
            log.exception("run %s failed one shop", run_id)
    failures = len(targets) - successes
    status = "succeeded" if not failures else ("partial" if successes else "failed")
    with factory() as session, session.begin():
        session.execute(
            text("""
            UPDATE integration.sync_runs SET status=:status,finished_at=now(),
                successes=:ok, failures=:bad WHERE id=:id AND status='running'
        """),
            {"status": status, "ok": successes, "bad": failures, "id": run_id},
        )
    if failures:
        log.error("run %s: %s failures", run_id, failures)
