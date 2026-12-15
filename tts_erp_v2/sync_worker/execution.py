"""One-shot execution shared by the worker CLI and operator manual runs.

Business jobs own transactions and durable audit via the existing job runners.
This module owns session lifetime, per-shop fan-out and retry, not scheduling
or subprocess creation. Manual calls deliberately bypass scheduled switches.

System jobs get the same two-attempt policy as a TikTok shop run: transient
upstream failures retry once, while deterministic errors fail immediately.
"""

from __future__ import annotations

import importlib
import logging
import time
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from tts_erp_v2.proxy.errors import RateLimitedError, TransientProxyError
from tts_erp_v2.sync_worker.job_runner import JobResult, run_with_sync_job
from tts_erp_v2.sync_worker.proxy_call import build_proxy_call
from tts_erp_v2.sync_worker.registry import JOBS, JobSpec
from tts_erp_v2.sync_worker.shops import _enumerate_tiktok_shops_in_factory

log = logging.getLogger("tts_erp_v2.sync_worker.scheduler")


def _run_tiktok_job(
    spec: JobSpec,
    session_factory: sessionmaker[Session],
) -> None:
    """Run once per eligible shop; finish the fan-out before raising failures."""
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
    run_id: int | None = None,
) -> JobResult:
    """Run one explicit shop, with the original two-attempt retry policy."""
    if mod is None:
        mod = importlib.import_module(spec.module_path)
    for attempt in range(2):
        try:
            with session_factory() as session:

                def inner(business_session: Session) -> JobResult:
                    proxy_call = build_proxy_call(business_session, shop_id=shop_id)
                    return mod.run(
                        business_session, proxy_call=proxy_call, shop_id=shop_id
                    )

                _row, result = run_with_sync_job(
                    session,
                    job_name=spec.job_name,
                    extra={
                        "shop_id": shop_id,
                        **(
                            {"run_id": run_id, "attempt": attempt + 1}
                            if run_id is not None
                            else {}
                        ),
                    },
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
            return result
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


_SYSTEM_JOB_ATTEMPTS = 2
_SYSTEM_RETRY_DELAY_SEC = 5
_SYSTEM_RATE_LIMIT_RETRY_DELAY_SEC = 60


def _is_retryable_system_error(exc: BaseException) -> bool:
    """Retry transient upstream failures, never deterministic job errors.

    Miaoshou ERP sometimes returns its generic ``[code=fail] fail`` envelope
    for a transient call. Treat that as retryable without turning signature or
    parameter errors (their own string codes) into repeated calls.
    """
    if isinstance(exc, (RateLimitedError, TransientProxyError)):
        return True

    from tts_erp_v2.proxy.miaoshou.client import MiaoshouApiError

    if not isinstance(exc, MiaoshouApiError):
        return False
    code = getattr(exc, "code", None)
    return code in (0, 429, "fail")


def _run_system_job(
    spec: JobSpec,
    session_factory: sessionmaker[Session],
    *,
    run_id: int | None = None,
) -> object:
    """Execute a system entrypoint without wrapping its business transactions."""
    mod = importlib.import_module(spec.module_path)

    kwargs: dict = {}
    if spec.needs_token_registry:
        from tts_erp_v2.proxy.tiktok_auth import build_token_registry

        kwargs["registry"] = build_token_registry(session_factory=session_factory)

    for attempt in range(_SYSTEM_JOB_ATTEMPTS):
        try:
            with session_factory() as session:
                entrypoint = getattr(mod, spec.entrypoint)
                if run_id is not None:
                    previous = session.info.get("system_queue")
                    session.info["system_queue"] = {
                        "job_name": spec.job_name,
                        "queue_run_id": run_id,
                        "queue_attempt": attempt + 1,
                    }
                    try:
                        return entrypoint(session, **kwargs)
                    finally:
                        if previous is None:
                            session.info.pop("system_queue", None)
                        else:
                            session.info["system_queue"] = previous
                result = entrypoint(session, **kwargs)
                if isinstance(result, dict) and result.get("status") == "failed":
                    raise RuntimeError(f"{spec.job_name}: job reported failure")
            log.info("[%s] ok result=%s", spec.job_name, result)
            return
        except Exception as exc:
            if run_id is not None and spec.job_name in (
                "token.refresh",
                "after_sales.reason_alert",
            ):
                log.error(
                    "[%s] outcome uncertain (%s)", spec.job_name, type(exc).__name__
                )
                raise
            if attempt + 1 >= _SYSTEM_JOB_ATTEMPTS or not _is_retryable_system_error(
                exc
            ):
                log.exception("[%s] tick failed", spec.job_name)
                raise
            delay = (
                _SYSTEM_RATE_LIMIT_RETRY_DELAY_SEC
                if isinstance(exc, RateLimitedError)
                else _SYSTEM_RETRY_DELAY_SEC
            )
            log.warning(
                "[%s] transient failure, retrying in %ds: %r",
                spec.job_name,
                delay,
                exc,
            )
        time.sleep(delay)


def _record_failed_tick(
    session_factory: sessionmaker[Session],
    spec: JobSpec,
    reason: str,
) -> None:
    """Retain the historical sentinel helper; normal audits stay job-owned.

    No new invocation is added: system jobs already persist failure through
    jobs.runner. Keeping this helper avoids unrelated retirement in the split.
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


def run_scheduled_job_once(
    job_name: str,
    *,
    shop_id: str | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> None:
    """Execute a registered job now, independent of its scheduled switch.

    CLI callers inject their session factory; the operator API uses the default.
    TikTok may target one explicit shop or fan out to all eligible shops. System
    jobs reject a shop scope. Unknown jobs are rejected before DB setup.
    """
    if job_name not in JOBS:
        supported = ", ".join(sorted(JOBS.keys()))
        raise KeyError(f"unknown job {job_name!r}; available: {supported}")

    if session_factory is None:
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


__all__ = ["run_scheduled_job_once"]
