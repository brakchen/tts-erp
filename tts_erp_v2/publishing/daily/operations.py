"""Read-only operational observations; never reconcile, claim, or repair work.

Run ``python -m tts_erp_v2.publishing.daily.operations --help`` from the
application environment. The CLI uses a PostgreSQL read-only transaction and
prints only counts, timestamps, and stable diagnostic codes.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyExecutionSession,
    DailyExecutorGrant,
    DailyHold,
    DailyResourceLease,
)


@dataclass(frozen=True)
class Thresholds:
    notification_age_seconds: int
    live_action_age_seconds: int
    queued_action_age_seconds: int
    executor_activity_age_seconds: int

    def __post_init__(self) -> None:
        if any(type(value) is not int or value <= 0 for value in asdict(self).values()):
            raise ValueError("INVALID_THRESHOLD")


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _age(value: str | None, now: datetime) -> float | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("INVALID_STATUS_TIMESTAMP")
    return max(0.0, (now - parsed).total_seconds())


def _metric(session: Session, model: Any, *conditions: Any, timestamp: Any = None) -> dict:
    columns = [func.count()]
    if timestamp is not None:
        columns.append(func.min(timestamp))
    row = session.execute(select(*columns).select_from(model).where(*conditions)).one()
    return {"count": int(row[0]), **({"oldestAt": _iso(row[1])} if timestamp is not None else {})}


def operations_status(
    session: Session, thresholds: Thresholds, *, workflow_key: str | None = None,
    business_date: date | None = None, expected_head: str | None = None,
    require_notifications: bool = False,
) -> dict:
    """Observe persisted facts. A scoped request also expects that batch to exist.

    Resource and notification checks remain global. Recent compatible session
    activity is evidence of contact, not proof that a queued action is eligible
    or that a physical device is healthy. In particular, this does not reproduce
    the planner/hold rules or infer permission to resume from an elapsed lease.
    """
    if (workflow_key is None) != (business_date is None):
        raise ValueError("WORKFLOW_AND_DATE_REQUIRED_TOGETHER")
    if workflow_key is not None and (not workflow_key.strip() or len(workflow_key) > 200):
        raise ValueError("INVALID_WORKFLOW")
    from .notifications import notification_status

    with session.no_autoflush:
        now = session.scalar(select(func.clock_timestamp()))
        if now is None:
            raise ValueError("DATABASE_CLOCK_UNAVAILABLE")
        batch_conditions = [DailyBatch.deleted_at.is_(None)]
        if workflow_key is not None:
            batch_conditions += [
                DailyBatch.workflow_key == workflow_key, DailyBatch.business_date == business_date,
            ]
        batch_ids = select(DailyBatch.id).where(*batch_conditions)
        actions = [DailyAction.batch_id.in_(batch_ids)]
        active = DailyAction.status == "leased"
        started = func.coalesce(DailyAction.started_at, DailyAction.created_at)
        batches = _metric(session, DailyBatch, *batch_conditions)
        observations = {
            "batches": batches,
            "activeActions": _metric(session, DailyAction, *actions, active, timestamp=started),
            "expiredActionLeases": _metric(session, DailyAction, *actions, active,
                or_(DailyAction.lease_expires_at.is_(None), DailyAction.lease_expires_at <= now)),
            "oldLiveActions": _metric(session, DailyAction, *actions, active,
                started <= now - timedelta(seconds=thresholds.live_action_age_seconds), timestamp=started),
            "orphanedActions": _metric(session, DailyAction, *actions, DailyAction.status == "orphaned"),
            "queuedActions": _metric(session, DailyAction, *actions, DailyAction.status == "queued",
                timestamp=DailyAction.created_at),
            "openHolds": _metric(session, DailyHold, DailyHold.status != "resolved",
                *([DailyHold.batch_id.in_(batch_ids)] if workflow_key is not None else []),
                timestamp=DailyHold.created_at),
            "quarantinedResources": _metric(session, DailyResourceLease, DailyResourceLease.state == "quarantined"),
            "expiredResourceLeases": _metric(session, DailyResourceLease, DailyResourceLease.state == "leased",
                or_(DailyResourceLease.lease_expires_at.is_(None), DailyResourceLease.lease_expires_at <= now)),
        }
        # Require a currently authorized session for this action's whole scope;
        # a fresh poll from another shop/device must not mask missing coverage.
        recent_compatible_session = select(DailyExecutionSession.id).join(
            DailyExecutorGrant, DailyExecutorGrant.actor == DailyExecutionSession.actor,
        ).where(
            DailyExecutorGrant.enabled.is_(True),
            DailyExecutorGrant.version == DailyExecutionSession.grant_version,
            DailyExecutionSession.last_seen_at >= now - timedelta(seconds=thresholds.executor_activity_age_seconds),
            DailyExecutionSession.operations.op("@>")(func.jsonb_build_array(DailyAction.operation)),
            DailyExecutionSession.shop_pks.op("@>")(func.jsonb_build_array(DailyAction.shop_pk)),
            DailyExecutionSession.resources.op("@>")(DailyAction.resources),
            DailyExecutorGrant.resources.op("@>")(DailyExecutionSession.resources),
            DailyExecutorGrant.operations.op("@>")(DailyExecutionSession.operations),
            DailyExecutorGrant.shop_pks.op("@>")(DailyExecutionSession.shop_pks),
        ).correlate(DailyAction).exists()
        observations["queuedWithoutRecentExecutor"] = _metric(
            session, DailyAction, *actions, DailyAction.status == "queued",
            DailyAction.created_at <= now - timedelta(seconds=thresholds.queued_action_age_seconds),
            ~recent_compatible_session, timestamp=DailyAction.created_at,
        )
        notifications = notification_status(session)
        checks: list[dict] = []

        def alert(code: str, count: int, *, scope: str = "selected_batches") -> None:
            if count:
                checks.append({"code": code, "count": count, "scope": scope})

        if workflow_key is not None and not batches["count"]:
            alert("EXPECTED_BATCH_MISSING", 1)
        for field, code in (
            ("expiredActionLeases", "ACTION_LEASE_EXPIRED"),
            ("oldLiveActions", "LIVE_ACTION_AGE_EXCEEDED"),
            ("orphanedActions", "ACTION_RECONCILIATION_REQUIRED"),
            ("queuedWithoutRecentExecutor", "QUEUED_WITHOUT_RECENT_COMPATIBLE_EXECUTOR"),
        ):
            alert(code, observations[field]["count"])
        for field, code in (
            ("quarantinedResources", "RESOURCE_QUARANTINED"),
            ("expiredResourceLeases", "RESOURCE_LEASE_EXPIRED"),
        ):
            alert(code, observations[field]["count"], scope="global")
        alert("NOTIFICATION_FAILED", notifications["failedActiveCount"], scope="global")
        alert("NOTIFICATION_SEND_LEASE_EXPIRED", notifications["expiredLeaseCount"], scope="global")
        if require_notifications and (notifications["configState"] != "enabled" or not notifications["enabledChannelCount"]):
            alert("NOTIFICATION_CHANNEL_UNAVAILABLE", 1, scope="global")
        for stamp, count, code in (
            ("oldestDueAt", "dueCount", "NOTIFICATION_DUE_AGE_EXCEEDED"),
            ("oldestUnconfiguredAt", "unconfiguredEventCount", "NOTIFICATION_UNCONFIGURED_AGE_EXCEEDED"),
        ):
            age = _age(notifications[stamp], now)
            if age is not None and age >= thresholds.notification_age_seconds:
                alert(code, notifications[count], scope="global")
        schema = None
        if expected_head is not None:
            heads = sorted(session.scalars(text("SELECT version_num FROM alembic_version")))
            schema = {"expectedHead": expected_head, "currentHeads": heads}
            if heads != [expected_head]:
                alert("SCHEMA_HEAD_MISMATCH", 1, scope="global")
        return {
            "schemaVersion": 1, "serverTime": _iso(now), "status": "attention" if checks else "ok",
            "scope": {"workflowKey": workflow_key, "businessDate": business_date.isoformat() if business_date else None},
            "thresholds": {
                "notificationAgeSeconds": thresholds.notification_age_seconds,
                "liveActionAgeSeconds": thresholds.live_action_age_seconds,
                "queuedActionAgeSeconds": thresholds.queued_action_age_seconds,
                "executorActivityAgeSeconds": thresholds.executor_activity_age_seconds,
            }, "observations": observations,
            "notifications": notifications, "schema": schema, "checks": checks,
        }


def _positive(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only daily-video ledger probe; never executes devices or webhook sends")
    for option in ("notification-age", "live-action-age", "queued-action-age", "executor-activity-age"):
        parser.add_argument(f"--{option}-seconds", required=True, type=_positive)
    parser.add_argument("--workflow-key", help="paired with --business-date; expect this root batch")
    parser.add_argument("--business-date", type=date.fromisoformat)
    parser.add_argument("--expected-head", help="optional exact single Alembic head")
    parser.add_argument("--require-notifications", action="store_true", help="flag missing, disabled, or empty notification configuration")
    parser.add_argument("--query-timeout-seconds", type=_positive, default=10)
    args = parser.parse_args(argv)
    if bool(args.workflow_key) != bool(args.business_date):
        parser.error("--workflow-key and --business-date are required together")
    try:
        from tts_erp_v2.db.base import get_session_factory
        with get_session_factory()() as session:
            # First statement: even a future accidental write fails at PostgreSQL.
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            session.execute(select(func.set_config("statement_timeout", str(args.query_timeout_seconds * 1000), True)))
            result = operations_status(session, Thresholds(
                args.notification_age_seconds, args.live_action_age_seconds,
                args.queued_action_age_seconds, args.executor_activity_age_seconds,
            ), workflow_key=args.workflow_key, business_date=args.business_date, expected_head=args.expected_head,
                require_notifications=args.require_notifications)
            # Session.close rolls this observation transaction back; no ledger writes.
        print(json.dumps(result, ensure_ascii=False))
        return 1 if result["status"] == "attention" else 0
    except Exception:  # noqa: BLE001
        # Connection strings, SQL parameters, and raw adapter errors are not logs.
        print(json.dumps({"schemaVersion": 1, "status": "unavailable", "error": {"code": "DAILY_PROBE_UNAVAILABLE"}}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
