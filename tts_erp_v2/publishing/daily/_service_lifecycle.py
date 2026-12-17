"""执行会话注册、批次阶段推进（advance/sweep）、过期与领取窗口/店铺预检判断。"""


from __future__ import annotations

import hashlib
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyExecutionSession,
    DailyExecutorGrant,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily._service_common import _time, _videos, inventory_flags
from tts_erp_v2.publishing.daily.domain import (
    MAX_RECOVERY_ROUNDS,
    OPERATIONS,
    DailyError,
    identifier,
    require_text,
)
from tts_erp_v2.publishing.daily.repository import (
    add_event,
    advisory_lock,
    database_now,
    enqueue,
    idempotent,
    lock_resources,
    try_advisory_lock,
    worker_scope,
)


def register_execution_session(session: Session, actor: str, params: dict) -> dict:
    token = require_text(params, "sessionToken", max_length=1000)
    if len(token) < 32:
        raise DailyError("SESSION_TOKEN_TOO_SHORT", 422)
    protocol = str(params.get("protocolVersion", "1"))
    if protocol not in {"1", "2"}:
        raise DailyError("UNSUPPORTED_PROTOCOL_VERSION", 422)
    grant = session.get(DailyExecutorGrant, actor, populate_existing=True, with_for_update={"read": True})
    if not grant or not grant.enabled:
        raise DailyError("EXECUTOR_GRANT_REQUIRED", 403)
    resources, operations, shops = (params.get(k, []) for k in ("resources", "operations", "shopPks"))
    if not all(isinstance(v, list) for v in (resources, operations, shops)):
        raise DailyError("INVALID_EXECUTOR_SCOPE", 422)
    if any(not isinstance(v, str) for v in resources + operations) or any(type(v) is not int for v in shops):
        raise DailyError("INVALID_EXECUTOR_SCOPE", 422)
    if protocol == "2":
        if not inventory_flags()[0]:
            raise DailyError("INVENTORY_DISABLED", 403)
        worker_scope(session, grant, resources, shops)
    elif any(r.startswith("daily-shop:") for r in resources) or not set(resources).issubset(grant.resources):
        raise DailyError("EXECUTOR_SCOPE_FORBIDDEN", 403)
    if not set(operations).issubset(grant.operations) or not set(shops).issubset(grant.shop_pks):
        raise DailyError("EXECUTOR_SCOPE_FORBIDDEN", 403)
    if not resources or not operations or not shops or not set(operations).issubset(OPERATIONS):
        raise DailyError("EMPTY_OR_UNSUPPORTED_EXECUTOR_SCOPE", 422)
    previous = session.scalar(select(DailyExecutionSession).where(
        DailyExecutionSession.actor == actor, DailyExecutionSession.request_id == params.get("requestId")))
    if previous and previous.grant_version != grant.version:
        raise DailyError("EXECUTOR_GRANT_REVOKED", 403)

    def execute() -> dict:
        row = DailyExecutionSession(
            actor=actor, request_id=params["requestId"], token_hash=hashlib.sha256(token.encode()).hexdigest(),
            client_instance=require_text(params, "clientInstance"), protocol_version=protocol,
            resources=sorted(set(resources)), operations=sorted(set(operations)), shop_pks=sorted(set(shops)), grant_version=grant.version,
        )
        session.add(row)
        session.flush()
        return {"executionSessionId": str(row.id), "resources": row.resources, "operations": row.operations, "shopPks": row.shop_pks, "heartbeatSeconds": 10, **_time(session)}

    return idempotent(session, actor, "register_execution_session", params, execute)


def _expire(session: Session, batch: DailyBatch) -> None:
    if "executionMode" in batch.policy:
        from .dispatch_v2 import expire
        expire(session, batch)
        return
    now = database_now(session)
    expired = list(session.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id, DailyAction.status.in_(["leased"]), DailyAction.lease_expires_at <= now)))
    if not expired:
        return
    now = database_now(session)
    for action in expired:
        # Conditional status change: a concurrent finish may have settled this
        # action after our snapshot, and must not be overwritten back to orphaned.
        changed = session.execute(update(DailyAction).where(
            DailyAction.id == action.id,
            DailyAction.status.in_(["leased"]),
            DailyAction.lease_expires_at <= now,
        ).values(status="orphaned")).rowcount
        if changed != 1:
            continue
        session.refresh(action)
        # Resources last, in sorted-key order: the same order claim uses, so two
        # transactions can never hold one row and wait for the other's.
        for resource in lock_resources(session, action.resources):
            if resource.action_id == action.id:
                resource.state = "quarantined"
        if action.video_task_id:
            video = session.get(DailyVideoTask, action.video_task_id)
            if video is not None and action.operation == "publish_one":
                # Same rule as `finish_action`: without a submit permit the
                # phone never reached the platform, so the video stays retryable.
                if action.write_intent:
                    video.publish_status = "unknown"
                else:
                    video.publish_status = "failed_unsubmitted"
                    video.last_error = "LEASE_EXPIRED"
        add_event(session, actor="system", kind="action.orphaned", batch_id=batch.id, action_id=action.id, payload={"writeIntent": action.write_intent})


def _open_publish_window(session: Session, batch: DailyBatch) -> bool:
    now = database_now(session).astimezone(ZoneInfo(batch.timezone))
    return now.date() == batch.business_date and now.strftime("%H:%M") < batch.policy.get("cutoff", "23:30")


def _publish_window_expired(session: Session, batch: DailyBatch) -> bool:
    now = database_now(session).astimezone(ZoneInfo(batch.timezone))
    return now.date() > batch.business_date or (now.date() == batch.business_date and now.strftime("%H:%M") >= batch.policy.get("cutoff", "23:30"))


