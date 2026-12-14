"""Publish V15, compare against settlements and append its independent V16 shadow."""

from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from tts_erp_v2.analytics.forecast_audit.settlement import sync_outcomes
from tts_erp_v2.jobs.runner import run_job

JOB_NAME = "analytics.profit_forecast"


def _forecast(
    session: Session, now: datetime, path: str, sha256: str, *, intraday: bool = False
) -> dict[str, Any]:
    # The worker must still reconcile when the prediction bundle is not installed.
    from tts_erp_v2.analytics.forecast_audit.daily import run_daily

    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("invalid model digest")
    result = run_daily(
        session,
        now=now,
        model_path=Path(path),
        expected_sha256=sha256,
        intraday=intraday,
    )
    # The scheduler logs the entire return value. Never forward runtime
    # diagnostics, inputs or raw exception messages into logs or sync_jobs.
    return {
        "as_of_date": date.fromisoformat(result["as_of_date"]).isoformat(),
        "run_id": str(UUID(result["run_id"])) if result["run_id"] is not None else None,
        "order_count": int(result["order_count"]),
        "inserted": bool(result["inserted"]),
        **({"pending_first_close": True} if result.get("pending_first_close") else {}),
    }


def run_scheduled(session: Session) -> dict[str, Any]:
    """Commit each stage separately and let the job audit reflect partial failures."""
    now = datetime.now(UTC)
    path = os.getenv("TTS_ERP_FORECAST_MODEL_PATH", "").strip()
    digest = os.getenv("TTS_ERP_FORECAST_MODEL_SHA256", "").strip().lower()
    failures: list[str] = []
    result: dict[str, Any] = {
        "forecast_enabled": bool(path and digest),
        "inserted": False,
        "order_count": 0,
        "as_of_date": None,
        "run_id": None,
        "outcomes_inserted": 0,
    }
    with run_job(session, job_name=JOB_NAME) as job:
        if result["forecast_enabled"]:
            try:
                with session.begin():
                    forecast = _forecast(session, now, path, digest)
                result.update(forecast)
            except Exception:  # noqa: BLE001 - re-raise sanitized failure after settlement
                failures.append("forecast")
        try:
            with session.begin():
                count = sync_outcomes(session, observed_at=now)
            result["outcomes_inserted"] = count
        except Exception:  # noqa: BLE001 - never log raw transaction parameters
            failures.append("settlement")
        # A failed shadow must never prevent publishing or reconciling the official
        # forecast. Also try an already-published batch on every hourly retry.
        if result["run_id"] and os.getenv("TTS_ERP_FORECAST_V16_ENABLED", "1") != "0":
            try:
                from tts_erp_v2.analytics.forecast_audit.shadow import run_shadow

                with session.begin():
                    shadow = run_shadow(
                        session, UUID(result["run_id"]), backfill=not result["inserted"]
                    )
                result["shadow_run_id"] = str(shadow.run_id)
                result["shadow_order_count"] = shadow.order_count
                result["shadow_inserted"] = shadow.inserted
            except Exception:  # noqa: BLE001 - redact receipt data and SQL parameters
                failures.append("shadow")
        if (
            result["forecast_enabled"]
            and os.getenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "1") != "0"
        ):
            try:
                with session.begin():
                    hourly = _forecast(session, now, path, digest, intraday=True)
                result["intraday"] = hourly
            except Exception:  # noqa: BLE001 - isolate hourly failures and redact SQL
                failures.append("intraday")
        job.rows_total = result["order_count"] + result["outcomes_inserted"]
        job.rows_inserted = result["outcomes_inserted"] + (
            result["order_count"] if result["inserted"] else 0
        )
        job.rows_total += result.get("shadow_order_count", 0)
        if result.get("shadow_inserted"):
            job.rows_inserted += result["shadow_order_count"]
        if "intraday" in result:
            job.rows_total += result["intraday"]["order_count"]
            if result["intraday"]["inserted"]:
                job.rows_inserted += result["intraday"]["order_count"]
        job.extra = result
        if failures:
            result["failed_stages"] = failures
            # Raise after leaving the handlers so the logged traceback has no
            # implicit exception chain containing SQL parameters or order data.
            raise RuntimeError("profit forecast stage failed: " + ", ".join(failures))
    return result
