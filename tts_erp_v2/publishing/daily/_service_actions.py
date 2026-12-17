"""执行器动作：心跳、步骤许可、事件追加与结果落定/查询。"""


from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyEvent,
    DailyHold,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily._service_batches import _enqueue_video
from tts_erp_v2.publishing.daily._service_common import (
    _action_wire,
    _hold_wire,
    _summary,
    _time,
)
from tts_erp_v2.publishing.daily._service_lifecycle import (
    _open_publish_window,
    _store_precondition_passed,
    advance_batch,
)
from tts_erp_v2.publishing.daily.domain import (
    LEASE_SECONDS,
    WRITE_STEPS,
    DailyError,
    identifier,
    iso,
    published_evidence,
    require_evidence,
    require_identity,
    require_text,
    validate_step,
)
from tts_erp_v2.publishing.daily.repository import (
    action_get,
    add_event,
    advisory_lock,
    database_now,
    execution_session,
    holds_for_action,
    idempotent,
    lock_resources,
    own_action,
    queue_event,
)


def heartbeat(session: Session, actor: str, params: dict) -> dict:
    from . import dispatch_v2

    if dispatch_v2.is_v2(session, params):
        return dispatch_v2.heartbeat(session, actor, params)
    action, batch, owner = own_action(session, actor, params, for_update=True)
    now = database_now(session)
    resources = lock_resources(session, action.resources)
    if any(r.action_id != action.id or r.execution_session_id != owner.id or r.state != "leased" for r in resources):
        raise DailyError("RESOURCE_LEASE_LOST")
    action.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
    owner.last_seen_at = now
    for resource in resources:
        resource.lease_expires_at = action.lease_expires_at
    holds = holds_for_action(session, action)
    return {"actionId": str(action.id), "leaseExpiresAt": iso(action.lease_expires_at), "controlVersion": batch.control_version, "stopRequested": bool(holds), "holds": [_hold_wire(h) for h in holds], **_time(session)}


def authorize_step(session: Session, actor: str, params: dict) -> dict:
    from . import dispatch_v2

    if dispatch_v2.is_v2(session, params):
        return dispatch_v2.authorize(session, actor, params)
    execution_session(session, actor, params)

    def execute() -> dict:
        action, batch, owner = own_action(session, actor, params)
        step = require_text(params, "stepId")
        validate_step(action.operation, step, params.get("inputHash", ""), action.input_hash)
        if params.get("controlVersion") != batch.control_version:
            raise DailyError("CONTROL_VERSION_CHANGED")
        if holds_for_action(session, action):
            raise DailyError("RESOURCE_ON_HOLD")
        if action.operation == "publish_one" and step == "submit" and not _open_publish_window(session, batch):
            raise DailyError("PUBLISH_WINDOW_CLOSED")
        if action.operation == "publish_one" and step == "submit" and not _store_precondition_passed(
                session, batch, action.shop_pk, serial=action.device_serial):
            # Claim saw a passing precheck; re-check at the point of no return,
            # because concurrent claims no longer share a global lock.
            raise DailyError("STORE_PRECONDITION_NOT_PASSED")
        resources = lock_resources(session, action.resources)
        if any(r.action_id != action.id or r.execution_session_id != owner.id or r.state != "leased" for r in resources):
            raise DailyError("RESOURCE_LEASE_LOST")
        prior = action.permits.get(step)
        if prior is not None:
            # A second request ID does not issue a second write permission.
            return prior
        now = database_now(session)
        result = {"granted": True, "grantId": str(uuid4()), "actionId": str(action.id), "stepId": step, "expiresAt": iso(min(now + timedelta(seconds=15), action.lease_expires_at)), "ownerGeneration": action.owner_generation, "controlVersion": batch.control_version, **_time(session)}
        action.permits = {**action.permits, step: result}
        if step in WRITE_STEPS:
            action.write_intent = True
            if action.video_task_id and action.operation == "publish_one":
                video = session.get(DailyVideoTask, action.video_task_id)
                assert video is not None
                video.publish_status = "submitted_unconfirmed"
                video.submitted_at = now
        queue_event(session, actor=actor, kind="action.step_authorized", batch_id=batch.id, action_id=action.id, payload={"stepId": step, "grantId": result["grantId"], "writeIntent": action.write_intent})
        return result

    return idempotent(session, actor, "authorize_step", params, execute)


