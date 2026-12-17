"""批次暂停/恢复/作废、范围控制、人工待办（incidents）与事件读取/重试/对账。"""


from __future__ import annotations

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyEvent,
    DailyHold,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily._service_actions import _release
from tts_erp_v2.publishing.daily._service_batches import _enqueue_video
from tts_erp_v2.publishing.daily._service_common import (
    _action_wire,
    _hold_wire,
    _summary,
    _time,
    _version,
)
from tts_erp_v2.publishing.daily._service_lifecycle import _expire, advance_batch
from tts_erp_v2.publishing.daily.domain import (
    ACTIVE_ACTIONS,
    DailyError,
    identifier,
    iso,
    require_evidence,
    require_text,
)
from tts_erp_v2.publishing.daily.repository import (
    action_get,
    add_event,
    advisory_lock,
    batch_get,
    database_now,
    enqueue,
    holds_for_action,
    idempotent,
    lock_resources,
    queue_event,
    require_legacy,
)


def pause_batch(session: Session, actor: str, params: dict) -> dict:
    def execute() -> dict:
        batch = batch_get(session, params.get("batchId"))
        if batch.deleted_at is not None:
            raise DailyError("BATCH_NOT_FOUND", 404)
        if batch.phase in {"complete"}:
            raise DailyError("BATCH_TERMINAL")
        _version(params, batch.row_version)
        hold = session.scalar(select(DailyHold).where(DailyHold.kind == "user_pause", DailyHold.scope_type == "batch", DailyHold.scope_key == str(batch.id), DailyHold.status != "resolved"))
        if hold is None:
            advisory_lock(session, f"batch:{batch.id}")
            hold = DailyHold(batch_id=batch.id, kind="user_pause", scope_type="batch", scope_key=str(batch.id), created_by=actor, facts={"reason": str(params.get("reason", "USER_PAUSE"))[:500]})
            session.add(hold)
            _bump_versions(session, [batch])
            session.flush()
            add_event(session, actor=actor, kind="batch.pause_requested", batch_id=batch.id, incident_id=hold.id, payload={"controlVersion": batch.control_version})
        return _summary(session, batch)
    return idempotent(session, actor, "pause_batch", params, execute)


def resume_batch(session: Session, actor: str, params: dict) -> dict:
    def execute() -> dict:
        batch = batch_get(session, params.get("batchId"))
        if batch.deleted_at is not None:
            raise DailyError("BATCH_NOT_FOUND", 404)
        _version(params, batch.row_version)
        holds = list(session.scalars(select(DailyHold).where(DailyHold.kind == "user_pause", DailyHold.scope_type == "batch", DailyHold.scope_key == str(batch.id), DailyHold.status != "resolved")))
        for hold in holds:
            hold.status = "resolved"
            hold.resolved_at = database_now(session)
            hold.resolved_by = actor
            hold.version += 1
        if holds:
            advisory_lock(session, f"batch:{batch.id}")
            _bump_versions(session, [batch])
            add_event(session, actor=actor, kind="batch.resumed", batch_id=batch.id, payload={"remainingHoldsArePreserved": True})
            for action in session.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id, DailyAction.status == "blocked")):
                if not action.write_intent and action.result and "user_pause" in action.result.get("blockedBy", []) and action.result.get("facts", {}).get("noInFlight") is True and not holds_for_action(session, action):
                    action.status = "queued"
                    action.execution_session_id = None
                    action.permits = {}
        session.flush()
        return _summary(session, batch)
    return idempotent(session, actor, "resume_batch", params, execute)


