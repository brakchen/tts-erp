"""Lease a single device action. The shop assignment is never recomputed here."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction, DailyBatch, DailyDeviceBinding, DailyExecutionSession, DailyInventoryItem, DailyShopRun, DailyVideoTask,
)

from . import service
from .domain import DailyError, identifier
from .repository import (
    advisory_lock, database_now, enqueue, execution_session, holds_for_action, idempotent, lock_resources,
    manual_device_busy, queue_event,
)


def is_v2(db: Session, params: dict) -> bool:
    if not params.get("executionSessionId"):
        return False
    owner = db.get(DailyExecutionSession, identifier(params["executionSessionId"], "executionSessionId"))
    return bool(owner and owner.protocol_version == "2")


def advance_device(db: Session, batch: DailyBatch, row: DailyShopRun, serial: str) -> DailyAction | None:
    if serial in row.device_blocks or row.closed_at or not row.assigned_at:
        return None
    if db.scalar(select(DailyAction.id).where(
        DailyAction.batch_id == batch.id, DailyAction.device_serial == serial,
        DailyAction.status.in_(["queued", "leased", "orphaned", "blocked"])).limit(1)):
        return None
    tasks = db.scalars(select(DailyVideoTask).join(DailyInventoryItem, DailyInventoryItem.task_id == DailyVideoTask.id)
                       .where(DailyVideoTask.batch_id == batch.id, DailyVideoTask.shop_pk == row.shop_pk,
                              DailyVideoTask.device_serial == serial).order_by(DailyInventoryItem.device_order))
    for task in tasks:
        if task.publish_status in {"published_verified", "expired"}:
            continue
        if task.publish_status != "queued":
            return None
        return enqueue(db, batch=batch, operation="publish_one", shop_pk=row.shop_pk, device_serial=serial,
                       resources=["device:" + serial], video_task_id=task.id, inputs=task.snapshot,
                       logical_key=f"publish:{task.id}:{task.recovery_round}")
    return None


def advance_shop(db: Session, batch: DailyBatch, row: DailyShopRun) -> None:
    for device in (row.plan_snapshot or {}).get("devices", []):
        advance_device(db, batch, row, device["deviceSerial"])


def allowed(db: Session, batch: DailyBatch, row: DailyShopRun, action: DailyAction, now: datetime) -> bool:
    serial = action.device_serial
    if (not service.inventory_flags()[0] or batch.deleted_at or batch.phase == "complete" or row.closed_at
            or serial in row.device_blocks or not datetime.fromisoformat(batch.policy["startAt"]) <= now
            < datetime.fromisoformat(batch.policy["stopAt"]) or holds_for_action(db, action)
            or manual_device_busy(db, serial)):
        return False
    binding = db.get(DailyDeviceBinding, serial, populate_existing=True)
    if not binding or not binding.enabled or binding.deleted_at or binding.shop_pk != action.shop_pk:
        return False
    if action.operation == "precheck_device":
        return (not row.assigned_at and row.probe_deadline > now and action.input["probeRound"] == row.probe_round
                and action.input["bindingVersion"] == binding.version)
    return bool(row.assigned_at and action.input.get("planHash") == row.plan_hash)


def claim(db: Session, actor: str, params: dict) -> dict:
    owner = execution_session(db, actor, params, protocol="2")
    serial = owner.resources[0][7:]
    shop = owner.shop_pks[0]
    advisory_lock(db, f"session:{owner.id}")

    def execute() -> dict:
        query = select(DailyAction).join(DailyBatch, DailyBatch.id == DailyAction.batch_id).where(
            DailyBatch.policy["executionMode"].astext == "inventory_v2", DailyAction.device_serial == serial,
            DailyAction.shop_pk == shop, DailyAction.operation.in_(owner.operations),
            DailyAction.status.in_(["leased", "queued"])).order_by(DailyAction.created_at)
        for action in db.scalars(query):
            if action.resources != owner.resources or action.input.get("executionMode") != "inventory_v2":
                continue
            batch = db.get(DailyBatch, action.batch_id)
            row = db.get(DailyShopRun, (batch.id, shop), with_for_update=True, populate_existing=True)
            now = database_now(db)
            if not row or not allowed(db, batch, row, action, now):
                continue
            if action.status == "leased":
                if action.execution_session_id == owner.id and action.lease_expires_at > now:
                    return {"status": "action", "action": service._action_wire(action, batch)}
                continue
            if not service._claim_candidate(db, owner, action, batch, now):
                continue
            if manual_device_busy(db, serial):
                raise DailyError("DEVICE_BUSY")
            if action.operation == "publish_one":
                task = db.get(DailyVideoTask, action.video_task_id, with_for_update=True)
                if not task or task.publish_status != "queued" or task.device_serial != serial:
                    raise DailyError("TASK_NOT_QUEUED")
                task.publish_status = "sending"
            queue_event(db, actor=actor, kind="action.claimed", batch_id=batch.id, action_id=action.id,
                        payload={"ownerGeneration": action.owner_generation})
            return {"status": "action", "action": service._action_wire(action, batch), **service._time(db)}
        return {"status": "wait", "retryAfterSeconds": 10, **service._time(db)}

    return idempotent(db, actor, "inventory_claim", params, execute)


def owned(db: Session, actor: str, params: dict):
    owner = execution_session(db, actor, params, protocol="2")
    action = db.get(DailyAction, identifier(params.get("actionId")), with_for_update=True, populate_existing=True)
    if (not action or action.execution_session_id != owner.id or action.owner_generation != params.get("ownerGeneration")
            or action.resources != owner.resources or action.shop_pk not in owner.shop_pks
            or action.operation not in owner.operations or action.input.get("executionMode") != "inventory_v2"):
        raise DailyError("ACTION_OWNER_MISMATCH", 403)
    batch = db.get(DailyBatch, action.batch_id, populate_existing=True)
    row = db.get(DailyShopRun, (batch.id, action.shop_pk), populate_existing=True)
    resources = lock_resources(db, action.resources)
    now = database_now(db)
    if (action.status != "leased" or not action.lease_expires_at or action.lease_expires_at <= now
            or any(r.state != "leased" or r.action_id != action.id or r.execution_session_id != owner.id for r in resources)):
        raise DailyError("LEASE_LOST")
    return action, batch, row, owner, resources, now


def heartbeat(db: Session, actor: str, params: dict) -> dict:
    action, batch, row, owner, resources, now = owned(db, actor, params)
    action.lease_expires_at = now + timedelta(seconds=service.LEASE_SECONDS)
    owner.last_seen_at = now
    for resource in resources:
        resource.lease_expires_at = action.lease_expires_at
    return {"actionId": str(action.id), "leaseExpiresAt": action.lease_expires_at.isoformat(),
            "controlVersion": batch.control_version, "stopRequested": not allowed(db, batch, row, action, now)}
