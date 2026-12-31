"""Vietnam clock slots for V15, checked independently of worker uptime."""

from __future__ import annotations

import logging
import os
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run
from tts_erp_v2.sync_worker.run_status import RunStatus

JOB = "analytics.profit_forecast"
log = logging.getLogger(__name__)


def slot_start(instant: datetime) -> datetime:
    local = instant.astimezone(REPORTING_TIMEZONE)
    return local.replace(minute=5 if local.hour == 0 else 0, second=0, microsecond=0)


def queued_slot(session: Session, run_id: int) -> tuple[datetime, bool]:
    # A replay must not turn an expired forecast into a different hour's work.
    stamp = session.execute(
        text("""
        SELECT coalesce(parent.queued_at, r.queued_at)
        FROM integration.sync_runs r
        LEFT JOIN integration.sync_runs parent ON parent.id=r.replay_of
        WHERE r.id=:id AND r.job_name=:name AND r.status=:running
    """),
        {"id": run_id, "name": JOB, "running": RunStatus.RUNNING},
    ).scalar_one()
    expected = slot_start(stamp)
    return expected, stamp >= expected


def due(session: Session, now: datetime) -> bool:
    """Run once per slot, retry partial/missed work on the next five-minute tick."""
    local = now.astimezone(REPORTING_TIMEZONE)
    slot = slot_start(now)
    if local < slot:
        return False
    # Use start time, not finish time: a slow previous job can finish in this hour.
    success = session.scalar(
        select(SyncJob.extra)
        .where(
            SyncJob.job_name == JOB,
            SyncJob.status == "succeeded",
            SyncJob.started_at >= slot,
            SyncJob.started_at <= now,
        )
        .order_by(SyncJob.started_at.desc())
        .limit(1)
    )
    configured = all(
        os.getenv(key, "").strip()
        for key in ("TTS_ERP_FORECAST_MODEL_PATH", "TTS_ERP_FORECAST_MODEL_SHA256")
    )
    if not configured:
        return success is None
    today = local.date()
    midnight = slot.replace(hour=0, minute=0)
    batches = session.execute(
        select(Run.as_of_date, Run.cutoff_at, Run.manifest["data_flags"]).where(
            Run.as_of_date.in_((today, today - timedelta(days=1))),
            Run.model_version == "stage-eb-v15",
            Run.strategy == "age_half",
            Run.valuation_basis == "as_of",
            Run.cutoff_at <= now,
            Run.created_at <= now,
        )
    )
    close = False
    hours = set()
    for business_day, cut, flags in batches:
        if (
            "production_daily" in (flags or ())
            and cut == midnight
            and business_day == today - timedelta(days=1)
        ):
            close = True
        if (
            "production_intraday" in (flags or ())
            and business_day == cut.astimezone(REPORTING_TIMEZONE).date()
        ):
            hours.add(
                cut.astimezone(REPORTING_TIMEZONE).replace(
                    minute=0, second=0, microsecond=0
                )
            )
    current = slot.replace(minute=0)
    if success is None:
        # A historical gap cannot be reconstructed using present-day evidence.
        first = session.scalar(
            select(func.min(Run.cutoff_at)).where(
                Run.manifest["data_flags"].bool_op("?")("production_intraday")
            )
        )
        missing = [
            stamp.isoformat(timespec="hours")
            for i in range(24, 0, -1)
            if (stamp := current - timedelta(hours=i)) not in hours
            and first is not None
            and stamp >= first
        ]
        if missing:
            log.warning(
                "V15 missing completed hours in last 24h (Vietnam): %s",
                ",".join(missing),
            )
    if success is None or not success.get("forecast_enabled"):
        return True
    return (not close and not success.get("pending_first_close")) or (
        current not in hours
    )


def _valid_publish(value: dict, day: date) -> bool:
    if (
        type(value.get("inserted")) is not bool
        or type(value.get("order_count")) is not int
        or value["order_count"] < 0
    ):
        return False
    try:
        if value.get("as_of_date") != day.isoformat():
            return False
        UUID(value["run_id"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    return True


def result_status(result: dict) -> RunStatus:
    if result.get("status") == "skipped" and result.get("skip_reason") in (
        "slot_expired",
        "already_complete",
        "before_slot",
    ):
        return RunStatus.SKIPPED
    if (
        "status" in result
        or result.get("failed_stages")
        or type(result.get("forecast_enabled")) is not bool
        or type(result.get("outcomes_inserted")) is not int
        or result["outcomes_inserted"] < 0
    ):
        return RunStatus.NEEDS_REVIEW
    if (
        not {"run_id", "order_count", "inserted", "as_of_date"} <= result.keys()
        or type(result["order_count"]) is not int
    ):
        return RunStatus.NEEDS_REVIEW
    if not result["forecast_enabled"]:
        if (
            result.get("inserted") is False
            and result.get("order_count") == 0
            and result.get("run_id") is None
            and result["as_of_date"] is None
            and "intraday" not in result
            and "shadow_run_id" not in result
        ):
            return RunStatus.SUCCEEDED
        return RunStatus.NEEDS_REVIEW
    try:
        expected = datetime.fromisoformat(result["expected_slot"])
    except (KeyError, TypeError, ValueError):
        return RunStatus.NEEDS_REVIEW
    if expected.utcoffset() is None or slot_start(expected) != expected:
        return RunStatus.NEEDS_REVIEW
    today = expected.astimezone(REPORTING_TIMEZONE).date()
    yesterday = today - timedelta(days=1)
    if result.get("pending_first_close") is True:
        if (
            result["run_id"] is not None
            or result["inserted"] is not False
            or result["order_count"] != 0
            or result["as_of_date"] != yesterday.isoformat()
        ):
            return RunStatus.NEEDS_REVIEW
    elif not _valid_publish(result, yesterday):
        return RunStatus.NEEDS_REVIEW
    hourly = result.get("intraday")
    if not isinstance(hourly, dict) or not _valid_publish(hourly, today):
        return RunStatus.NEEDS_REVIEW
    return RunStatus.SUCCEEDED