def void_batch(session: Session, actor: str, params: dict) -> dict:
    """Soft-delete a batch that never submitted anything, freeing the day's scope.

    Voiding is reserved for batches with zero submission attempts: submitted
    evidence keeps its batch visible. Queued actions are cancelled; expired
    leases are orphaned first so their evidence is preserved. The row stays
    for audit (`batch.voided` event) but leaves all active flows.
    """
    expected = params.get("expectedVersion")
    if type(expected) is not int or expected < 1:
        raise DailyError("EXPECTED_VERSION_REQUIRED", 422)

    def execute() -> dict:
        batch = session.scalar(select(DailyBatch).where(
            DailyBatch.id == identifier(params.get("batchId"), "batchId")))
        if batch is None or batch.deleted_at is not None:
            raise DailyError("BATCH_NOT_FOUND", 404)
        require_legacy(batch)
        if expected != batch.row_version:
            raise DailyError("VERSION_CONFLICT")
        advisory_lock(session, f"batch:{batch.workflow_key}:{batch.business_date.isoformat()}")
        advisory_lock(session, f"batch:{batch.id}")
        submitted = session.scalar(select(func.count()).select_from(DailyVideoTask).where(
            DailyVideoTask.batch_id == batch.id, DailyVideoTask.submitted_at.is_not(None)))
        if submitted:
            raise DailyError("BATCH_HAS_SUBMISSIONS", 409)
        _expire(session, batch)
        # After expiry, only an unexpired lease still blocks voiding; orphaned
        # actions are finished evidence and stay on the voided batch for audit.
        active = session.scalar(select(func.count()).select_from(DailyAction).where(
            DailyAction.batch_id == batch.id, DailyAction.status.in_(["leased"])))
        if active:
            raise DailyError("BATCH_HAS_ACTIVE_ACTIONS", 409)
        queued = list(session.scalars(select(DailyAction).where(
            DailyAction.batch_id == batch.id, DailyAction.status == "queued")))
        for action in queued:
            action.status = "cancelled"
            action.result = {"outcome": "cancelled", "reasonCode": "BATCH_VOIDED"}
        batch.deleted_at = database_now(session)
        batch.row_version += 1
        session.flush()
        add_event(session, actor=actor, kind="batch.voided", batch_id=batch.id, payload={
            "businessDate": batch.business_date.isoformat(), "cancelledActions": len(queued)})
        return _summary(session, batch)

    return idempotent(session, actor, "void_batch", params, execute)


def _control_scope(params: dict) -> tuple[str, str]:
    scope = require_text(params, "scopeType")
    key = require_text(params, "scopeKey", max_length=200)
    if scope not in {"global", "shop", "device"}:
        raise DailyError("INVALID_CONTROL_SCOPE", 422)
    if scope == "global" and key != "all":
        raise DailyError("INVALID_CONTROL_SCOPE", 422)
    if scope == "shop" and (not key.isdigit() or int(key) < 1 or str(int(key)) != key):
        raise DailyError("INVALID_CONTROL_SCOPE", 422)
    return scope, key


def _scope_batches(session: Session, scope: str, key: str) -> list[DailyBatch]:
    query = select(DailyBatch).where(DailyBatch.phase != "complete", DailyBatch.deleted_at.is_(None))
    if scope != "global":
        match = DailyVideoTask.shop_pk == int(key) if scope == "shop" else DailyVideoTask.device_serial == key
        query = query.where(DailyBatch.id.in_(select(DailyVideoTask.batch_id).where(match)))
    return list(session.scalars(query.order_by(DailyBatch.id)))


def _lock_batches(session: Session, batches: list[DailyBatch]) -> None:
    """Same order as advance_batch (batch lock before row writes)."""
    for batch in batches:
        advisory_lock(session, f"batch:{batch.id}")


def _bump_versions(session: Session, batches: list[DailyBatch]) -> None:
    ids = [batch.id for batch in batches]
    if not ids:
        return
    session.execute(update(DailyBatch).where(DailyBatch.id.in_(ids)).values(
        control_version=DailyBatch.control_version + 1,
        row_version=DailyBatch.row_version + 1,
    ))
    for batch in batches:
        session.refresh(batch)


