"""Vietnam clock slots for V15, checked independently of worker uptime."""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

JOB = "analytics.profit_forecast"
log = logging.getLogger(__name__)


def due(session: Session, now: datetime) -> bool:
    """Run once per slot, retry partial/missed work on the next five-minute tick."""
    local = now.astimezone(REPORTING_TIMEZONE)
    slot = local.replace(minute=5 if local.hour == 0 else 0, second=0, microsecond=0)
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
    hourly = os.getenv("TTS_ERP_FORECAST_INTRADAY_ENABLED", "1") != "0"
    today = local.date()
    midnight = slot.replace(hour=0, minute=0)
    batches = session.execute(
        select(Run.cutoff_at, Run.manifest["data_flags"]).where(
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
    for cut, flags in batches:
        if "production_daily" in (flags or ()) and cut == midnight:
            close = True
        if "production_intraday" in (flags or ()):
            hours.add(
                cut.astimezone(REPORTING_TIMEZONE).replace(
                    minute=0, second=0, microsecond=0
                )
            )
    current = slot.replace(minute=0)
    if hourly and success is None:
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
        hourly and current not in hours
    )
