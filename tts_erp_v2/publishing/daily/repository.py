"""Short PostgreSQL transactions and resource fencing for daily work.

The caller commits. Lock order is event-stream -> command -> batch -> action ->
sorted resources. The short event-stream lock makes sequence cursors commit-
ordered; database sequences alone cannot provide that guarantee. Never hold a
database transaction during phone I/O.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyCommand,
    DailyDeviceBinding,
    DailyDeviceControlLease,
    DailyEvent,
    DailyEventOutbox,
    DailyExecutionSession,
    DailyExecutorGrant,
    DailyHold,
    DailyResourceLease,
)
from tts_erp_v2.db.models.publishing_legacy import VideoPublishAttempt, VideoPublishTask
from tts_erp_v2.publishing.daily.domain import (
    DailyError,
    canonical_hash,
    identifier,
    require_text,
)
from tts_erp_v2.publishing.device_lock import _lock_device_slot, try_lock_device_slot


def database_now(session: Session) -> datetime:
    result = session.scalar(select(func.clock_timestamp()))
    if result is None:
        raise DailyError("DATABASE_CLOCK_UNAVAILABLE", 503)
    return result


def advisory_lock(session: Session, key: str) -> None:
    number = int.from_bytes(hashlib.sha256(("daily:" + key).encode()).digest()[:8], "big", signed=True)
    session.execute(select(func.pg_advisory_xact_lock(number)))


def try_advisory_lock(session: Session, key: str) -> bool:
    number = int.from_bytes(hashlib.sha256(("daily:" + key).encode()).digest()[:8], "big", signed=True)
    return bool(session.scalar(select(func.pg_try_advisory_xact_lock(number))))


def lock_event_stream(session: Session) -> None:
    """Acquire before any other daily write locks; held until caller commits."""
    advisory_lock(session, "event-stream")


def idempotent(session: Session, actor: str, operation: str, params: dict, execute: Callable[[], dict]) -> dict:
    request_id = require_text(params, "requestId", max_length=200)
    digest = canonical_hash(params)
    # The event stream is no longer locked here: audit events go through the
    # outbox, and only synchronous event writers take that lock inside add_event.
    advisory_lock(session, f"command:{actor}:{operation}:{request_id}")
    prior = session.scalar(select(DailyCommand).where(
        DailyCommand.actor == actor, DailyCommand.operation == operation, DailyCommand.request_id == request_id,
    ))
    if prior:
        if prior.payload_hash != digest:
            raise DailyError("IDEMPOTENCY_CONFLICT")
        return prior.response
    response = execute()
    session.add(DailyCommand(actor=actor, operation=operation, request_id=request_id, payload_hash=digest, response=response))
    session.flush()
    return response


def require_legacy(batch: DailyBatch) -> None:
    if "executionMode" in batch.policy:
        raise DailyError("EXECUTION_MODE_CONFLICT")


def batch_get(session: Session, value: Any) -> DailyBatch:
    # Plain read: every command runs under idempotent()'s global
    # ``daily:event-stream`` advisory lock (the same lock claim_work's sweep
    # takes), so command and sweep writes are already serialized; the former
    # FOR UPDATE row lock was redundant and only added lock wait.
    row = session.scalar(select(DailyBatch).where(DailyBatch.id == identifier(value, "batchId")).execution_options(populate_existing=True))
    if row is None:
        raise DailyError("BATCH_NOT_FOUND", 404)
    require_legacy(row)
    return row


def action_get(session: Session, value: Any, *, for_update: bool = False) -> tuple[DailyAction, DailyBatch]:
    action_id = identifier(value, "actionId")
    batch_id = session.scalar(select(DailyAction.batch_id).where(DailyAction.id == action_id))
    if batch_id is None:
        raise DailyError("ACTION_NOT_FOUND", 404)
    batch = batch_get(session, batch_id)
    # Callers that mutate the action (finish, authorize, reconcile) take the row
    # lock explicitly; concurrent commands are no longer serialized globally.
    query = select(DailyAction).where(DailyAction.id == action_id)
    if for_update:
        query = query.with_for_update()
    action = session.scalar(query.execution_options(populate_existing=True))
    assert action is not None
    return action, batch


def worker_scope(session: Session, grant: DailyExecutorGrant, resources: list, shops: list) -> None:
    if len(resources) != 1 or len(shops) != 1 or not isinstance(resources[0], str) or not resources[0].startswith("device:"):
        raise DailyError("SINGLE_DEVICE_REQUIRED", 422)
    shop, resource = shops[0], resources[0]
    if type(shop) is not int or shop not in grant.shop_pks or not {resource, f"daily-shop:{shop}"}.intersection(grant.resources):
        raise DailyError("EXECUTOR_SCOPE_FORBIDDEN", 403)
    binding = session.get(DailyDeviceBinding, resource[7:], populate_existing=True, with_for_update={"read": True})
    if not binding or binding.deleted_at or not binding.enabled or binding.shop_pk != shop:
        raise DailyError("EXECUTOR_SCOPE_CHANGED", 403)


def execution_session(session: Session, actor: str, params: dict, *, protocol: str = "1") -> DailyExecutionSession:
    row = session.get(DailyExecutionSession, identifier(params.get("executionSessionId"), "executionSessionId"))
    token = params.get("sessionToken")
    if row is None or row.actor != actor or not isinstance(token, str) or not hmac.compare_digest(row.token_hash, hashlib.sha256(token.encode()).hexdigest()):
        raise DailyError("EXECUTION_SESSION_FORBIDDEN", 403)
    if row.protocol_version != protocol:
        raise DailyError("EXECUTOR_PROTOCOL_MISMATCH", 403)
    grant = session.get(DailyExecutorGrant, actor, populate_existing=True)
    if grant is None or not grant.enabled or grant.version != row.grant_version:
        raise DailyError("EXECUTOR_GRANT_REVOKED", 403)
    if protocol == "2":
        worker_scope(session, grant, row.resources, row.shop_pks)
    if (protocol == "1" and not set(row.resources).issubset(grant.resources)) or not set(row.operations).issubset(grant.operations) or not set(row.shop_pks).issubset(grant.shop_pks):
        raise DailyError("EXECUTOR_SCOPE_CHANGED", 403)
    return row


def lock_resources(session: Session, keys: list[str], *, wait: bool = True) -> list[DailyResourceLease] | None:
    rows = []
    for key in sorted(set(keys)):
        # Manual claim/cleanup uses this same transaction advisory lock.
        if key.startswith("device:"):
            serial = key.removeprefix("device:")
            if wait:
                _lock_device_slot(session, serial)
            elif not try_lock_device_slot(session, serial):
                return None
        else:
            if wait:
                advisory_lock(session, "resource:" + key)
            elif not try_advisory_lock(session, "resource:" + key):
                return None
        session.execute(insert(DailyResourceLease).values(resource_key=key, state="idle").on_conflict_do_nothing())
        query = select(DailyResourceLease).where(DailyResourceLease.resource_key == key)
        if not wait:
            query = query.with_for_update(skip_locked=True)
        else:
            query = query.with_for_update()
        row = session.scalar(query.execution_options(populate_existing=True))
        if row is None:
            # Only reachable with wait=False: another transaction owns the row.
            return None
        rows.append(row)
    return rows


def device_binding_map(session: Session) -> dict[str, tuple[int, bool]]:
    """serial -> (shop_pk, enabled) for every live authoritative binding."""
    rows = session.execute(select(
        DailyDeviceBinding.device_serial, DailyDeviceBinding.shop_pk, DailyDeviceBinding.enabled,
    ).where(DailyDeviceBinding.deleted_at.is_(None))).all()
    return {serial: (shop_pk, enabled) for serial, shop_pk, enabled in rows}


def manual_busy_serials(session: Session, serials: list[str]) -> set[str]:
    """Expired manual leases do not prove a physical operation has stopped."""
    query = select(VideoPublishTask.target_device_serial).where(
        VideoPublishTask.target_device_serial.in_(serials),
        (VideoPublishTask.status == "running")
        | VideoPublishTask.device_cleanup_status.in_(["pending", "failed"])
        | VideoPublishTask.cleanup_lease_owner.is_not(None)
        | select(VideoPublishAttempt.id).where(
            VideoPublishAttempt.task_id == VideoPublishTask.id,
            VideoPublishAttempt.status.in_(["created", "submitting", "queued", "running", "unknown"]),
        ).exists(),
    ).distinct()
    return {item for item in session.scalars(query) if item is not None}


def manual_task_busy(session: Session, serial: str) -> bool:
    return serial in manual_busy_serials(session, [serial])


def active_device_control(session: Session, serial: str) -> DailyDeviceControlLease | None:
    """Return the unexpired browser-control holder for this device, if any."""
    now = database_now(session)
    return session.scalar(select(DailyDeviceControlLease).where(
        DailyDeviceControlLease.device_serial == serial,
        DailyDeviceControlLease.expires_at > now,
    ))


def maintenance(session: Session, serial: str, owner=None) -> bool:
    return bool(session.scalar(text("""
        SELECT 1 FROM publishing.agent_maintenance WHERE serial=:serial
        AND agent_id IS DISTINCT FROM CAST(:owner AS uuid) AND expires_at>clock_timestamp()
    """), {"serial":serial,"owner":owner}))


def manual_device_busy(session: Session, serial: str) -> bool:
    """Legacy manual publishing or an active browser-control session owns it."""
    return maintenance(session, serial) or manual_task_busy(session, serial) or active_device_control(session, serial) is not None


def holds_for_action(session: Session, action: DailyAction) -> list[DailyHold]:
    rows = list(session.scalars(select(DailyHold).where(DailyHold.status != "resolved")))
    result = []
    for hold in rows:
        applies = (
            hold.scope_type == "global"
            or hold.scope_type == "batch" and hold.scope_key == str(action.batch_id)
            or hold.scope_type == "shop" and hold.scope_key == str(action.shop_pk)
            or hold.scope_type == "device" and hold.scope_key == action.device_serial
        )
        if not applies:
            continue
        # Human resolution is a narrowly scoped read-only exception to this
        # exact captcha; user/global pauses remain in force for normal work.
        if action.operation == "verify_human_resolution" and hold.kind == "captcha" and str(hold.id) == action.input.get("incidentId") and hold.version == action.input.get("incidentVersion"):
            continue
        # A user pause blocks publication, but must not deadlock observation of
        # a manually resolved captcha. It is not cleared by that observation.
        if action.operation == "verify_human_resolution" and hold.kind == "user_pause" and hold.scope_type == "batch" and hold.scope_key == str(action.batch_id):
            continue
        result.append(hold)
    return result


def own_action(session: Session, actor: str, params: dict, *, allow_ended: bool = False, for_update: bool = False) -> tuple[DailyAction, DailyBatch, DailyExecutionSession]:
    owner = execution_session(session, actor, params)
    action, batch = action_get(session, params.get("actionId"), for_update=for_update)
    if action.execution_session_id != owner.id or action.owner_generation != params.get("ownerGeneration"):
        raise DailyError("ACTION_OWNER_MISMATCH", 403)
    if not allow_ended and (action.status != "leased" or action.lease_expires_at is None or action.lease_expires_at <= database_now(session)):
        raise DailyError("LEASE_LOST")
    return action, batch, owner


def add_event(session: Session, *, actor: str, kind: str, payload: dict, batch_id: UUID | None = None, action_id: UUID | None = None, incident_id: UUID | None = None, event_key: str | None = None, sequence: int | None = None, notify: bool = False) -> DailyEvent:
    lock_event_stream(session)
    row = DailyEvent(
        event_key=event_key or str(uuid4()), actor=actor, kind=kind, payload=payload,
        batch_id=batch_id, action_id=action_id, incident_id=incident_id, sequence=sequence,
        notification_state="pending" if notify else "none",
    )
    session.add(row)
    session.flush()
    return row


def queue_event(session: Session, *, actor: str, kind: str, payload: dict, batch_id: UUID | None = None, action_id: UUID | None = None, incident_id: UUID | None = None, event_key: str | None = None, sequence: int | None = None) -> DailyEventOutbox:
    """Append an audit event without the ordered-stream lock.

    The business transaction stays independent; ``drain_events`` assigns the
    stream identity after commit.
    """
    row = DailyEventOutbox(
        event_key=event_key or str(uuid4()), actor=actor, kind=kind, payload=payload,
        batch_id=batch_id, action_id=action_id, incident_id=incident_id, sequence=sequence,
    )
    session.add(row)
    session.flush()
    return row


def drain_events(session: Session, *, limit: int = 200) -> int:
    """Move queued audit events into the ordered stream. Caller commits.

    Holding the stream lock only for this copy keeps id order equal to commit
    order, which is the whole contract ``GET /events?cursor=`` relies on.
    """
    lock_event_stream(session)
    rows = list(session.scalars(select(DailyEventOutbox).where(
        DailyEventOutbox.published_at.is_(None),
    ).order_by(DailyEventOutbox.id).limit(limit).with_for_update(skip_locked=True)))
    if not rows:
        return 0
    now = database_now(session)
    for row in rows:
        session.add(DailyEvent(
            batch_id=row.batch_id, action_id=row.action_id, incident_id=row.incident_id,
            event_key=row.event_key, sequence=row.sequence, kind=row.kind, actor=row.actor,
            payload=row.payload, notification_state=row.notification_state, created_at=row.created_at,
        ))
        row.published_at = now
    session.flush()
    return len(rows)


def enqueue(session: Session, *, batch: DailyBatch, operation: str, logical_key: str, shop_pk: int, resources: list[str], inputs: dict, device_serial: str | None = None, video_task_id: UUID | None = None) -> DailyAction:
    existing = session.scalar(select(DailyAction).where(DailyAction.logical_key == logical_key))
    if existing is not None:
        return existing
    row = DailyAction(
        batch_id=batch.id, operation=operation, logical_key=logical_key,
        shop_pk=shop_pk, device_serial=device_serial, resources=sorted(set(resources)),
        input=inputs, input_hash=canonical_hash(inputs), video_task_id=video_task_id,
        status="queued", control_version=batch.control_version,
    )
    session.add(row)
    session.flush()
    return row