def pause_scope(session: Session, actor: str, params: dict) -> dict:
    """Admin control barrier; existing physical operations still need to stop."""
    scope, key = _control_scope(params)
    def execute() -> dict:
        batches = _scope_batches(session, scope, key)
        hold = session.scalar(select(DailyHold).where(DailyHold.kind == "user_pause", DailyHold.scope_type == scope, DailyHold.scope_key == key, DailyHold.status != "resolved"))
        if hold is None:
            _lock_batches(session, batches)
            hold = DailyHold(kind="user_pause", scope_type=scope, scope_key=key, created_by=actor, facts={"reason": str(params.get("reason", "USER_PAUSE"))[:500]})
            session.add(hold)
            _bump_versions(session, batches)
            session.flush()
            add_event(session, actor=actor, kind="scope.pause_requested", incident_id=hold.id, payload={"scopeType": scope, "scopeKey": key, "affectedBatchIds": [str(b.id) for b in batches]})
        return {"hold": _hold_wire(hold), "affectedBatchIds": [str(b.id) for b in batches], **_time(session)}
    return idempotent(session, actor, "pause_scope", params, execute)


def resume_scope(session: Session, actor: str, params: dict) -> dict:
    scope, key = _control_scope(params)
    def execute() -> dict:
        batches = _scope_batches(session, scope, key)
        hold = session.scalar(select(DailyHold).where(DailyHold.kind == "user_pause", DailyHold.scope_type == scope, DailyHold.scope_key == key, DailyHold.status != "resolved"))
        if hold is not None:
            _version(params, hold.version)
            _lock_batches(session, batches)
            hold.status = "resolved"
            hold.resolved_at = database_now(session)
            hold.resolved_by = actor
            hold.version += 1
            _bump_versions(session, batches)
            for batch in batches:
                for action in session.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id, DailyAction.status == "blocked")):
                    if not action.write_intent and action.result and "user_pause" in action.result.get("blockedBy", []) and action.result.get("facts", {}).get("noInFlight") is True and not holds_for_action(session, action):
                        action.status = "queued"
                        action.execution_session_id = None
                        action.permits = {}
            add_event(session, actor=actor, kind="scope.resumed", incident_id=hold.id, payload={"scopeType": scope, "scopeKey": key, "remainingHoldsArePreserved": True})
        session.flush()
        return {"hold": _hold_wire(hold) if hold else None, "affectedBatchIds": [str(b.id) for b in batches], **_time(session)}
    return idempotent(session, actor, "resume_scope", params, execute)


def list_incidents(session: Session, actor: str, params: dict) -> dict:
    query = select(DailyHold).where(DailyHold.kind == "captcha").order_by(DailyHold.id)
    if params.get("batchId"):
        query = query.where(DailyHold.batch_id == identifier(params["batchId"]))
    if params.get("status"):
        query = query.where(DailyHold.status == params["status"])
    if params.get("cursor"):
        query = query.where(DailyHold.id > identifier(params["cursor"]))
    limit = min(100, max(1, int(params.get("limit", 30))))
    rows = list(session.scalars(query.limit(limit + 1)))
    return {"items": [_hold_wire(h) for h in rows[:limit]], "nextCursor": str(rows[limit - 1].id) if len(rows) > limit else None, **_time(session)}


def _incident_pair(session: Session, params: dict) -> tuple[DailyHold, DailyBatch]:
    """Read a captcha incident without a row lock; optimistic version check.

    Callers run under ``idempotent()``, which holds the global
    ``daily:event-stream`` advisory lock, so a row lock here was redundant.
    The ``hold.version`` check in ``_version`` is the optimistic guard against
    a stale request payload.
    """
    hid = identifier(params.get("incidentId", params.get("holdId")), "incidentId")
    initial = session.get(DailyHold, hid)
    if initial is None or initial.kind != "captcha" or initial.batch_id is None:
        raise DailyError("INCIDENT_NOT_FOUND", 404)
    batch = session.get(DailyBatch, initial.batch_id, with_for_update=True)
    hold = session.scalar(select(DailyHold).where(DailyHold.id == hid).with_for_update().execution_options(populate_existing=True))
    assert hold is not None
    if batch.policy.get("executionMode") == "inventory_v2" and type(params.get("rowVersion", params.get("expectedVersion"))) is not int:
        raise DailyError("EXPECTED_VERSION_REQUIRED", 422)
    _version(params, hold.version)
    if hold.status == "resolved":
        raise DailyError("INCIDENT_ALREADY_RESOLVED")
    return hold, batch