def advance_batch_id(session: Session, batch_id) -> bool:
    """Best-effort stage advancement in its own transaction (no waiting)."""
    try:
        return advance_batch(session, identifier(batch_id, "batchId"), wait=False)
    except DailyError:
        return False


def advance_batch(session: Session, batch_id, *, wait: bool = True) -> bool:
    """Run expiry and stage advancement under a per-batch lock.

    Serializes only one batch; different stores and batches proceed in
    parallel. ``wait=False`` lets an idle claimer skip instead of queueing.
    """
    key = f"batch:{batch_id}"
    if wait:
        advisory_lock(session, key)
    elif not try_advisory_lock(session, key):
        return False
    batch = session.get(DailyBatch, batch_id)
    if batch is None or batch.deleted_at is not None:
        return False
    _expire(session, batch)
    _advance(session, batch)
    return True


def sweep_active_batches(session: Session, *, limit: int = 20) -> int:
    """Advance batches nobody is polling.

    Lease expiry, cutoff cancellation and closeout only happen inside
    ``_advance``. Without a periodic caller they wait for the next device poll,
    so a fleet that stops overnight leaves phones "executing" and batches open.
    """
    ids = list(session.scalars(select(DailyBatch.id).where(
        DailyBatch.phase != "complete",
        DailyBatch.deleted_at.is_(None),
    ).order_by(DailyBatch.business_date, DailyBatch.id).limit(limit)))
    return sum(1 for batch_id in ids if advance_batch(session, batch_id, wait=False))


def _advance(session: Session, batch: DailyBatch) -> None:
    """Close out the day without any frozen plan.

    Publishing hosts declare each video when they start it, so the batch only
    tracks runs, their per-device closeouts, and terminal bookkeeping. Nothing
    here invents work or decides what should have been published.
    """
    if "executionMode" in batch.policy:
        from .dispatch_v2 import sweep
        sweep(session, batch)
        return
    if batch.phase == "complete" or batch.deleted_at is not None:
        return
    actions = list(session.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id)))
    if batch.phase == "planned" and any(a.status != "queued" for a in actions):
        batch.phase = "publishing"
        batch.row_version += 1
    expired = _publish_window_expired(session, batch)
    if expired:
        for action in actions:
            if action.status != "queued" or action.operation not in {"precheck_device", "publish_one", "publish_device"}:
                continue
            changed = session.execute(update(DailyAction).where(
                DailyAction.id == action.id, DailyAction.status == "queued",
            ).values(status="cancelled", result={"outcome": "failed_unsubmitted",
                                                  "reasonCode": "PUBLISH_WINDOW_CLOSED"})).rowcount
            if changed != 1:
                continue
            video = session.get(DailyVideoTask, action.video_task_id) if action.video_task_id else None
            if video is not None and video.publish_status in {"sending", "planned"}:
                video.publish_status = "failed_unsubmitted"
                video.last_error = "PUBLISH_WINDOW_CLOSED"
    for run in (a for a in actions if a.operation == "publish_device"):
        if run.status != "settled" or not run.device_serial:
            continue
        if any(a.operation == "closeout_device" and a.device_serial == run.device_serial for a in actions):
            continue
        serial_runs = [a for a in actions if a.operation == "publish_device"
                       and a.device_serial == run.device_serial]
        retryable = (not expired and len(serial_runs) <= MAX_RECOVERY_ROUNDS
                     and ((run.result or {}).get("outcome") == "unknown"
                          or any(int((run.result or {}).get("facts", {}).get(key) or 0)
                                 for key in ("failed", "unknown"))))
        if retryable:
            # A retry run will reopen the phone; close it out only at the end.
            continue
        precheck = next((a for a in actions if a.operation == "precheck_device"
                         and a.device_serial == run.device_serial and a.result), None)
        originals = (precheck.result or {}).get("facts", {}).get("screenOriginals") if precheck else None
        enqueue(session, batch=batch, operation="closeout_device",
                logical_key=f"closeout:{batch.id}:{run.device_serial}", shop_pk=run.shop_pk,
                device_serial=run.device_serial, resources=[f"device:{run.device_serial}"],
                inputs={"deviceSerial": run.device_serial, "screenOriginals": originals, "noInFlight": True})
    session.flush()
    actions = list(session.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id)))
    runs = [a for a in actions if a.operation == "publish_device"]
    unsettled = [a for a in actions if a.status in {"queued", "leased", "blocked", "orphaned"}]
    closeouts = [a for a in actions if a.operation == "closeout_device"]
    videos = _videos(session, batch)
    unfinished = any(v.publish_status in {"failed_unsubmitted", "unknown"} for v in videos)
    finished = bool(runs) and not unsettled
    closed_by_cutoff = bool(expired) and not unsettled
    closed_by_devices = (finished and not unfinished and bool(closeouts)
                         and all(a.status == "settled" for a in closeouts))
    if closed_by_cutoff or closed_by_devices:
        batch.phase = "complete"
        batch.row_version += 1
    session.flush()


def _store_precondition_passed(session: Session, batch: DailyBatch, shop_pk: int,
                               passes: dict | None = None, serial: str | None = None) -> bool:
    """Device readiness. A serial scopes the check to that phone's own precheck."""
    key = (batch.id, shop_pk, serial)
    if passes is not None and key in passes:
        return passes[key]
    query = select(DailyAction).where(
        DailyAction.batch_id == batch.id, DailyAction.shop_pk == shop_pk,
        DailyAction.operation == "precheck_device")
    if serial:
        query = query.where(DailyAction.device_serial == serial)
    prechecks = list(session.scalars(query))
    passed = bool(prechecks) and all(
        a.status == "settled" and a.result and a.result.get("outcome") == "precheck_passed"
        for a in prechecks)
    if passes is not None:
        passes[key] = passed
    return passed