def _release(session: Session, action: DailyAction, *, quarantine: bool = False) -> None:
    for resource in lock_resources(session, action.resources):
        if resource.action_id != action.id:
            continue
        if quarantine:
            resource.state = "quarantined"
        else:
            resource.state = "idle"
            resource.action_id = None
            resource.execution_session_id = None
            resource.lease_expires_at = None
    action.lease_expires_at = None


def _captcha(session: Session, actor: str, action: DailyAction, batch: DailyBatch, facts: dict, evidence: list) -> DailyHold:
    if not action.device_serial:
        raise DailyError("CAPTCHA_DEVICE_REQUIRED", 422)
    lock_resources(session, [f"device:{action.device_serial}"])
    hold = session.scalar(select(DailyHold).where(
        DailyHold.kind == "captcha", DailyHold.scope_type == "device",
        DailyHold.scope_key == action.device_serial, DailyHold.status != "resolved",
    ))
    now = database_now(session)
    if hold is None:
        hold = DailyHold(batch_id=batch.id, source_action_id=action.id, kind="captcha", scope_type="device", scope_key=action.device_serial, created_by=actor, facts={"reasonCode": facts.get("reasonCode"), "evidenceRefs": evidence}, last_seen_at=now)
        session.add(hold)
        session.flush()
        add_event(session, actor=actor, kind="captcha.required", batch_id=batch.id, action_id=action.id, incident_id=hold.id, payload={"incidentId": str(hold.id), "deviceSerial": action.device_serial, "shopPk": action.shop_pk, "reasonCode": facts.get("reasonCode"), "rowVersion": hold.version}, notify=batch.policy.get("executionMode") != "inventory_v2")
    else:
        hold.last_seen_at = now
    if batch.policy.get("executionMode") != "inventory_v2":
        batch.control_version += 1
    batch.row_version += 1
    action.status = "blocked"
    # The executor must positively report returning to a non-running boundary.
    # A permit or absent report is never interpreted as proof of no submission.
    safe_to_release = not action.write_intent and facts.get("noInFlight") is True
    _release(session, action, quarantine=not safe_to_release)
    if action.video_task_id:
        video = session.get(DailyVideoTask, action.video_task_id)
        assert video is not None
        video.publish_status = "unknown" if action.write_intent else "sending"
    return hold