def _incident_access(session: Session, actor: str, params: dict) -> None:
    from .inventory_read import visible
    hold = session.get(DailyHold, identifier(params.get("incidentId", params.get("holdId")), "incidentId"))
    if hold and hold.source_action_id:
        source = session.get(DailyAction, hold.source_action_id)
        if source and source.input.get("executionMode") == "inventory_v2" and source.shop_pk not in visible(session, actor):
            raise DailyError("SHOP_SCOPE_FORBIDDEN", 403)


def acknowledge_incident(session: Session, actor: str, params: dict) -> dict:
    _incident_access(session, actor, params)
    def execute() -> dict:
        hold, batch = _incident_pair(session, params)
        if hold.status == "awaiting_human":
            hold.acknowledged_by = actor
            hold.version += 1
            add_event(session, actor=actor, kind="human.acknowledged", batch_id=batch.id, incident_id=hold.id, payload={"incidentId": str(hold.id)})
        return {**_hold_wire(hold), **_time(session)}
    return idempotent(session, actor, "acknowledge_incident", params, execute)


def request_recheck(session: Session, actor: str, params: dict) -> dict:
    _incident_access(session, actor, params)
    def execute() -> dict:
        hold, batch = _incident_pair(session, params)
        if params.get("controlReturned") is not True:
            raise DailyError("HUMAN_CONTROL_NOT_RETURNED", 422)
        if hold.recheck_action_id is not None:
            existing = session.get(DailyAction, hold.recheck_action_id)
            if existing and existing.status in {"queued", *ACTIVE_ACTIONS}:
                return {**_hold_wire(hold), **_time(session)}
        source = session.get(DailyAction, hold.source_action_id)
        if source is None:
            raise DailyError("INCIDENT_SOURCE_MISSING")
        extras = {}
        if batch.policy.get("executionMode") == "inventory_v2":
            from .repository import manual_device_busy
            if manual_device_busy(session, hold.scope_key):
                raise DailyError("HUMAN_CONTROL_NOT_RETURNED")
            extras = {"executionMode": "inventory_v2", "expectedAccount": source.input.get("expectedAccount"),
                      "planHash": source.input.get("planHash")}
        hold.status = "resolution_check_requested"
        hold.requested_by = actor
        hold.version += 1
        action = enqueue(session, batch=batch, operation="verify_human_resolution", logical_key=f"human:{hold.id}:{hold.version}", shop_pk=source.shop_pk, device_serial=hold.scope_key, resources=[f"device:{hold.scope_key}"], inputs={**extras, "incidentId": str(hold.id), "incidentVersion": hold.version, "deviceSerial": hold.scope_key})
        hold.recheck_action_id = action.id
        add_event(session, actor=actor, kind="human.recheck_requested", batch_id=batch.id, incident_id=hold.id, payload={"incidentId": str(hold.id), "actionId": str(action.id), "rowVersion": hold.version})
        return {**_hold_wire(hold), **_time(session)}
    return idempotent(session, actor, "request_recheck", params, execute)


def read_events(session: Session, actor: str, params: dict) -> dict:
    advisory_lock(session, "event-stream")
    from .inventory_read import visible
    shops = visible(session, actor)
    v2 = select(DailyBatch.id).where(DailyBatch.policy["executionMode"].astext == "inventory_v2")
    query = select(DailyEvent).where(or_(DailyEvent.batch_id.is_(None), DailyEvent.batch_id.not_in(v2),
        DailyEvent.action_id.in_(select(DailyAction.id).where(DailyAction.shop_pk.in_(shops))),
        DailyEvent.payload["shopPk"].astext.in_([str(k) for k in shops]))).order_by(DailyEvent.id)
    try:
        raw_cursor = params.get("cursor")
        cursor = 0 if raw_cursor is None else int(raw_cursor)
        raw_limit = params.get("limit")
        limit = min(100, max(1, 50 if raw_limit is None else int(raw_limit)))
    except (ValueError, TypeError) as exc:
        raise DailyError("INVALID_CURSOR", 422) from exc
    query = query.where(DailyEvent.id > cursor)
    if params.get("batchId"):
        query = query.where(DailyEvent.batch_id == identifier(params["batchId"]))
    rows = list(session.scalars(query.limit(limit)))
    return {"items": [{"eventId": e.id, "kind": e.kind, "batchId": str(e.batch_id) if e.batch_id else None, "actionId": str(e.action_id) if e.action_id else None, "incidentId": str(e.incident_id) if e.incident_id else None, "payload": e.payload, "createdAt": iso(e.created_at)} for e in rows], "nextCursor": str(rows[-1].id) if rows else str(cursor), **_time(session)}


