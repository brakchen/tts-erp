"""Per-job behaviour the registry declares so callers never match job names.

Every callable here belongs to one ``JobSpec`` entry: the clock gate that
decides whether a tick may run, the verdict for the dict a job returned, and the
job-specific exception ruling. Job modules are imported inside the callables so
importing the registry still loads no job implementation or database session.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time
from zoneinfo import ZoneInfo

from .run_status import RunStatus

log = logging.getLogger(__name__)
_BEIJING = ZoneInfo("Asia/Shanghai")


# ─── Clock gates ───────────────────────────────────────────────────


@dataclass(frozen=True)
class TickGate:
    """One job's own verdict for one scheduled tick.

    ``stamp`` is the instant the tick was decided at; only jobs whose
    ``submit`` freezes that instant (the forecast slot) set it.
    """

    open: bool
    reason: str
    stamp: datetime | None = None


def forecast_tick_gate(session_factory, now: datetime) -> TickGate:
    """The five-minute forecast tick asks the Vietnam slot clock first."""
    from . import forecast_schedule

    with session_factory() as session:
        if not forecast_schedule.due(session, now):
            return TickGate(False, "forecast slot not due")
    return TickGate(True, "forecast slot due", stamp=now)


def profit_parallel_tick_gate(session_factory, now: datetime) -> TickGate:
    """The daily shadow comparison runs only inside its Beijing windows."""
    if now.astimezone(_BEIJING).time() < time(9, 15):
        return TickGate(False, "before 09:15 Beijing")
    from tts_erp_v2.jobs.profit_parallel import due

    with session_factory() as session:
        if not due(session, now):
            return TickGate(False, "already published for the business day")
    return TickGate(True, "business day due")


# ─── Result verdicts ───────────────────────────────────────────────


def classify_unrecognized(result: object) -> RunStatus:
    """Fallback for a job that declares no verdict of its own."""
    if not isinstance(result, dict):
        return RunStatus.NEEDS_REVIEW
    if result.get("status") == "failed":
        return RunStatus.FAILED
    return RunStatus.NEEDS_REVIEW


def classify_token_refresh(result: object) -> RunStatus:
    if not isinstance(result, dict):
        return RunStatus.NEEDS_REVIEW
    counts = [
        result.get(key)
        for key in ("scanned", "refreshed", "skipped", "failed", "uncertain")
    ]
    if not all(type(n) is int and n >= 0 for n in counts):
        return RunStatus.NEEDS_REVIEW
    scanned, refreshed, skipped, failed, uncertain = counts
    if uncertain or scanned != refreshed + skipped + failed:
        return RunStatus.NEEDS_REVIEW
    return RunStatus.FAILED if failed else RunStatus.SUCCEEDED


_REASON_ALERT_SKIP_REASONS = (
    "disabled",
    "config_missing",
    "channel_missing",
    "preview",
    "no_delivery",
    "no_hits",
    "busy",
)


def classify_reason_alert(result: object) -> RunStatus:
    if not isinstance(result, dict):
        return RunStatus.NEEDS_REVIEW
    status = result.get("status")
    if status == "failed":
        return RunStatus.FAILED
    if status == "skipped" and result.get("reason") in _REASON_ALERT_SKIP_REASONS:
        return RunStatus.SKIPPED
    sent = result.get("sent")
    if (
        status == "succeeded"
        and type(sent) is int
        and sent > 0
        and result.get("failed") == 0
    ):
        return RunStatus.SUCCEEDED
    return RunStatus.NEEDS_REVIEW


def classify_profit_forecast(result: object) -> RunStatus:
    if not isinstance(result, dict):
        return RunStatus.NEEDS_REVIEW
    if result.get("status") == "failed":
        return RunStatus.FAILED
    from .forecast_schedule import result_status

    return RunStatus(result_status(result))


def classify_profit_parallel(result: object) -> RunStatus:
    if not isinstance(result, dict):
        return RunStatus.NEEDS_REVIEW
    status = result.get("status")
    if status == "failed":
        return RunStatus.FAILED
    if status == "succeeded":
        return RunStatus.SUCCEEDED
    if status == "skipped":
        return RunStatus.SKIPPED
    return RunStatus.NEEDS_REVIEW


def classify_fx_sync(result: object) -> RunStatus:
    if not isinstance(result, dict):
        return RunStatus.NEEDS_REVIEW
    status = result.get("status")
    if status == "failed":
        return RunStatus.FAILED
    if status in ("fetched", "upstream_unchanged"):
        return RunStatus.SUCCEEDED
    if status == "skipped":
        return RunStatus.SKIPPED
    return RunStatus.NEEDS_REVIEW


def classify_supplier_retention(result: object) -> RunStatus:
    if not isinstance(result, dict):
        return RunStatus.NEEDS_REVIEW
    if result.get("status") == "failed":
        return RunStatus.FAILED
    if "status" in result:
        return RunStatus.NEEDS_REVIEW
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
        return RunStatus.SUCCEEDED
    return RunStatus.NEEDS_REVIEW


def _row_counts(result: dict) -> tuple[int, int, int] | None:
    """Shared row-count guard for the two archive-style system jobs."""
    total = result.get("rows_total")
    inserted = result.get("rows_inserted")
    failed = result.get("rows_failed")
    if not all(type(n) is int and n >= 0 for n in (total, inserted, failed)):
        return None
    if inserted + failed > total:
        return None
    return total, inserted, failed


def classify_image_mirror(result: object) -> RunStatus:
    if not isinstance(result, dict):
        return RunStatus.NEEDS_REVIEW
    if result.get("status") == "failed":
        return RunStatus.FAILED
    if "status" in result:
        return RunStatus.NEEDS_REVIEW
    counts = _row_counts(result)
    if counts is None:
        return RunStatus.NEEDS_REVIEW
    total, _inserted, failed = counts
    if not failed:
        return RunStatus.SUCCEEDED
    # A partial system target contributes neither a full success nor a full failure.
    return RunStatus.FAILED if failed == total else RunStatus.PARTIAL


def classify_cold_archive(result: object) -> RunStatus:
    if not isinstance(result, dict):
        return RunStatus.NEEDS_REVIEW
    if result.get("status") == "failed":
        return RunStatus.FAILED
    if "status" in result:
        return RunStatus.NEEDS_REVIEW
    counts = _row_counts(result)
    if counts is None:
        return RunStatus.NEEDS_REVIEW
    _total, inserted, failed = counts
    if not failed:
        return RunStatus.SUCCEEDED
    # Rows skipped after scanning have no new archive pointer.
    return RunStatus.PARTIAL if inserted else RunStatus.FAILED


def classify_shop_fee_rate(result: object) -> RunStatus:
    if not isinstance(result, dict):
        return RunStatus.NEEDS_REVIEW
    if result.get("status") == "failed":
        return RunStatus.FAILED
    if "status" in result:
        return RunStatus.NEEDS_REVIEW
    seen = result.get("shops_seen")
    written = result.get("shops_upserted")
    skipped = result.get("shops_skipped")
    if (
        all(type(n) is int and n >= 0 for n in (seen, written, skipped))
        and seen == written + skipped
    ):
        if not written:
            log.warning("shop fee rate produced no rows (seen=%s)", seen)
        return RunStatus.SUCCEEDED
    return RunStatus.NEEDS_REVIEW


# ─── Exception rulings ─────────────────────────────────────────────


def map_profit_forecast_exception(exc: BaseException) -> RunStatus | None:
    """A recorded stage failure is a completed, deterministic failure."""
    from tts_erp_v2.jobs.profit_forecast import ForecastStageError

    return RunStatus.FAILED if isinstance(exc, ForecastStageError) else None


def map_profit_parallel_exception(exc: BaseException) -> RunStatus | None:
    """An audit-recorded parallel failure is deterministic, not uncertain."""
    from tts_erp_v2.jobs.profit_parallel import ParallelError

    return RunStatus.FAILED if isinstance(exc, ParallelError) else None