def append_events(session: Session, actor: str, params: dict) -> dict:
    from . import dispatch_v2

    if dispatch_v2.is_v2(session, params):
        return dispatch_v2.event(session, actor, params)
    owner = execution_session(session, actor, params)
    event_id = require_text(params, "eventId", max_length=200)
    call = {**params, "requestId": params.get("requestId", event_id)}

    def execute() -> dict:
        batch_id = session.scalar(select(DailyAction.batch_id).where(
            DailyAction.id == identifier(params.get("actionId"), "actionId")))
        if batch_id is not None:
            advisory_lock(session, f"batch:{batch_id}")
        action, batch = action_get(session, params.get("actionId"), for_update=True)
        if action.execution_session_id != owner.id or action.owner_generation != params.get("ownerGeneration"):
            raise DailyError("ACTION_OWNER_MISMATCH", 403)
        existing = session.scalar(select(DailyEvent).where(DailyEvent.event_key == f"client:{event_id}"))
        if existing is not None:
            if existing.action_id != action.id or existing.sequence != params.get("sequence") or existing.kind != params.get("kind") or existing.payload.get("facts") != params.get("facts", {}) or existing.payload.get("evidenceRefs") != params.get("evidenceRefs", []):
                raise DailyError("EVENT_IDEMPOTENCY_CONFLICT")
            return {"accepted": True, "eventId": event_id, "watermark": existing.id, "lastSequence": action.last_sequence, "stale": existing.payload.get("stale", False), **_time(session)}
        sequence = params.get("sequence")
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence != action.last_sequence + 1:
            raise DailyError("EVENT_SEQUENCE_CONFLICT")
        kind = params.get("kind")
        if kind not in {"progress", "submission.observed", "captcha.detected", "observation"}:
            raise DailyError("UNSUPPORTED_EVENT_KIND", 422)
        facts = params.get("facts", {})
        evidence = params.get("evidenceRefs", [])
        if not isinstance(facts, dict) or not isinstance(evidence, list):
            raise DailyError("INVALID_EVENT_FACTS", 422)
        current = action.status == "leased" and action.lease_expires_at is not None and action.lease_expires_at > database_now(session)
        row = add_event(session, actor=actor, kind=str(kind), batch_id=batch.id, action_id=action.id,
            event_key=f"client:{event_id}", sequence=sequence,
            payload={"facts": facts, "evidenceRefs": evidence, "ownerGeneration": action.owner_generation, "stale": not current})
        action.last_sequence = sequence
        hold = None
        if kind == "captcha.detected" and current:
            hold = _captcha(session, actor, action, batch, facts, evidence)
        return {"accepted": True, "eventId": event_id, "watermark": row.id,
            "lastSequence": action.last_sequence, "stale": not current,
            "incident": _hold_wire(hold) if hold else None, **_time(session)}

    return idempotent(session, actor, "append_events", call, execute)


def _last_facts(session: Session, action: DailyAction, params: dict) -> dict:
    if "facts" in params:
        if not isinstance(params["facts"], dict):
            raise DailyError("INVALID_RESULT_FACTS", 422)
        return params["facts"]
    event = session.scalar(select(DailyEvent).where(DailyEvent.action_id == action.id, DailyEvent.sequence.is_not(None)).order_by(DailyEvent.sequence.desc()).limit(1))
    return (event.payload.get("facts") or {}) if event else {}