def retry_eligible(session: Session, actor: str, params: dict) -> dict:
    def execute() -> dict:
        batch = batch_get(session, params.get("batchId"))
        _version(params, batch.row_version)
        advance_batch(session, batch.id)
        return _summary(session, batch)
    return idempotent(session, actor, "retry_eligible", params, execute)


def reconcile_action(session: Session, actor: str, params: dict) -> dict:
    """Operator evidence gate; API exposes this only to the recovery role/readwrite."""
    from .dispatch_v2 import reconcile
    target = session.get(DailyAction, identifier(params.get("actionId")))
    if target and target.input.get("executionMode") == "inventory_v2":
        return reconcile(session, actor, params)

    def execute() -> dict:
        action, batch = action_get(session, params.get("actionId"))
        if action.status not in {"orphaned", "blocked", "settled"}:
            raise DailyError("ACTION_NOT_RECOVERABLE")
        facts = params.get("facts", {})
        if not all(facts.get(k) is True for k in ("executorStopped", "noInFlight", "controlReturned")):
            raise DailyError("OLD_EXECUTOR_NOT_PROVEN_STOPPED")
        require_evidence(params)
        resources = lock_resources(session, action.resources)
        if action.status == "settled" and not any(r.action_id == action.id and r.state == "quarantined" for r in resources):
            raise DailyError("ACTION_ALREADY_SETTLED")
        if any(r.action_id not in {None, action.id} for r in resources):
            raise DailyError("RESOURCE_OWNED_BY_OTHER_ACTION")
        _release(session, action)
        if action.operation == "verify_human_resolution":
            hold = session.get(DailyHold, identifier(action.input["incidentId"]))
            if hold is None or hold.status != "resolution_check_requested" or hold.version != action.input["incidentVersion"]:
                action.status = "cancelled"
            elif not holds_for_action(session, action):
                action.status = "queued"
                action.execution_session_id = None
                action.permits = {}
            else:
                action.status = "blocked"
        elif action.operation == "verify_submission" and not action.write_intent and action.video_task_id and (video := session.get(DailyVideoTask, action.video_task_id)) is not None and video.publish_status == "published_verified" and video.platform_video_id:
            # The operator has now proven the old observer stopped. Its video
            # already has authoritative identity, so repeating a lost local
            # run receipt would add no evidence and can never unblock it.
            action.status = "cancelled"
            action.result = {**(action.result or {}), "supersededByPlatformVideoId": video.platform_video_id, "reconciledEvidenceRefs": params["evidenceRefs"]}
        elif action.write_intent and action.video_task_id:
            video = session.get(DailyVideoTask, action.video_task_id)
            assert video is not None
            verify = "verify_submission"
            _enqueue_video(session, batch, video, verify, suffix=str(action.id))
            action.status = "settled"
        elif not holds_for_action(session, action):
            # No write permit existed and a human proved the old executor stopped.
            # Resume the same logical action/generation, never refresh its budget.
            action.status = "queued"
            action.execution_session_id = None
            action.permits = {}
        else:
            action.status = "blocked"
        queue_event(session, actor=actor, kind="action.reconciled", batch_id=batch.id, action_id=action.id, payload={"evidenceRefs": params["evidenceRefs"], "writeIntent": action.write_intent})
        return {"action": _action_wire(action, batch), **_time(session)}
    return idempotent(session, actor, "reconcile_action", params, execute)
