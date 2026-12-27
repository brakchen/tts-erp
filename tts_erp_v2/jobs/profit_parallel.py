"""Daily, independent profit comparison. No forecast or settlement writes."""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.profit_parallel import experiment, reader
from tts_erp_v2.db.models.profit_forecast import ProfitParallelDay, ProfitParallelReport
from tts_erp_v2.jobs.runner import run_job

JOB_NAME = "analytics.profit_parallel"
BEIJING = ZoneInfo("Asia/Shanghai")


class ParallelError(RuntimeError):
    """A sanitized failure. The next scheduler tick may retry safely."""


def due(session: Session, now: datetime) -> bool:
    if now.utcoffset() is None:
        raise ValueError("Timezone-aware clock required")
    clock = now.astimezone(BEIJING)
    if clock.time() < time(9, 15) or clock.date() < experiment.FIRST:
        return False
    return (
        session.scalar(
            select(ProfitParallelReport.observed_on)
            .where(
                ProfitParallelReport.plan_id == experiment.PLAN,
                ProfitParallelReport.observed_on >= clock.date(),
            )
            .limit(1)
        )
        is None
    )


def _locks(session):
    return {
        str(r.snapshot_date): r.seal
        for r in session.execute(
            select(ProfitParallelDay.snapshot_date, ProfitParallelDay.seal).where(
                ProfitParallelDay.plan_id == experiment.PLAN
            )
        )
    }


def _snapshot(session):
    # One read-only transaction for all model inputs. Release it before scoring.
    with session.begin():
        session.execute(
            text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        )
        data = reader.inputs(session, experiment.FIRST, experiment.STOP)
        previous = _locks(session)
        return data, previous


def _publish(session, now, previous, report, seals):
    """Insert both the new daily seals and their evidence atomically."""
    with session.begin():
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:job,0))"),
            {"job": JOB_NAME},
        )
        if not due(session, now):
            return None
        if _locks(session) != previous:
            raise ParallelError("Concurrent capture, refresh inputs")
        new = seals.keys() - previous.keys()
        for ds in sorted(new):
            session.add(
                ProfitParallelDay(
                    plan_id=experiment.PLAN,
                    snapshot_date=date.fromisoformat(ds),
                    seal=seals[ds],
                )
            )
        session.add(
            ProfitParallelReport(
                plan_id=experiment.PLAN,
                observed_on=now.astimezone(BEIJING).date(),
                observed_at=now,
                report=report,
            )
        )
        return len(new)


def _capture(session):
    with session.begin():
        if not due(session, datetime.now(UTC)):
            return None
    data, previous = _snapshot(session)
    stamp = data[2]
    report, seals = experiment.calculate(data, previous)
    inserted = _publish(session, stamp, previous, report, seals)
    if inserted is None:
        return None
    primary = report["full"]
    results = primary["panels"]["all"]
    return {
        "status": "succeeded",
        "plan": experiment.PLAN[:12],
        "models": len(primary["labels"]),
        "new_days": inserted,
        "locked_days": sum(d["status"] == "locked" for d in primary["days"].values()),
        "month_days": sum(
            d["status"] == "locked" for d in report["january"]["days"].values()
        ),
        "orders": results["orders"],
        "scored": results["scored"],
        "warnings": len(primary["alerts"]) + len(report["january"]["alerts"]),
        "observed_at": stamp.isoformat(),
    }


def run(session: Session):
    with run_job(session, job_name=JOB_NAME) as job:
        try:
            result = _capture(session)
        except Exception as exc:  # noqa: BLE001 - redact database context before audit
            # SQL parameters and order data must never reach the job log.
            raise ParallelError(
                f"Profit comparison failed ({type(exc).__name__})"
            ) from None
        if result is None:
            job.status = "skipped"
            result = {"status": "skipped", "reason": "not_due"}
        else:
            job.rows_total = result["locked_days"] + result["month_days"]
            job.rows_inserted = result["new_days"]
        job.extra = result
    return result