def finish_action(session: Session, actor: str, params: dict) -> dict:
    from . import dispatch_v2

    if dispatch_v2.is_v2(session, params):
        return dispatch_v2.finish(session, actor, params)
    # Authenticate even a replay. An old session cannot use another session's
    # valid action ID to replay a successful response.
    execution_session(session, actor, params)

    def execute() -> dict:
        # Lock order is batch -> action -> resources. Taking the batch lock first
        # is what makes the order total: an advancing transaction can hold the
        # batch lock and want this action row, never the other way around.
        batch_id = session.scalar(select(DailyAction.batch_id).where(
            DailyAction.id == identifier(params.get("actionId"), "actionId")))
        if batch_id is not None:
            advisory_lock(session, f"batch:{batch_id}")
        action, batch, _ = own_action(session, actor, params, allow_ended=True, for_update=True)
        if action.status not in {"leased", "blocked"}:
            raise DailyError("ACTION_NOT_FINISHABLE")
        if action.status != "blocked" and (action.lease_expires_at is None or action.lease_expires_at <= database_now(session)):
            raise DailyError("LEASE_LOST")
        if params.get("lastSequence", 0) != action.last_sequence:
            raise DailyError("EVENT_SEQUENCE_CONFLICT")
        facts = _last_facts(session, action, params)
        outcome = require_text(params, "outcome")
        video = session.get(DailyVideoTask, action.video_task_id) if action.video_task_id else None
        now = database_now(session)
        action.result = {"outcome": outcome, "facts": facts, "evidenceRefs": params.get("evidenceRefs", []), "reasonCode": params.get("reasonCode"), "blockedBy": [h.kind for h in holds_for_action(session, action)]}
        if outcome not in {"blocked", "unknown", "failed_unsubmitted", "run_completed",
                           "nothing_to_publish"} and not action.permits:
            raise DailyError("STEP_AUTHORIZATION_REQUIRED")
        quarantine = False
        if outcome == "blocked":
            action.status = "blocked"
            quarantine = action.write_intent or facts.get("noInFlight") is not True
            if video and action.operation == "publish_one":
                video.publish_status = "unknown" if action.write_intent else "sending"
        elif outcome == "unknown":
            action.status = "settled" if action.operation in {"publish_one", "publish_device"} else "blocked"
            quarantine = facts.get("noInFlight") is not True
            if video and action.operation in {"publish_one", "verify_submission"}:
                # `start_publication` already treats a missing submit permit as
                # proof that an attempt never reached the platform. Recording the
                # same attempt as `unknown` would make that proof unusable, and
                # the video could never be declared again. Keep it retryable under
                # the existing recovery budget; only an attempt that was granted
                # submit stays unresolved and gets a verification run.
                if action.operation == "publish_one" and not action.write_intent:
                    video.publish_status = "failed_unsubmitted"
                    video.last_error = str(params.get("reasonCode") or "PRE_SUBMISSION_FAILURE")[:500]
                else:
                    video.publish_status = "unknown"
                    if action.operation == "publish_one":
                        _enqueue_video(session, batch, video, "verify_submission", suffix=str(action.id))
        elif outcome == "failed_unsubmitted":
            if action.operation != "publish_one" or action.write_intent or facts.get("noInFlight") is not True:
                raise DailyError("UNSUBMITTED_FAILURE_NOT_PROVEN")
            assert video is not None
            require_evidence(params)
            video.publish_status = "failed_unsubmitted"
            video.last_error = str(params.get("reasonCode", "PRE_SUBMISSION_FAILURE"))[:500]
            action.status = "settled"
        elif outcome == "precheck_passed":
            if action.operation != "precheck_device" or facts.get("deviceReady") is not True:
                raise DailyError("PRECHECK_ROSTER_NOT_VERIFIED")
            require_evidence(params)
            action.status = "settled"
        elif outcome == "submitted":
            if action.operation != "publish_one" or not action.write_intent or video is None:
                raise DailyError("SUBMISSION_INTENT_REQUIRED")
            require_identity(facts, video.snapshot)
            require_evidence(params)
            video.publish_status = "submitted_unconfirmed"
            action.status = "settled"
            _enqueue_video(session, batch, video, "verify_submission", suffix=str(action.id))
            quarantine = facts.get("noInFlight") is not True
        elif outcome == "published_verified":
            if action.operation not in {"publish_one", "verify_submission"} or video is None:
                raise DailyError("OUTCOME_NOT_ALLOWED")
            if video.submitted_at is None:
                raise DailyError("SUBMISSION_INTENT_REQUIRED")
            require_identity(facts, video.snapshot)
            require_evidence(params)
            if facts.get("verdict") != "published":
                raise DailyError("PUBLICATION_NOT_VERIFIED")
            # Phone UI can prove publication while exposing no item ID. Keep
            # the identity unresolved until there is evidence of the item ID.
            platform_id = facts.get("platformVideoId") or video.platform_video_id
            if platform_id is not None:
                platform_id = published_evidence({**facts, "platformVideoId": platform_id}, video.snapshot, params)
            duplicate = session.scalar(select(DailyVideoTask.id).where(
                DailyVideoTask.platform_video_id == platform_id,
                DailyVideoTask.id != video.id,
            ).limit(1)) if platform_id else None
            if duplicate:
                raise DailyError("PLATFORM_VIDEO_ALREADY_ASSIGNED")
            video.platform_video_id = platform_id
            video.publish_status = "published_verified" if platform_id else "submitted_unconfirmed"
            video.verified_at = now
            music = facts.get("musicStatus", "unknown")
            if music not in {"unknown", "passed", "original_retained", "failed"}:
                raise DailyError("INVALID_MUSIC_STATUS", 422)
            video.music_status = music
            action.status = "settled"
        elif outcome in {"run_completed", "nothing_to_publish"}:
            if action.operation != "publish_device":
                raise DailyError("OUTCOME_NOT_ALLOWED")
            action.status = "settled"
        elif outcome == "closed_out":
            if action.operation != "closeout_device" or not all(facts.get(key) is True for key in ("appClosed", "homeVisible", "screenRestored", "screenOff")):
                raise DailyError("DEVICE_CLOSEOUT_NOT_VERIFIED")
            require_evidence(params)
            action.status = "settled"
        elif outcome == "human_verified":
            if action.operation != "verify_human_resolution":
                raise DailyError("OUTCOME_NOT_ALLOWED")
            hold = session.scalar(select(DailyHold).where(DailyHold.id == identifier(action.input["incidentId"])))
            if hold is None or hold.status != "resolution_check_requested" or hold.version != action.input["incidentVersion"] or facts.get("incidentVersion") != hold.version:
                raise DailyError("STALE_HUMAN_RESOLUTION")
            if not all(facts.get(key) is True for key in ("captchaAbsent", "noInFlight")):
                raise DailyError("HUMAN_RESOLUTION_NOT_VERIFIED")
            require_evidence(params)
            hold.status = "resolved"
            hold.resolved_at = now
            hold.resolved_by = actor
            hold.version += 1
            batch.control_version += 1
            action.status = "settled"
            source = session.get(DailyAction, hold.source_action_id)
            if source is not None and source.status == "blocked" and not source.write_intent:
                source.status = "queued"
                source.execution_session_id = None
                source.lease_expires_at = None
                source.permits = {}
                if source.video_task_id:
                    source_video = session.get(DailyVideoTask, source.video_task_id)
                    if source_video:
                        source_video.publish_status = "sending"
            add_event(session, actor=actor, kind="captcha.resolved", batch_id=batch.id, action_id=action.id, incident_id=hold.id, payload={"incidentId": str(hold.id), "rowVersion": hold.version, "deviceSerial": hold.scope_key, "shopPk": action.shop_pk}, notify=True)
        else:
            raise DailyError("UNSUPPORTED_OUTCOME", 422)
        if action.operation == "verify_human_resolution" and outcome in {"blocked", "unknown"}:
            hold = session.get(DailyHold, identifier(action.input["incidentId"]))
            if hold and hold.version == action.input["incidentVersion"]:
                hold.status = "awaiting_human"
                hold.version += 1
                hold.recheck_action_id = None
            if facts.get("noInFlight") is True and facts.get("executorStopped") is True:
                # The observation finished without resolving the hold. A later
                # successful recheck must not inherit this obsolete blocker.
                # Uncertain physical work still retains its quarantine below.
                action.status = "settled"
        action.finished_at = now
        batch.row_version += 1
        _release(session, action, quarantine=quarantine)
        queue_event(session, actor=actor, kind="action.finished", batch_id=batch.id, action_id=action.id, payload={"outcome": outcome, "quarantined": quarantine})
        session.flush()
        # Never block here: a batch-wide lock held across every phone's finish
        # serialized the fleet and pushed waits past the database lock timeout.
        advanced = advance_batch(session, batch.id, wait=False)
        return {"accepted": True, "advanced": advanced, "action": _action_wire(action, batch), "batch": _summary(session, batch), **_time(session)}

    return idempotent(session, actor, "finish_action", params, execute)


def get_action(session: Session, actor: str, params: dict) -> dict:
    from .dispatch_v2 import is_v2
    owner = execution_session(session, actor, params, protocol="2" if is_v2(session, params) else "1")
    action = session.get(DailyAction, identifier(params.get("actionId"), "actionId"))
    if action is None:
        raise DailyError("ACTION_NOT_FOUND", 404)
    if action.execution_session_id != owner.id:
        raise DailyError("ACTION_OWNER_MISMATCH", 403)
    batch = session.get(DailyBatch, action.batch_id)
    assert batch is not None
    return {"action": _action_wire(action, batch), **_time(session)}
