"""服务层共享的时间戳、审计事件落库与 wire 序列化辅助（_time/_hold_wire/_action_wire/_summary 等）。"""


from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyHold,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily.domain import (
    DailyError,
    iso,
)
from tts_erp_v2.publishing.daily.repository import (
    database_now,
)
from tts_erp_v2.publishing.daily.repository import (
    drain_events as _drain_events,
)


def _time(session: Session) -> dict:
    return {"serverTime": iso(database_now(session))}


def drain_events(session: Session, *, limit: int = 200) -> int:
    """Publish queued audit events into the ordered stream.

    Exposed through this module because the API calls it after each write. A
    plain re-export gets removed by the linter as an unused import, which
    silently turns audit events into a growing outbox.
    """
    return _drain_events(session, limit=limit)


def _version(params: dict, value: int) -> None:
    expected = params.get("rowVersion", params.get("expectedVersion"))
    if expected is not None and expected != value:
        raise DailyError("ROW_VERSION_CONFLICT")


def _hold_wire(hold: DailyHold) -> dict:
    actions = []
    if hold.kind == "captcha" and hold.status != "resolved":
        actions = ["acknowledge", "request_recheck"]
    return {
        "incidentId": str(hold.id), "holdId": str(hold.id),
        "batchId": str(hold.batch_id) if hold.batch_id else None,
        "kind": hold.kind, "scopeType": hold.scope_type, "scopeKey": hold.scope_key,
        "status": hold.status, "rowVersion": hold.version,
        "allowedActions": actions, "createdAt": iso(hold.created_at),
        "lastSeenAt": iso(hold.last_seen_at), "resolvedAt": iso(hold.resolved_at),
        "recheckActionId": str(hold.recheck_action_id) if hold.recheck_action_id else None,
    }


def _action_wire(action: DailyAction, batch: DailyBatch) -> dict:
    return {
        "actionId": str(action.id), "operation": action.operation,
        "batchId": str(action.batch_id),
        "videoTaskId": str(action.video_task_id) if action.video_task_id else None,
        "shopPk": action.shop_pk, "deviceSerial": action.device_serial,
        "policyVersion": batch.policy_version,
        "input": action.input, "inputHash": action.input_hash,
        "resources": action.resources, "status": action.status,
        "ownerGeneration": action.owner_generation,
        "controlVersion": batch.control_version, "leaseExpiresAt": iso(action.lease_expires_at),
        "heartbeatSeconds": 10, "lastSequence": action.last_sequence,
        "writeIntent": action.write_intent, "result": action.result,
    }


def _videos(session: Session, batch: DailyBatch) -> list[DailyVideoTask]:
    return list(session.scalars(select(DailyVideoTask).where(DailyVideoTask.batch_id == batch.id).order_by(DailyVideoTask.id)))


def _summary(session: Session, batch: DailyBatch) -> dict:
    videos = _videos(session, batch)
    holds = list(session.scalars(select(DailyHold).where(DailyHold.status != "resolved")))
    relevant = [h for h in holds if h.scope_type == "global" or h.batch_id == batch.id or h.scope_type == "device" and h.scope_key in {v.device_serial for v in videos} or h.scope_type == "shop" and h.scope_key in {str(v.shop_pk) for v in videos}]
    terminal = batch.phase in {"complete"}
    if terminal:
        # A later control barrier affects future work, not yesterday's ledger.
        relevant = [h for h in relevant if h.batch_id == batch.id]
    counts = {
        "planned": len(videos),
        "sending": sum(v.publish_status == "sending" for v in videos),
        "submittedUnconfirmed": sum(v.publish_status == "submitted_unconfirmed" for v in videos),
        "publishedVerified": sum(v.publish_status == "published_verified" for v in videos),
        "failedUnsubmitted": sum(v.publish_status == "failed_unsubmitted" for v in videos),
        "blocked": sum(not terminal and any(h.scope_type in {"batch", "global"} or h.scope_type == "device" and h.scope_key == v.device_serial or h.scope_type == "shop" and h.scope_key == str(v.shop_pk) for h in relevant) for v in videos),
        "unknown": sum(v.publish_status == "unknown" for v in videos),
    }
    return {
        "batchId": str(batch.id), "workflowKey": batch.workflow_key,
        "businessDate": batch.business_date.isoformat(), "timezone": batch.timezone,
        "phase": batch.phase, "policyVersion": batch.policy_version,
        "rowVersion": batch.row_version,
        "controlVersion": batch.control_version, "counts": counts,
        "deletedAt": iso(batch.deleted_at) if batch.deleted_at is not None else None,
        "holds": [_hold_wire(h) for h in relevant],
        "allowedActions": ["report"] if terminal or batch.deleted_at is not None else ["report", "reconcile"] + (["resume"] if any(h.kind == "user_pause" and h.batch_id == batch.id for h in relevant) else ["pause"]),
        **_time(session),
    }


WORKFLOW_KEY = "daily-video"


def inventory_flags() -> tuple[bool, bool]:
    import os

    enabled = os.getenv("DAILY_INVENTORY_ENABLED") == "1"
    return enabled, enabled and os.getenv("DAILY_INVENTORY_SUBMIT") == "1"
