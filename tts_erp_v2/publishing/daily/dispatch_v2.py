"""Lease a single device action. The shop assignment is never recomputed here."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyDeviceBinding,
    DailyExecutionSession,
    DailyInventoryItem,
    DailyShopRun,
    DailyVideoTask,
)

from . import service
from .domain import DailyError, identifier
from .repository import (
    advisory_lock,
    database_now,
    enqueue,
    execution_session,
    holds_for_action,
    idempotent,
    lock_resources,
    manual_device_busy,
    queue_event,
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
        if task.publish_status in {"published_verified", "expired", "unknown", "submitted_unconfirmed"}:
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
            or serial in row.device_blocks or (action.operation != "closeout_device"
            and not datetime.fromisoformat(batch.policy["startAt"]) <= now < datetime.fromisoformat(batch.policy["stopAt"])) or holds_for_action(db, action)
            or manual_device_busy(db, serial)):
        return False
    binding = db.get(DailyDeviceBinding, serial, populate_existing=True)
    if not binding or not binding.enabled or binding.deleted_at or binding.shop_pk != action.shop_pk:
        return False
    if action.operation == "verify_submission" and now < datetime.fromisoformat(action.input["notBefore"]):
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

def authorize(db: Session, actor: str, params: dict) -> dict:
    from uuid import uuid4

    from .domain import validate_step

    action, batch, row, _, _, now = owned(db, actor, params)
    step = params.get("stepId")
    validate_step(action.operation, step, params.get("inputHash"), action.input_hash)
    if (params.get("controlVersion") != batch.control_version or action.control_version != batch.control_version
            or not allowed(db, batch, row, action, now)):
        raise DailyError("CONTROL_VERSION_CHANGED")
    facts = action.result or {}
    if step == "prepare" and not facts.get("ensure_accountFacts"):
        raise DailyError("ACCOUNT_PROOF_REQUIRED")
    if step == "submit":
        if not service.inventory_flags()[1] or not facts.get("prepareFacts"):
            raise DailyError("SUBMIT_DISABLED_OR_NOT_PREPARED")
        if action.write_intent:
            raise DailyError("SUBMIT_ALREADY_AUTHORIZED")

    def execute() -> dict:
        if step in action.permits:
            raise DailyError("STEP_ALREADY_AUTHORIZED")
        expiry = min(now + timedelta(seconds=5 if step == "submit" else 15), action.lease_expires_at,
                     datetime.fromisoformat(batch.policy["stopAt"]) if step != "closeout" else action.lease_expires_at)
        grant = {"granted": True, "stepId": step, "actionId": str(action.id), "ownerGeneration": action.owner_generation,
                 "controlVersion": batch.control_version, "grantId": str(uuid4()), "serverNow": now.isoformat(),
                 "expiresAt": expiry.isoformat()}
        action.permits = {**action.permits, step: grant}
        if step == "submit":
            action.write_intent = True
        queue_event(db, actor=actor, kind="action.step_authorized", batch_id=batch.id, action_id=action.id, payload=grant)
        return grant

    return idempotent(db, actor, "inventory_authorize", params, execute)


def event(db: Session, actor: str, params: dict) -> dict:
    from .allocation import username_key
    from .domain import require_text

    owner = execution_session(db, actor, params, protocol="2")
    action = db.get(DailyAction, identifier(params.get("actionId")), with_for_update=True, populate_existing=True)
    if (not action or action.execution_session_id != owner.id or action.owner_generation != params.get("ownerGeneration")
            or action.resources != owner.resources or action.shop_pk not in owner.shop_pks):
        raise DailyError("ACTION_OWNER_MISMATCH", 403)
    batch = db.get(DailyBatch, action.batch_id)
    now = database_now(db)
    late = action.status != "leased" or not action.lease_expires_at or action.lease_expires_at <= now
    if not late:
        owned(db, actor, params)
    event_id = require_text(params, "eventId", max_length=200)
    sequence = params.get("sequence")
    if params.get("inputHash") != action.input_hash or params.get("controlVersion") != action.control_version:
        raise DailyError("EVENT_SCOPE_MISMATCH")

    def execute() -> dict:
        if type(sequence) is not int or sequence != action.last_sequence + 1:
            raise DailyError("EVENT_SEQUENCE_CONFLICT")
        kind = params.get("kind")
        facts = params.get("facts")
        if kind not in {"observation", "captcha.detected", "progress"} or not isinstance(facts, dict):
            raise DailyError("INVALID_EVENT", 422)
        if late:
            queue_event(db, actor=actor, kind="inventory.late_evidence", batch_id=batch.id, action_id=action.id,
                        event_key=f"client:{event_id}", sequence=sequence,
                        payload={"facts": facts, "evidenceRefs": params.get("evidenceRefs", []), "stale": True})
            action.last_sequence = sequence
            return {"accepted": True, "stale": True, "lastSequence": sequence, "eventId": event_id}
        if kind == "observation":
            step, result = facts.get("stepId"), facts.get("result")
            if not isinstance(step, str) or step not in action.permits or not isinstance(result, dict):
                raise DailyError("STEP_NOT_AUTHORIZED")
            prior = action.result or {}
            if step + "Facts" in prior:
                raise DailyError("STEP_OBSERVATION_CONFLICT")
            if action.operation == "publish_one" and step in {"ensure_account", "prepare", "submit"}:
                data = action.input
                try:
                    same = username_key(result.get("observedAccount")) == username_key(data["expectedAccount"])
                except ValueError:
                    same = False
                if (not same or result.get("deviceSerial") != action.device_serial
                        or result.get("observedSerial") != action.device_serial
                        or result.get("expectedAccount") != data["expectedAccount"]):
                    raise DailyError("ACCOUNT_IDENTITY_MISMATCH")
                if step in {"prepare", "submit"}:
                    run = require_text(result, "runId")
                    if result.get("publicationKey") != data["publicationKey"] or result.get("prepared") is not True:
                        raise DailyError("INVALID_PREPARE")
                    if step == "submit":
                        if (run != prior["prepareFacts"]["runId"] or result.get("grantId") != action.permits[step]["grantId"]
                                or not action.write_intent or result.get("clickReturned") is not True):
                            raise DailyError("INVALID_CLICK_RECEIPT")
                        task = db.get(DailyVideoTask, action.video_task_id, with_for_update=True)
                        task.submitted_at = now
                        if task.publish_status != "published_verified":
                            task.publish_status = "submitted_unconfirmed"
            action.result = {**prior, step + "Facts": result}
        action.last_sequence = sequence
        queue_event(db, actor=actor, kind=kind, batch_id=batch.id, action_id=action.id,
                    event_key=f"client:{event_id}", sequence=sequence,
                    payload={"facts": facts, "evidenceRefs": params.get("evidenceRefs", [])})
        return {"accepted": True, "eventId": event_id, "lastSequence": sequence}

    return idempotent(db, actor, "inventory_event", params, execute)

def expire(db: Session, batch: DailyBatch) -> None:
    now = database_now(db)
    for action in db.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id,
            DailyAction.status == "leased", DailyAction.lease_expires_at <= now).with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)):
        action.status = "orphaned"
        service._release(db, action, quarantine=True)
        if action.video_task_id and action.write_intent:
            task = db.get(DailyVideoTask, action.video_task_id, with_for_update=True)
            if task.publish_status != "published_verified":
                task.publish_status = "unknown"
        queue_event(db, actor="system", batch_id=batch.id, action_id=action.id, kind="action.orphaned", payload={})
    db.flush()


def _confirm(db, actor, action, task, run, facts, params, now):
    from sqlalchemy.exc import IntegrityError

    from .domain import published_evidence

    platform = published_evidence(facts, {**task.snapshot, "runId": run}, params)
    original = action
    if action.operation == "verify_submission":
        observed = (action.result or {}).get("observeFacts", {})
        if observed.get("platformProof") != facts.get("platformProof") or observed.get("verdict") != "published":
            raise DailyError("PLATFORM_OBSERVATION_MISMATCH")
        original = db.get(DailyAction, identifier(action.input["originalActionId"]))
    proof = facts["platformProof"]
    if (not original or original.video_task_id != task.id or not original.write_intent
            or (original.result or {}).get("prepareFacts", {}).get("runId") != run
            or not original.started_at or proof["attemptedAt"] < int(original.started_at.timestamp())
            or proof["createdAt"] > int(now.timestamp())):
        raise DailyError("PLATFORM_PROOF_TIME_MISMATCH")
    if task.publish_status == "published_verified":
        if task.platform_video_id != platform:
            raise DailyError("CONTRADICTORY_PLATFORM_PROOF")
        return
    refs = params["evidenceRefs"]
    try:
        with db.begin_nested():
            task.platform_video_id, task.verified_at = platform, now
            task.publish_status, task.last_error = "published_verified", None
            action.result = {**(action.result or {}), "verifiedRefs": refs, "verifiedProof": proof}
            db.flush()
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != "uq_daily_platform_publication":
            raise
        task.publish_status, task.last_error = "unknown", "PLATFORM_ID_CONFLICT"
    queue_event(db, actor=actor, batch_id=action.batch_id, action_id=action.id,
                kind="publication.verified" if task.platform_video_id else "publication.conflict",
                payload={"shopPk": task.shop_pk, "publicationKey": task.snapshot["publicationKey"],
                         "deviceSerial": task.device_serial, "runId": run, "evidenceRefs": refs})


def _settle(db: Session, actor: str, action: DailyAction, batch: DailyBatch, params: dict, recovery: bool) -> dict:
    from .domain import require_evidence

    facts = params.get("facts", {})
    refs = require_evidence(params)
    if not isinstance(facts, dict):
        raise DailyError("INVALID_RESULT_FACTS", 422)
    now = database_now(db)
    idle = facts.get("noInFlight") is True and facts.get("executorStopped") is True
    if recovery and (not idle or facts.get("controlReturned") is not True or facts.get("deviceSerial") != action.device_serial):
        raise DailyError("OLD_EXECUTOR_NOT_PROVEN_STOPPED")
    if facts.get("captchaDetected"):
        service._captcha(db, actor, action, batch, facts, refs)
    prior = action.result or {}
    row = db.get(DailyShopRun, (batch.id, action.shop_pk), with_for_update=True)
    action.status = "settled" if idle else "orphaned"
    action.finished_at = now
    action.result = {**prior, "outcome": params.get("outcome"), "facts": facts, "evidenceRefs": refs}
    service._release(db, action, quarantine=not idle)
    if action.operation == "closeout_device":
        success = all(facts.get(k) is True for k in ("appClosed", "homeVisible", "screenRestored", "screenOff"))
        if not success:
            row.block_code = "CLOSEOUT_FAILED"
            row.row_version += 1
    if action.operation == "verify_human_resolution":
        from tts_erp_v2.db.models.publishing_daily import DailyHold
        hold = db.get(DailyHold, identifier(action.input["incidentId"]), with_for_update=True)
        if hold and hold.status == "resolution_check_requested" and hold.version == action.input["incidentVersion"]:
            expected = (action.input.get("expectedAccount") or "").strip().removeprefix("@").casefold()
            passed = (idle and facts.get("captchaAbsent") is True and facts.get("incidentVersion") == hold.version
                      and expected and facts.get("observedAccount") == expected and facts.get("deviceSerial") == action.device_serial)
            hold.status = "resolved" if passed else "awaiting_human"
            hold.version += 1
            if passed:
                hold.resolved_at, hold.resolved_by = now, actor
                source = db.get(DailyAction, hold.source_action_id)
                if source and source.video_task_id and not source.write_intent:
                    task = db.get(DailyVideoTask, source.video_task_id)
                    if task.publish_status == "failed_unsubmitted" and task.recovery_round < 3:
                        task.recovery_round += 1
                        task.publish_status = "queued"
                        db.flush()
                        advance_device(db, batch, row, action.device_serial)
    if action.video_task_id:
        task = db.get(DailyVideoTask, action.video_task_id, with_for_update=True)
        run = prior.get("prepareFacts", {}).get("runId") or action.input.get("runId")
        pending = action.write_intent or action.operation == "verify_submission"
        if task.publish_status != "published_verified" and pending:
            try:
                _confirm(db, actor, action, task, run, facts, params, now)
            except DailyError as exc:
                if facts.get("verdict") == "published":
                    task.last_error = exc.code
                elif facts.get("reasonCode") in ("DISPLAY_NOT_CONFIGURED", "DISPLAY_UNAVAILABLE",
                                                 "DISPLAY_NOT_UNIQUE_OR_MISSING"):
                    task.last_error = facts["reasonCode"]
                if task.publish_status != "submitted_unconfirmed":
                    task.publish_status = "unknown"
            else:
                if task.last_error == "PLATFORM_ID_CONFLICT" and idle:
                    action.status = "blocked"
            if (task.publish_status != "published_verified" and idle and run and action.status == "settled"
                    and now < datetime.fromisoformat(batch.policy["stopAt"])):
                attempt = action.input.get("verifyAttempt", 0) + 1
                if attempt <= 3:
                    original = action.input.get("originalActionId", str(action.id))
                    when = now + timedelta(seconds=(15, 60, 180)[attempt - 1])
                    enqueue(db, batch=batch, operation="verify_submission", shop_pk=row.shop_pk,
                            resources=action.resources, device_serial=task.device_serial, video_task_id=task.id,
                            logical_key=f"verify:{original}:{attempt}", inputs={**task.snapshot, "runId": run,
                            "originalActionId": original, "verifyAttempt": attempt, "notBefore": when.isoformat()})
        elif task.publish_status != "published_verified" and idle:
            task.publish_status = "failed_unsubmitted"
            if now >= datetime.fromisoformat(batch.policy["stopAt"]):
                task.publish_status = "expired"
            elif task.recovery_round < 3 and not facts.get("captchaDetected"):
                task.recovery_round += 1
                task.publish_status = "queued"
        db.flush()
        if idle and not facts.get("captchaDetected") and now < datetime.fromisoformat(batch.policy["stopAt"]):
            advance_device(db, batch, row, action.device_serial)
    db.flush()
    queue_event(db, actor=actor, batch_id=batch.id, action_id=action.id, kind="action.finished",
                payload={"status": action.status, "evidenceRefs": refs})
    return {"actionId": str(action.id), "status": action.status, "result": action.result}


def finish(db: Session, actor: str, params: dict) -> dict:
    owner = execution_session(db, actor, params, protocol="2")
    action = db.get(DailyAction, identifier(params.get("actionId")))
    if (not action or action.execution_session_id != owner.id or action.owner_generation != params.get("ownerGeneration")
            or params.get("inputHash") != action.input_hash or params.get("controlVersion") != action.control_version):
        raise DailyError("ACTION_OWNER_MISMATCH", 403)

    def execute() -> dict:
        current, batch, _, _, _, _ = owned(db, actor, params)
        if current.last_sequence != params.get("lastSequence"):
            raise DailyError("EVENT_SEQUENCE_CONFLICT")
        return _settle(db, actor, current, batch, params, False)

    return idempotent(db, actor, "inventory_finish", params, execute)


def reconcile(db: Session, actor: str, params: dict) -> dict:
    action = db.get(DailyAction, identifier(params["actionId"]), with_for_update=True)
    grant = db.get(service.DailyExecutorGrant, actor, populate_existing=True)
    if (not grant or not grant.enabled or action.shop_pk not in grant.shop_pks
            or "coordinate_daily" not in grant.operations):
        raise DailyError("RECOVERY_FORBIDDEN", 403)

    def execute() -> dict:
        batch = db.get(DailyBatch, action.batch_id)
        if params.get("evidenceOnly") is True:
            if not {f"daily-shop:{action.shop_pk}", f"device:{action.device_serial}"}.intersection(grant.resources):
                raise DailyError("RECOVERY_FORBIDDEN", 403)
            # A late receipt belongs to the original task, never to today's lease.
            if (action.operation != "publish_one" or not action.write_intent
                    or action.status not in {"orphaned", "settled", "blocked"}
                    or not isinstance(params.get("facts"), dict)):
                raise DailyError("ACTION_NOT_RECOVERABLE")
            task = db.get(DailyVideoTask, action.video_task_id, with_for_update=True, populate_existing=True)
            if not task or task.publish_status not in {"unknown", "submitted_unconfirmed", "published_verified"}:
                raise DailyError("ACTION_NOT_RECOVERABLE")
            run = (action.result or {}).get("prepareFacts", {}).get("runId")
            _confirm(db, actor, action, task, run, params["facts"], params, database_now(db))
            return {"actionId": str(action.id), "status": action.status,
                    "publishStatus": task.publish_status, "issueCode": task.last_error}
        if action.status != "orphaned" or any(r.state != "quarantined" or r.action_id != action.id
                                              for r in lock_resources(db, action.resources)):
            raise DailyError("ACTION_NOT_RECOVERABLE")
        return _settle(db, actor, action, batch, params, True)

    return idempotent(db, actor, "inventory_reconcile", params, execute)


def sweep(db: Session, batch: DailyBatch) -> None:
    if not batch.policy.get("stopAt") or batch.phase == "complete":
        return
    now = database_now(db)
    cutoff = now >= datetime.fromisoformat(batch.policy["stopAt"])
    runs = list(db.scalars(select(DailyShopRun).where(DailyShopRun.batch_id == batch.id)
                           .order_by(DailyShopRun.shop_pk).with_for_update()))
    for row in runs:
        if row.closed_at:
            continue
        actions = list(db.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id,
                       DailyAction.shop_pk == row.shop_pk).with_for_update().execution_options(populate_existing=True)))
        tasks = list(db.scalars(select(DailyVideoTask).where(DailyVideoTask.batch_id == batch.id,
                                  DailyVideoTask.shop_pk == row.shop_pk).with_for_update()))
        if cutoff:
            for action in actions:
                if action.status == "queued" and action.operation != "closeout_device":
                    action.status, action.finished_at = "cancelled", now
            for task in tasks:
                if task.publish_status in {"queued", "failed_unsubmitted", "sending"}:
                    task.publish_status = "unknown" if any(a.video_task_id == task.id and a.write_intent
                                                          for a in actions) else "expired"
        elif row.scan_state != "ready" or not row.assigned_at and db.scalar(select(DailyInventoryItem.id).where(
                DailyInventoryItem.batch_id == batch.id, DailyInventoryItem.shop_pk == row.shop_pk,
                DailyInventoryItem.issue_code.is_(None)).limit(1)):
            continue
        waiting = False
        for serial in sorted({task.device_serial for task in tasks}):
            local = [a for a in actions if a.device_serial == serial]
            if any(a.status in {"leased", "queued"} for a in local):
                waiting = True
                continue
            if not cutoff and any(t.device_serial == serial and t.publish_status in {"queued", "sending", "failed_unsubmitted"}
                                  for t in tasks):
                waiting = True
                continue
            if (serial in row.device_blocks or any(a.status == "orphaned" for a in local)
                    or not any(a.operation == "publish_one" and a.started_at for a in local)
                    or any(a.operation == "closeout_device" for a in local)):
                continue
            probe = next((a for a in local if a.operation == "precheck_device"
                          and a.input.get("probeRound") == row.probe_round), None)
            originals = ((probe.result or {}).get("facts") or {}).get("screenOriginals") if probe else None
            if not originals:
                row.block_code = "SCREEN_ORIGINALS_UNAVAILABLE"
                continue
            enqueue(db, batch=batch, shop_pk=row.shop_pk, operation="closeout_device",
                    logical_key=f"close:{batch.id}:{serial}", device_serial=serial, resources=["device:" + serial],
                    inputs={"deviceSerial": serial, "screenOriginals": originals, "planHash": row.plan_hash,
                            "executionMode": "inventory_v2", "noInFlight": True})
            waiting = True
        if not waiting and not any(a.status == "leased" for a in actions):
            row.closed_at, row.close_reason = now, "cutoff" if cutoff else "finished"
            row.row_version += 1
    if runs and all(r.closed_at for r in runs):
        batch.phase = "complete"
        batch.row_version += 1
    db.flush()
