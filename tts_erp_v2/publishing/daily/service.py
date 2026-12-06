"""Authoritative pull-execution API services.

Every public service accepts (Session, authenticated actor, camelCase params).
No function commits: API callers commit successful results, rollback errors.
Executors report evidence, never directly set business state or retry budgets.
"""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.commerce import ChannelAccount
from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyDeviceBinding,
    DailyEvent,
    DailyExecutionSession,
    DailyExecutorGrant,
    DailyHold,
    DailyRecoveryRound,
    DailyResourceLease,
    DailyStorePlan,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily.domain import (
    ACTIVE_ACTIONS,
    LEASE_SECONDS,
    MAX_RECOVERY_ROUNDS,
    OPERATIONS,
    WRITE_STEPS,
    DailyError,
    canonical_hash,
    identifier,
    iso,
    linked_evidence,
    match_platform_candidates,
    published_evidence,
    require_evidence,
    require_identity,
    require_text,
    validate_step,
)
from tts_erp_v2.publishing.daily.planner import normalize_manifest
from tts_erp_v2.publishing.daily.repository import (
    action_get,
    add_event,
    advisory_lock,
    batch_get,
    database_now,
    device_binding_map,
    enqueue,
    execution_session,
    holds_for_action,
    idempotent,
    lock_resources,
    manual_device_busy,
    own_action,
    queue_event,
    try_advisory_lock,
    try_lock_device_slot,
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


_DEVICE_SERIAL_RE = re.compile(r"[A-Za-z0-9]{4,64}")


def _binding_wire(row: DailyDeviceBinding) -> dict:
    return {
        "deviceSerial": row.device_serial, "shopPk": row.shop_pk,
        "machineLabel": row.machine_label, "machineIndex": row.machine_index,
        "enabled": row.enabled, "rowVersion": row.version,
        "updatedAt": iso(row.updated_at),
    }


def list_device_bindings(session: Session, actor: str, params: dict) -> dict:
    query = select(DailyDeviceBinding).order_by(DailyDeviceBinding.shop_pk, DailyDeviceBinding.machine_index)
    shop = params.get("shopPk")
    if shop is not None:
        if type(shop) is not int or shop <= 0:
            raise DailyError("INVALID_SHOP", 422)
        query = query.where(DailyDeviceBinding.shop_pk == shop)
    return {"items": [_binding_wire(row) for row in session.scalars(query)], **_time(session)}


def upsert_device_binding(session: Session, actor: str, params: dict) -> dict:
    serial = require_text(params, "deviceSerial", max_length=64)
    if not _DEVICE_SERIAL_RE.fullmatch(serial):
        raise DailyError("DEVICE_SERIAL_INVALID", 422)
    shop = params.get("shopPk")
    if type(shop) is not int or shop <= 0:
        raise DailyError("INVALID_SHOP", 422)
    label = require_text(params, "machineLabel", max_length=100)
    index = params.get("machineIndex")
    if type(index) is not int or index < 1:
        raise DailyError("INVALID_MACHINE_INDEX", 422)
    enabled = params.get("enabled", True)
    if type(enabled) is not bool:
        raise DailyError("INVALID_ENABLED", 422)
    expected = params.get("expectedVersion")
    if type(expected) is not int or expected < 0:
        raise DailyError("EXPECTED_VERSION_REQUIRED", 422)

    def execute() -> dict:
        advisory_lock(session, f"device-binding:{serial}")
        if session.get(ChannelAccount, shop) is None:
            raise DailyError("SHOP_NOT_FOUND", 422)
        row = session.get(DailyDeviceBinding, serial)
        if expected != (row.version if row else 0):
            raise DailyError("VERSION_CONFLICT")
        taken = session.scalar(select(DailyDeviceBinding.device_serial).where(
            DailyDeviceBinding.shop_pk == shop, DailyDeviceBinding.machine_index == index,
            DailyDeviceBinding.device_serial != serial,
        ))
        if taken is not None:
            raise DailyError("MACHINE_INDEX_TAKEN")
        previous = None if row is None else _binding_wire(row)
        if row is None:
            row = DailyDeviceBinding(
                device_serial=serial, shop_pk=shop, machine_label=label,
                machine_index=index, enabled=enabled, version=0,
                created_by=actor, updated_by=actor,
            )
            session.add(row)
        else:
            row.shop_pk, row.machine_label, row.machine_index = shop, label, index
            row.enabled, row.updated_by = enabled, actor
        row.version += 1
        session.flush()
        current = _binding_wire(row)
        add_event(session, actor=actor, kind="device.binding_changed", payload={
            "deviceSerial": serial, "version": row.version,
            "previous": previous, "current": current,
        })
        return current

    return idempotent(session, actor, "upsert_device_binding", params, execute)


def device_control_session(session: Session, actor: str, params: dict) -> dict:
    from tts_erp_v2.publishing.daily.device_control import issue_session

    return issue_session(session, actor, params)


def device_control_heartbeat(session: Session, actor: str, params: dict) -> dict:
    from tts_erp_v2.publishing.daily.device_control import heartbeat

    return heartbeat(session, actor, params)


def device_control_release(session: Session, actor: str, params: dict) -> dict:
    from tts_erp_v2.publishing.daily.device_control import release

    return release(session, actor, params)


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
        "planRevision": batch.revision, "policyVersion": batch.policy_version,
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
    terminal = batch.phase in {"complete", "partial"}
    if terminal:
        # A later control barrier affects future work, not yesterday's ledger.
        relevant = [h for h in relevant if h.batch_id == batch.id]
    counts = {
        "planned": len(videos),
        "sending": sum(v.publish_status == "sending" for v in videos),
        "submittedUnconfirmed": sum(v.publish_status == "submitted_unconfirmed" for v in videos),
        "publishedVerified": sum(v.publish_status == "published_verified" for v in videos),
        "linkedVerified": sum(v.link_status == "linked_verified" for v in videos),
        "failedUnsubmitted": sum(v.publish_status == "failed_unsubmitted" for v in videos),
        "blocked": sum(v.publish_status == "blocked" or not terminal and any(h.scope_type in {"batch", "global"} or h.scope_type == "device" and h.scope_key == v.device_serial or h.scope_type == "shop" and h.scope_key == str(v.shop_pk) for h in relevant) for v in videos),
        "unknown": sum(v.publish_status == "unknown" or v.link_status == "unknown" for v in videos),
    }
    return {
        "batchId": str(batch.id), "workflowKey": batch.workflow_key,
        "businessDate": batch.business_date.isoformat(), "timezone": batch.timezone,
        "phase": batch.phase, "policyVersion": batch.policy_version,
        "planRevision": batch.revision, "rowVersion": batch.row_version,
        "controlVersion": batch.control_version, "counts": counts,
        "deletedAt": iso(batch.deleted_at) if batch.deleted_at is not None else None,
        "holds": [_hold_wire(h) for h in relevant],
        "allowedActions": ["report"] if terminal or batch.deleted_at is not None else ["report", "reconcile"] + (["resume"] if any(h.kind == "user_pause" and h.batch_id == batch.id for h in relevant) else ["pause"]),
        **_time(session),
    }


WORKFLOW_KEY = "daily-video"
DEFAULT_POLICY = {
    "maxRecoveryRounds": 3, "linkWaitSeconds": 600, "cutoff": "23:30",
    # Product linking is an independent chain; publishing closes its own run.
    "linkEnabled": False,
}
HASH_RE = re.compile(r"[0-9a-f]{64}")
MARKER_RE = re.compile(r"#tkd[0-9a-f]{32}")


def _shanghai_today() -> date:
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def _day_batch(session: Session, day: date, actor: str, *, policy_version: str = "v1",
               self_reported: bool = False) -> DailyBatch:
    """Return the workflow's root batch for one day, creating it once."""
    condition = (DailyBatch.workflow_key == WORKFLOW_KEY, DailyBatch.business_date == day,
                 DailyBatch.deleted_at.is_(None))
    batch = session.scalar(select(DailyBatch).where(*condition))
    if batch is not None:
        if batch.policy_version != policy_version:
            raise DailyError("FROZEN_POLICY_CONFLICT")
        return batch
    advisory_lock(session, f"batch:{WORKFLOW_KEY}:{day.isoformat()}")
    batch = session.scalar(select(DailyBatch).where(*condition))
    if batch is not None:
        return batch
    policy = {**DEFAULT_POLICY, **({"selfReported": True} if self_reported else {})}
    batch = DailyBatch(workflow_key=WORKFLOW_KEY, business_date=day, timezone="Asia/Shanghai",
                       policy_version=policy_version, policy=policy, created_by=actor)
    session.add(batch)
    session.flush()
    queue_event(session, actor=actor, kind="batch.created", batch_id=batch.id,
                payload={"businessDate": day.isoformat(), "policyVersion": policy_version})
    return batch


def preview_plan(session: Session, actor: str, params: dict) -> dict:
    manifest = normalize_manifest(params, device_binding_map(session))
    return {**manifest, "plannedCount": sum(len(p["videos"]) for p in manifest["storePlans"]), **_time(session)}


def create_batch_with_manifest(session: Session, actor: str, params: dict) -> dict:
    manifest = normalize_manifest(params, device_binding_map(session))

    def execute() -> dict:
        # The per-day advisory lock plus the uq_daily_batch_day unique index
        # already serialize same-day creation; no row lock needed here.
        advisory_lock(session, f"batch:{manifest['workflowKey']}:{manifest['businessDate']}")
        batch = session.scalar(select(DailyBatch).where(
            DailyBatch.workflow_key == manifest["workflowKey"],
            DailyBatch.business_date == date.fromisoformat(manifest["businessDate"]),
            DailyBatch.deleted_at.is_(None),
        ))
        if batch is None:
            batch = DailyBatch(
                workflow_key=manifest["workflowKey"], business_date=date.fromisoformat(manifest["businessDate"]),
                timezone=manifest["timezone"], policy_version=manifest["policyVersion"],
                policy={"maxRecoveryRounds": 3, "linkWaitSeconds": 600, "cutoff": "23:30",
                        # Product linking is an independent chain; a publish-only
                        # batch must reach closeout and its terminal state on its
                        # own. Default keeps the historical linked workflow.
                        "linkEnabled": manifest["linkEnabled"]},
                created_by=actor,
            )
            session.add(batch)
            session.flush()
        elif batch.policy_version != manifest["policyVersion"]:
            raise DailyError("FROZEN_POLICY_CONFLICT")
        for snapshot in manifest["storePlans"]:
            old = session.scalar(select(DailyStorePlan).where(DailyStorePlan.batch_id == batch.id, DailyStorePlan.shop_pk == snapshot["shopPk"]))
            digest = canonical_hash(snapshot)
            if old is not None:
                if old.manifest_hash != digest:
                    raise DailyError("FROZEN_PLAN_CONFLICT")
                continue
            if batch.phase != "planned":
                raise DailyError("ROOT_SCOPE_FROZEN")
            plan = DailyStorePlan(batch_id=batch.id, shop_pk=snapshot["shopPk"], manifest_hash=digest, snapshot=snapshot, original_count=len(snapshot["videos"]))
            session.add(plan)
            session.flush()
            devices = sorted({video["deviceSerial"] for video in snapshot["videos"]})
            for serial in devices:
                enqueue(session, batch=batch, operation="precheck_device", logical_key=f"precheck:{plan.id}:{serial}", shop_pk=plan.shop_pk, device_serial=serial, resources=[f"device:{serial}"], inputs={"deviceSerial": serial, "planId": str(plan.id)})
            for spec in snapshot["videos"]:
                video = DailyVideoTask(
                    batch_id=batch.id, plan_id=plan.id, shop_pk=plan.shop_pk,
                    publication_key=spec["publicationKey"], snapshot=spec,
                    device_serial=spec["deviceSerial"], product_id=spec["productId"],
                )
                session.add(video)
                session.flush()
                _enqueue_video(session, batch, video, "publish_one", suffix="0")
            batch.revision += 1
            batch.row_version += 1
        add_event(session, actor=actor, kind="batch.plan_frozen", batch_id=batch.id, payload={"manifestHash": manifest["manifestHash"], "planRevision": batch.revision})
        session.flush()
        return _summary(session, batch)

    return idempotent(session, actor, "create_batch", params, execute)


def create_batch(session: Session, actor: str, params: dict) -> dict:
    """Ensure the day's root batch exists; no plan is frozen here.

    A payload that still carries ``storePlans`` takes the legacy frozen-plan
    path (kept for historical batches and their tests). New publishers never
    send one: they declare each video at send time.
    """
    if isinstance(params.get("storePlans"), list):
        return create_batch_with_manifest(session, actor, params)
    raw = params.get("businessDate")
    if not isinstance(raw, str):
        raise DailyError("INVALID_BUSINESS_DATE", 422)
    try:
        day = date.fromisoformat(raw)
    except ValueError as error:
        raise DailyError("INVALID_BUSINESS_DATE", 422) from error

    self_reported = params.get("selfReported") is True

    def execute() -> dict:
        return _summary(session, _day_batch(session, day, actor, self_reported=self_reported))

    return idempotent(session, actor, "create_batch", params, execute)


def _publication_spec(params: dict) -> dict:
    video = params.get("video")
    if not isinstance(video, dict):
        raise DailyError("PUBLICATION_SPEC_REQUIRED", 422)
    spec = {
        "sha256": require_text(video, "sha256", max_length=64),
        "publicationKey": require_text(video, "publicationKey", max_length=64),
        "publicationMarker": require_text(video, "publicationMarker", max_length=40),
        "sourceId": require_text(video, "sourceId", max_length=100),
        "relativePath": require_text(video, "relativePath", max_length=500),
        "productId": require_text(video, "productId", max_length=200),
        "caption": require_text(video, "caption", max_length=5000),
        "deviceSerial": require_text(video, "deviceSerial", max_length=64),
    }
    if not HASH_RE.fullmatch(spec["sha256"]):
        raise DailyError("VIDEO_HASH_INVALID", 422)
    if not MARKER_RE.fullmatch(spec["publicationMarker"]):
        raise DailyError("PUBLICATION_MARKER_INVALID", 422)
    path = spec["relativePath"].replace("\\", "/")
    if "/" not in path or path.startswith("/") or ".." in path.split("/"):
        raise DailyError("VIDEO_PATH_INVALID", 422)
    for key in ("sourceCaption", "captionSource", "captionSha256"):
        value = video.get(key)
        if value is not None and (not isinstance(value, str) or len(value) > 5000):
            raise DailyError(f"INVALID_{key.upper()}", 422)
        if value is not None:
            spec[key] = value
    for key in ("sizeBytes", "videoIndex"):
        value = video.get(key)
        if value is not None and (type(value) is not int or value < 0):
            raise DailyError(f"INVALID_{key.upper()}", 422)
        if value is not None:
            spec[key] = value
    return spec


def _lease_publication(session: Session, batch: DailyBatch, video: DailyVideoTask,
                       owner: DailyExecutionSession, now) -> DailyAction:
    """Lease one phone action under the run action's device session.

    The child carries no resource of its own: the surrounding ``publish_device``
    run holds ``device:<serial>`` for its whole life. The session-active index
    ignores ``publish_device``, so exactly one child may be active at a time.
    """
    inputs = {**video.snapshot, "shopPk": video.shop_pk, "videoTaskId": str(video.id),
              "platformVideoId": video.platform_video_id, "recoveryRound": video.recovery_round}
    action = DailyAction(
        batch_id=batch.id, video_task_id=video.id, operation="publish_one",
        logical_key=f"publish_one:{video.id}:{video.recovery_round}", shop_pk=video.shop_pk,
        device_serial=video.device_serial, resources=[], input=inputs,
        input_hash=canonical_hash(inputs), status="leased", execution_session_id=owner.id,
        owner_generation=1, control_version=batch.control_version,
        lease_expires_at=now + timedelta(seconds=LEASE_SECONDS), started_at=now,
    )
    session.add(action)
    session.flush()
    queue_event(session, actor=owner.actor, kind="action.claimed", batch_id=batch.id,
                action_id=action.id, payload={"ownerGeneration": 1, "registered": True})
    batch.row_version += 1
    return action


def start_publication(session: Session, actor: str, params: dict) -> dict:
    """Register one video before the upload starts, or report why it is skipped.

    The publisher declares ``(shop, device, video hash, path, caption)``; the
    server keeps the row as ``sending`` and hands back a leased ``publish_one``
    action. A second declaration of the same hash in the same day is never
    published: it is reported as posted, pending, or failed at the round limit.
    """
    execution_session(session, actor, params)

    def execute() -> dict:
        now = database_now(session)
        action, batch, owner = own_action(session, actor, params, for_update=True)
        if action.operation != "publish_device":
            raise DailyError("PUBLICATION_RUN_REQUIRED")
        if batch.deleted_at is not None or batch.phase in {"complete", "partial"}:
            raise DailyError("BATCH_CLOSED")
        if not _open_publish_window(session, batch):
            raise DailyError("PUBLISH_WINDOW_CLOSED")
        spec = _publication_spec(params)
        serial = action.device_serial or ""
        if spec["deviceSerial"] != serial:
            raise DailyError("DEVICE_IDENTITY_MISMATCH")
        video = session.scalar(select(DailyVideoTask).where(
            DailyVideoTask.batch_id == batch.id, DailyVideoTask.shop_pk == action.shop_pk,
            DailyVideoTask.video_hash == spec["sha256"],
        ).with_for_update())
        if video is not None and video.device_serial != serial:
            raise DailyError("PUBLICATION_ALREADY_ASSIGNED")
        if video is not None and (video.publish_status in {"submitted_unconfirmed", "published_verified"}):
            return {"status": "posted", "videoTaskId": str(video.id), "videoHash": video.video_hash, **_time(session)}
        live = None
        previous = None
        if video is not None:
            previous = session.scalar(select(DailyAction).where(
                DailyAction.video_task_id == video.id, DailyAction.operation == "publish_one",
            ).order_by(DailyAction.created_at.desc()).limit(1))
            live = session.scalar(select(DailyAction).where(
                DailyAction.video_task_id == video.id, DailyAction.operation == "publish_one",
                DailyAction.status.in_(["leased", "inflight"]),
                DailyAction.lease_expires_at > now,
            ).limit(1))
        if live is not None:
            if live.execution_session_id == owner.id:
                return {"status": "action", "videoTaskId": str(video.id),
                        "action": _action_wire(live, batch), **_time(session)}
            raise DailyError("PUBLICATION_IN_PROGRESS")
        if video is not None:
            status = video.publish_status
            if status in {"sending", "blocked", "unknown"}:
                # Only an attempt that never authorized submit is provably safe
                # to repeat. Anything else may already be on the platform.
                if status == "sending" and (previous is None or previous.write_intent is False):
                    pass
                else:
                    return {"status": "pending", "videoTaskId": str(video.id),
                            "reasonCode": "PUBLICATION_UNRESOLVED", **_time(session)}
            if previous is not None and previous.status not in {"leased", "inflight"}:
                if video.recovery_round >= MAX_RECOVERY_ROUNDS:
                    return {"status": "failed_limit", "videoTaskId": str(video.id),
                            "reasonCode": video.last_error or "RECOVERY_LIMIT", **_time(session)}
                video.recovery_round += 1
        if video is None:
            video = DailyVideoTask(
                batch_id=batch.id, shop_pk=action.shop_pk, publication_key=spec["publicationKey"],
                device_serial=serial, product_id=spec["productId"], video_hash=spec["sha256"],
                video_path=spec["relativePath"], publication_marker=spec["publicationMarker"],
                snapshot=spec, publish_status="sending",
            )
            savepoint = session.begin_nested()
            session.add(video)
            try:
                session.flush()
            except IntegrityError as error:
                # Another phone registered the same hash between the read and
                # the insert. Its row stays authoritative; never publish twice.
                savepoint.rollback()
                raise DailyError("PUBLICATION_ALREADY_ASSIGNED") from error
            savepoint.commit()
        else:
            video.snapshot = spec
            video.video_path = spec["relativePath"]
            video.product_id = spec["productId"]
            video.publication_marker = spec["publicationMarker"]
            video.publish_status = "sending"
            video.last_error = None
            session.flush()
        child = _lease_publication(session, batch, video, owner, now)
        return {"status": "action", "videoTaskId": str(video.id), "action": _action_wire(child, batch), **_time(session)}

    return idempotent(session, actor, "start_publication", params, execute)


def _enqueue_video(session: Session, batch: DailyBatch, video: DailyVideoTask, operation: str, *, suffix: str = "0") -> DailyAction:
    browser = operation in {"link_one", "verify_link"}
    resources = [f"browser:shop:{video.shop_pk}", "link:global"] if browser else [f"device:{video.device_serial}"]
    inputs = {**video.snapshot, "shopPk": video.shop_pk, "videoTaskId": str(video.id), "platformVideoId": video.platform_video_id, "recoveryRound": video.recovery_round}
    if operation == "verify_submission":
        original = session.scalar(select(DailyAction).where(DailyAction.video_task_id == video.id, DailyAction.operation == "publish_one", DailyAction.result.is_not(None)).order_by(DailyAction.created_at.desc()).limit(1))
        if original and original.result:
            inputs["runId"] = original.result.get("facts", {}).get("runId")
    return enqueue(session, batch=batch, operation=operation, logical_key=f"{operation}:{video.id}:{suffix}", shop_pk=video.shop_pk, device_serial=None if browser else video.device_serial, resources=resources, inputs=inputs, video_task_id=video.id)


def get_batch(session: Session, actor: str, params: dict) -> dict:
    batch = session.get(DailyBatch, identifier(params.get("batchId"), "batchId"))
    if batch is None:
        raise DailyError("BATCH_NOT_FOUND", 404)
    return _summary(session, batch)


def get_summary(session: Session, actor: str, params: dict) -> dict:
    return get_batch(session, actor, params)


def list_batches(session: Session, actor: str, params: dict) -> dict:
    query = select(DailyBatch).where(DailyBatch.deleted_at.is_(None)).order_by(DailyBatch.id)
    if params.get("cursor"):
        query = query.where(DailyBatch.id > identifier(params["cursor"], "cursor"))
    limit = min(100, max(1, int(params.get("limit", 30))))
    rows = list(session.scalars(query.limit(limit + 1)))
    return {"items": [_summary(session, b) for b in rows[:limit]], "nextCursor": str(rows[limit - 1].id) if len(rows) > limit else None, **_time(session)}


def register_execution_session(session: Session, actor: str, params: dict) -> dict:
    token = require_text(params, "sessionToken", max_length=1000)
    if len(token) < 32:
        raise DailyError("SESSION_TOKEN_TOO_SHORT", 422)
    if str(params.get("protocolVersion", "1")) != "1":
        raise DailyError("UNSUPPORTED_PROTOCOL_VERSION", 422)

    def execute() -> dict:
        grant = session.get(DailyExecutorGrant, actor)
        if grant is None or not grant.enabled:
            raise DailyError("EXECUTOR_GRANT_REQUIRED", 403)
        resources = params.get("resources", [])
        operations = params.get("operations", [])
        shops = params.get("shopPks", [])
        if not all(isinstance(v, list) for v in (resources, operations, shops)):
            raise DailyError("INVALID_EXECUTOR_SCOPE", 422)
        if any(not isinstance(v, str) for v in resources + operations) or any(type(v) is not int for v in shops):
            raise DailyError("INVALID_EXECUTOR_SCOPE", 422)
        if not set(resources).issubset(grant.resources) or not set(operations).issubset(grant.operations) or not set(shops).issubset(grant.shop_pks):
            raise DailyError("EXECUTOR_SCOPE_FORBIDDEN", 403)
        if not resources or not operations or not shops or not set(operations).issubset(OPERATIONS):
            raise DailyError("EMPTY_OR_UNSUPPORTED_EXECUTOR_SCOPE", 422)
        row = DailyExecutionSession(
            actor=actor, request_id=params["requestId"], token_hash=hashlib.sha256(token.encode()).hexdigest(),
            client_instance=require_text(params, "clientInstance"), protocol_version="1",
            resources=sorted(set(resources)), operations=sorted(set(operations)), shop_pks=sorted(set(shops)), grant_version=grant.version,
        )
        session.add(row)
        session.flush()
        return {"executionSessionId": str(row.id), "resources": row.resources, "operations": row.operations, "shopPks": row.shop_pks, "heartbeatSeconds": 10, **_time(session)}

    return idempotent(session, actor, "register_execution_session", params, execute)


def _expire(session: Session, batch: DailyBatch) -> None:
    now = database_now(session)
    expired = list(session.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id, DailyAction.status.in_(["leased", "inflight"]), DailyAction.lease_expires_at <= now)))
    if not expired:
        return
    now = database_now(session)
    for action in expired:
        # Conditional status change: a concurrent finish may have settled this
        # action after our snapshot, and must not be overwritten back to orphaned.
        changed = session.execute(update(DailyAction).where(
            DailyAction.id == action.id,
            DailyAction.status.in_(["leased", "inflight"]),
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
                video.publish_status = "unknown"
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
        DailyBatch.phase.not_in(["complete", "partial"]),
        DailyBatch.deleted_at.is_(None),
    ).order_by(DailyBatch.business_date, DailyBatch.id).limit(limit)))
    return sum(1 for batch_id in ids if advance_batch(session, batch_id, wait=False))


def _advance(session: Session, batch: DailyBatch) -> None:
    """Legacy frozen plans keep their recovery/linking flow; new batches do not."""
    frozen = session.scalar(select(DailyStorePlan.id).where(DailyStorePlan.batch_id == batch.id).limit(1))
    if frozen is not None:
        return _advance_planned(session, batch)
    return _advance_registered(session, batch)


def _advance_planned(session: Session, batch: DailyBatch) -> None:
    """Persist automatic recovery rounds and downstream actions, never execute I/O."""
    if batch.phase in {"complete", "partial"} or batch.deleted_at is not None:
        return
    videos = _videos(session, batch)
    actions = list(session.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id)))
    if batch.phase == "planned" and any(a.status != "queued" for a in actions):
        # Promoting here (under the batch lock) keeps claim out of the batch row.
        batch.phase = "publishing"
        batch.row_version += 1
    publish_open = _open_publish_window(session, batch)
    publish_expired = _publish_window_expired(session, batch)
    if batch.phase in {"planned", "publishing"} and publish_expired:
        # A never-started action is known not to have submitted. At cutoff it
        # becomes a reportable gap; active/unknown writes remain unresolved.
        for action in actions:
            if action.operation == "publish_one" and action.status == "queued" and not action.write_intent:
                video = session.get(DailyVideoTask, action.video_task_id)
                if video and video.publish_status in {"planned", "failed_unsubmitted"}:
                    # Conditional: a claim may have taken this row since the
                    # snapshot above; only a still-queued action is cancelled.
                    changed = session.execute(update(DailyAction).where(
                        DailyAction.id == action.id, DailyAction.status == "queued",
                    ).values(status="cancelled", result={"outcome": "failed_unsubmitted", "reasonCode": "PUBLISH_WINDOW_CLOSED"})).rowcount
                    if changed != 1:
                        continue
                    video.publish_status = "failed_unsubmitted"
                    video.last_error = "PUBLISH_WINDOW_CLOSED"
    if batch.phase in {"planned", "publishing"} and publish_open:
        for serial in sorted({v.device_serial for v in videos}):
            if any(a.device_serial == serial and a.operation == "publish_one" and a.status in {"queued", *ACTIVE_ACTIONS} for a in actions):
                continue
            eligible = [v for v in videos if v.device_serial == serial and v.publish_status == "failed_unsubmitted"]
            if not eligible:
                continue
            round_no = int(session.scalar(select(func.max(DailyRecoveryRound.round_no)).where(DailyRecoveryRound.batch_id == batch.id, DailyRecoveryRound.device_serial == serial)) or 0) + 1
            if round_no > MAX_RECOVERY_ROUNDS:
                continue
            probe = next((a for a in actions if a.device_serial == serial), None)
            if probe is not None and holds_for_action(session, probe):
                continue
            session.add(DailyRecoveryRound(batch_id=batch.id, device_serial=serial, round_no=round_no, video_ids=[str(v.id) for v in eligible]))
            for video in eligible:
                video.recovery_round = round_no
                video.publish_status = "planned"
                _enqueue_video(session, batch, video, "publish_one", suffix=str(round_no))
    session.flush()
    actions = list(session.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id)))
    _enqueue_candidate_scans(session, batch, videos, actions)
    published = [v for v in videos if v.publish_status == "published_verified"]
    if not videos or not all(v.publish_status == "published_verified" or (v.publish_status == "failed_unsubmitted" and (v.recovery_round >= MAX_RECOVERY_ROUNDS or publish_expired)) for v in videos):
        session.flush()
        return
    if any(a.status in {*ACTIVE_ACTIONS, "blocked"} or holds_for_action(session, a) for a in actions):
        return
    if any(a.operation in {"publish_one", "verify_submission"} and a.status == "queued" for a in actions):
        return
    if session.scalar(select(DailyResourceLease.resource_key).where(DailyResourceLease.action_id.in_([a.id for a in actions]), DailyResourceLease.state == "quarantined").limit(1)):
        return
    prechecks = [a for a in actions if a.operation == "precheck_device"]
    if not prechecks or not all(a.status == "settled" and a.result and a.result.get("outcome") == "precheck_passed" for a in prechecks):
        return
    last_submission = max((v.submitted_at for v in published if v.submitted_at), default=None)
    if published and (last_submission is None or database_now(session) < last_submission + timedelta(seconds=batch.policy.get("linkWaitSeconds", 600))):
        return
    if batch.policy.get("linkEnabled", True):
        if batch.phase != "linking":
            batch.phase = "linking"
            batch.row_version += 1
        for video in published:
            if video.link_status == "not_started":
                video.link_status = "pending"
                _enqueue_video(session, batch, video, "link_one")
        if not all(v.link_status == "linked_verified" for v in published):
            session.flush()
            return
        for shop in sorted({v.shop_pk for v in published}):
            enqueue(session, batch=batch, operation="audit_batch", logical_key=f"audit:{batch.id}:{shop}", shop_pk=shop, resources=[f"browser:shop:{shop}", "link:global"], inputs={"shopPk": shop, "videoTaskIds": sorted(str(v.id) for v in published if v.shop_pk == shop), "expectedLinks": [{"videoTaskId": str(v.id), "platformVideoId": v.platform_video_id, "productId": v.product_id, "deviceSerial": v.device_serial} for v in published if v.shop_pk == shop], "planRevision": batch.revision})
        audits = list(session.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id, DailyAction.operation == "audit_batch")))
        if published and (not audits or not all(a.status == "settled" and a.result and a.result.get("outcome") == "audit_passed" for a in audits)):
            return
    # Product linking is a separate chain. With it disabled the batch closes the
    # phones out as soon as publishing settles, instead of waiting for a browser.
    for serial in sorted({v.device_serial for v in videos}):
        shop = next(v.shop_pk for v in videos if v.device_serial == serial)
        precheck = next((a for a in actions if a.operation == "precheck_device" and a.device_serial == serial and a.result), None)
        originals = (precheck.result or {}).get("facts", {}).get("screenOriginals") if precheck else None
        enqueue(session, batch=batch, operation="closeout_device", logical_key=f"closeout:{batch.id}:{serial}", shop_pk=shop, device_serial=serial, resources=[f"device:{serial}"], inputs={"deviceSerial": serial, "planRevision": batch.revision, "screenOriginals": originals, "noInFlight": True})
    closeouts = list(session.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id, DailyAction.operation == "closeout_device")))
    if closeouts and all(a.status == "settled" and a.result and a.result.get("outcome") == "closed_out" for a in closeouts):
        batch.phase = "complete" if len(published) == len(videos) else "partial"
        batch.row_version += 1
    session.flush()


def _advance_registered(session: Session, batch: DailyBatch) -> None:
    """Close out the day without any frozen plan.

    Publishing hosts declare each video when they start it, so the batch only
    tracks runs, their per-device closeouts, and terminal bookkeeping. Nothing
    here invents work or decides what should have been published.
    """
    if batch.phase in {"complete", "partial"} or batch.deleted_at is not None:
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
    unsettled = [a for a in actions if a.status in {"queued", "leased", "inflight", "blocked", "orphaned"}]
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


def _enqueue_candidate_scans(session: Session, batch: DailyBatch, videos: list[DailyVideoTask], actions: list[DailyAction]) -> None:
    if batch.phase not in {"planned", "publishing"}:
        return
    # A stopped upload may quarantine its phone while later videos remain
    # queued. Read-only platform reconciliation must be able to unblock that
    # device; only actual/unknown active publishers postpone the scan.
    if any(a.operation == "publish_one" and a.status in ACTIVE_ACTIONS for a in actions):
        return
    for shop in sorted({v.shop_pk for v in videos}):
        missing = [v for v in videos if v.shop_pk == shop and v.submitted_at and not v.platform_video_id]
        if not missing:
            continue
        latest = max(v.submitted_at for v in missing if v.submitted_at)
        if database_now(session) < latest + timedelta(seconds=batch.policy.get("linkWaitSeconds", 600)):
            continue
        expected = [{**v.snapshot, "videoTaskId": str(v.id), "submittedAt": iso(v.submitted_at)} for v in missing]
        key = canonical_hash([{ "id": str(v.id), "submitted": iso(v.submitted_at)} for v in missing])
        enqueue(session, batch=batch, operation="scan_link_candidates", logical_key=f"scan:{batch.id}:{shop}:{key}", shop_pk=shop,
            resources=[f"browser:shop:{shop}", "link:global"],
            inputs={"shopPk": shop, "businessDate": batch.business_date.isoformat(), "expectedVideos": expected, "planRevision": batch.revision})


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


def _ineligible_reason(session: Session, action: DailyAction, batch: DailyBatch, passes: dict | None = None) -> str | None:
    """Why this queued action cannot be handed to an executor, or ``None``.

    The code is returned to the claiming client so a phone that sees nothing to
    do can tell "no work" apart from "this store is blocked", without parsing
    batches or reading the database.
    """
    holds = holds_for_action(session, action)
    if holds:
        return "HOLD:" + ",".join(sorted({hold.kind for hold in holds}))
    if action.operation == "publish_one":
        if batch.phase == "linking":
            return "BATCH_LINKING"
        if not _open_publish_window(session, batch):
            return "PUBLISH_WINDOW_CLOSED"
        if not _store_precondition_passed(session, batch, action.shop_pk, passes,
                                           serial=action.device_serial):
            return "STORE_PRECONDITION_NOT_PASSED"
    return None


def _resource_states(session: Session, keys: list[str]) -> dict[str, str]:
    rows = session.execute(select(DailyResourceLease.resource_key, DailyResourceLease.state).where(
        DailyResourceLease.resource_key.in_(keys))).all()
    return {key: state for key, state in rows}


def _claim_candidate(session: Session, owner: DailyExecutionSession, action: DailyAction,
                     batch: DailyBatch, now) -> bool:
    """Lease one action and its resources optimistically.

    A lost race leaves no trace: the savepoint rolls back both the action and
    any resource rows already taken, and PostgreSQL releases advisory locks
    acquired after it. Callers move on to the next candidate.
    """
    if any(key.startswith("device:") and not try_lock_device_slot(session, key.removeprefix("device:"))
           for key in action.resources):
        return False
    input_value, input_hash = action.input, action.input_hash
    if action.operation == "verify_human_resolution":
        # The incident's prior executor released with positive no-in-flight
        # evidence (or an operator reconciled it). Observation only; the hold
        # is not cleared by claiming it.
        input_value = {**action.input, "noInFlight": True}
        input_hash = canonical_hash(input_value)
    savepoint = session.begin_nested()
    try:
        # A phone or account that was never leased has no resource row yet; the
        # conditional update below would then match nothing and look like a lost
        # race forever. Create the idle row first, exactly like lock_resources.
        for key in sorted(set(action.resources)):
            session.execute(pg_insert(DailyResourceLease).values(
                resource_key=key, generation=0, state="idle",
            ).on_conflict_do_nothing())
        taken = session.execute(
            update(DailyAction)
            .where(DailyAction.id == action.id, DailyAction.status == "queued")
            .values(status="leased", execution_session_id=owner.id,
                    owner_generation=DailyAction.owner_generation + 1,
                    control_version=batch.control_version,
                    lease_expires_at=now + timedelta(seconds=LEASE_SECONDS),
                    started_at=now, input=input_value, input_hash=input_hash)
        ).rowcount
        if taken != 1:
            savepoint.rollback()
            return False
        for key in sorted(set(action.resources)):
            changed = session.execute(
                update(DailyResourceLease)
                .where(DailyResourceLease.resource_key == key, DailyResourceLease.state == "idle")
                .values(state="leased", action_id=action.id, execution_session_id=owner.id,
                        generation=DailyResourceLease.generation + 1,
                        lease_expires_at=now + timedelta(seconds=LEASE_SECONDS))
            ).rowcount
            if changed != 1:
                savepoint.rollback()
                return False
    except IntegrityError:
        # uq_daily_session_active_slot: this session already holds an action.
        savepoint.rollback()
        return False
    savepoint.commit()
    session.refresh(action)
    return True


def _eligible(session: Session, action: DailyAction, batch: DailyBatch) -> bool:
    return _ineligible_reason(session, action, batch) is None


_REASON_PRIORITY = (
    "RESOURCE_QUARANTINED", "STORE_PRECONDITION_NOT_PASSED", "MANUAL_DEVICE_BUSY",
    "PUBLISH_WINDOW_CLOSED", "BATCH_LINKING", "RESOURCE_BUSY",
)
# Bounded optimistic scan: losers of a race move on instead of retrying the
# same row, so one poll never walks a whole day's queue.
CLAIM_CANDIDATE_LIMIT = 32


def _top_reason(entries: list[dict]) -> str:
    codes = [entry["code"] for entry in entries]
    hold = next((code for code in codes if code.startswith("HOLD:")), None)
    if hold is not None:
        return hold
    return next((code for code in _REASON_PRIORITY if code in codes), codes[0])


def _ensure_device_work(session: Session, owner: DailyExecutionSession, now) -> None:
    """Create this phone's day work on demand: precheck, then one publish run.

    The server does not know what materials exist. It only decides whether this
    bound phone may run today, and how many times a failed run may be retried.
    """
    day = now.astimezone(ZoneInfo("Asia/Shanghai")).date()
    for resource in owner.resources:
        if not resource.startswith("device:"):
            continue
        serial = resource.removeprefix("device:")
        binding = session.get(DailyDeviceBinding, serial)
        if binding is None or not binding.enabled or binding.shop_pk not in owner.shop_pks:
            continue
        batch = session.scalar(select(DailyBatch).where(
            DailyBatch.workflow_key == WORKFLOW_KEY, DailyBatch.business_date == day,
            DailyBatch.deleted_at.is_(None),
        ))
        # The runner announces the day itself; an absent or legacy batch is not
        # turned into self-reported work from here.
        if batch is None or batch.policy.get("selfReported") is not True:
            continue
        if batch.phase in {"complete", "partial"} or batch.deleted_at is not None:
            continue
        if session.scalar(select(DailyStorePlan.id).where(DailyStorePlan.batch_id == batch.id).limit(1)):
            continue
        if not _open_publish_window(session, batch):
            continue
        actions = list(session.scalars(select(DailyAction).where(
            DailyAction.batch_id == batch.id, DailyAction.device_serial == serial,
        )))
        prechecks = [a for a in actions if a.operation == "precheck_device"]
        if not prechecks:
            enqueue(session, batch=batch, operation="precheck_device",
                    logical_key=f"precheck:{batch.id}:{serial}", shop_pk=binding.shop_pk,
                    device_serial=serial, resources=[f"device:{serial}"],
                    inputs={"deviceSerial": serial})
            continue
        if not any(a.status == "settled" and a.result
                   and a.result.get("outcome") == "precheck_passed" for a in prechecks):
            continue
        runs = [a for a in actions if a.operation == "publish_device"]
        if any(a.status in {"queued", "leased", "inflight", "blocked", "orphaned"} for a in runs):
            continue
        settled = [a for a in runs if a.status == "settled"]
        unresolved = any(
            (a.result or {}).get("outcome") == "unknown"
            or int((a.result or {}).get("facts", {}).get(key) or 0)
            for a in settled for key in ("failed", "unknown")
        )
        if settled and not unresolved:
            continue
        if len(runs) >= MAX_RECOVERY_ROUNDS + 1:
            continue
        enqueue(session, batch=batch, operation="publish_device",
                logical_key=f"publish_device:{batch.id}:{serial}:{len(runs) + 1}",
                shop_pk=binding.shop_pk, device_serial=serial, resources=[f"device:{serial}"],
                inputs={"deviceSerial": serial, "shopPk": binding.shop_pk,
                        "businessDate": batch.business_date.isoformat()})
    session.flush()


def claim_work(session: Session, actor: str, params: dict) -> dict:
    owner = execution_session(session, actor, params)

    def execute() -> dict:
        # Serializes two slots/requests for this execution session only.
        advisory_lock(session, f"session:{owner.id}")
        # A fresh, authenticated poll is activity even when no work is eligible.
        # Replaying a cached request does not manufacture a new last-seen time.
        owner.last_seen_at = database_now(session)
        own = session.scalar(select(DailyAction).where(DailyAction.execution_session_id == owner.id, DailyAction.status.in_(["leased", "inflight"])))
        if own is not None and own.lease_expires_at and own.lease_expires_at > database_now(session):
            batch = session.get(DailyBatch, own.batch_id)
            assert batch is not None
            return {"status": "action", "action": _action_wire(own, batch), **_time(session)}

        blocked: list[dict] = []
        seen: set[tuple] = set()
        precheck_passes: dict[tuple, bool] = {}

        def record(code: str, action: DailyAction) -> None:
            key = (code, str(action.batch_id), action.shop_pk, action.device_serial)
            if key in seen:
                return
            seen.add(key)
            blocked.append({"code": code, "operation": action.operation,
                            "batchId": str(action.batch_id), "shopPk": action.shop_pk,
                            "deviceSerial": action.device_serial})

        # One query, no batch sweep, no blanket resource lock: candidates are
        # limited to this executor's shops and resources. Contention between
        # phones surfaces only as a lost conditional update on the same row.
        now = database_now(session)
        _ensure_device_work(session, owner, now)
        candidates = list(session.scalars(select(DailyAction).join(
            DailyBatch, DailyBatch.id == DailyAction.batch_id,
        ).where(
            DailyAction.status == "queued",
            # A human recheck is a read-only observation of one hold; it must
            # stay claimable even when the hold's batch was voided afterwards.
            or_(
                and_(DailyBatch.deleted_at.is_(None),
                     DailyBatch.phase.not_in(["complete", "partial"])),
                DailyAction.operation == "verify_human_resolution",
            ),
            DailyAction.shop_pk.in_(owner.shop_pks),
            DailyAction.operation.in_(owner.operations),
            DailyAction.resources.contained_by(owner.resources),
        ).order_by(DailyAction.created_at, DailyAction.id).limit(CLAIM_CANDIDATE_LIMIT)))
        candidates.sort(key=lambda a: 0 if a.operation == "verify_human_resolution" else 1)
        contended = False
        blocked_batches: list = []
        for action in candidates:
            batch = session.get(DailyBatch, action.batch_id)
            assert batch is not None
            if batch.id not in blocked_batches:
                blocked_batches.append(batch.id)
            reason = _ineligible_reason(session, action, batch, precheck_passes)
            if reason is not None:
                record(reason, action)
                continue
            states = _resource_states(session, action.resources)
            busy = next(((key, state) for key, state in states.items() if state != "idle"), None)
            if busy is not None:
                record("RESOURCE_QUARANTINED" if busy[1] == "quarantined" else "RESOURCE_BUSY", action)
                continue
            if any(manual_device_busy(session, key.removeprefix("device:")) for key in action.resources if key.startswith("device:")):
                record("MANUAL_DEVICE_BUSY", action)
                continue
            if not _claim_candidate(session, owner, action, batch, now):
                # Another phone won this row or its resources; try the next.
                contended = True
                continue
            queue_event(session, actor=actor, kind="action.claimed", batch_id=batch.id,
                        action_id=action.id, payload={"ownerGeneration": action.owner_generation})
            session.flush()
            return {"status": "action", "action": _action_wire(action, batch), **_time(session)}

        # Nothing handed out: settle expired leases so a dead executor's phone is
        # quarantined instead of sitting leased forever. Bounded to the batches
        # this session covers, and skipped when another session is advancing.
        scoped = list(session.scalars(select(DailyBatch.id).where(
            DailyBatch.phase.not_in(["complete", "partial"]),
            DailyBatch.deleted_at.is_(None),
        ).order_by(DailyBatch.business_date.desc(), DailyBatch.id.desc()).limit(3)))
        expired = None
        if blocked_batches or scoped:
            expired = session.scalar(select(DailyAction.batch_id).where(
                DailyAction.batch_id.in_(blocked_batches or scoped),
                DailyAction.status.in_(["leased", "inflight"]),
                DailyAction.lease_expires_at <= now,
            ).limit(1))
        # Advance the batches this poll actually looked at; an arbitrary older
        # batch in the same shops must not be advanced instead of a blocked one.
        targets = [expired] if expired else blocked_batches[:2] or scoped[:1]
        for batch_id in targets:
            advance_batch(session, batch_id, wait=False)
        if contended:
            return {"status": "wait", "reason": "CLAIM_CONTENTION", "retryAfterSeconds": 1, **_time(session)}
        if blocked:
            # Status stays "wait": nothing can be handed out either way. The
            # extra fields tell an idle phone *why*, without turning a normal
            # "someone else is using this device" into a blocking incident.
            return {"status": "wait", "reason": _top_reason(blocked), "blocked": blocked[:20], "retryAfterSeconds": 60, **_time(session)}
        return {"status": "wait", "reason": "NO_ELIGIBLE_WORK", "retryAfterSeconds": 30, **_time(session)}

    return idempotent(session, actor, "claim_work", params, execute)


def heartbeat(session: Session, actor: str, params: dict) -> dict:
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
    execution_session(session, actor, params)

    def execute() -> dict:
        action, batch, owner = own_action(session, actor, params)
        step = require_text(params, "stepId")
        validate_step(action.operation, step, params.get("inputHash", ""), action.input_hash)
        if params.get("controlVersion") != batch.control_version:
            raise DailyError("CONTROL_VERSION_CHANGED")
        if holds_for_action(session, action):
            raise DailyError("RESOURCE_ON_HOLD")
        if action.operation == "publish_one" and batch.phase == "linking":
            raise DailyError("BATCH_LINKING_NO_NEW_PUBLICATION")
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
        action.status = "inflight"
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
        add_event(session, actor=actor, kind="captcha.required", batch_id=batch.id, action_id=action.id, incident_id=hold.id, payload={"incidentId": str(hold.id), "deviceSerial": action.device_serial, "shopPk": action.shop_pk, "reasonCode": facts.get("reasonCode"), "rowVersion": hold.version}, notify=True)
    else:
        hold.last_seen_at = now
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
        video.publish_status = "unknown" if action.write_intent else "blocked"
    return hold


def append_events(session: Session, actor: str, params: dict) -> dict:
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
        current = action.status in {"leased", "inflight"} and action.lease_expires_at is not None and action.lease_expires_at > database_now(session)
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
        if action.status not in {"leased", "inflight", "blocked"}:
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
                video.publish_status = "unknown" if action.write_intent else "blocked"
        elif outcome == "unknown":
            action.status = "settled" if action.operation in {"publish_one", "link_one", "publish_device"} else "blocked"
            quarantine = facts.get("noInFlight") is not True
            if video:
                if action.operation in {"publish_one", "verify_submission"}:
                    video.publish_status = "unknown"
                    if action.operation == "publish_one":
                        _enqueue_video(session, batch, video, "verify_submission", suffix=str(action.id))
                elif action.operation in {"link_one", "verify_link"}:
                    video.link_status = "unknown"
                    if action.operation == "link_one":
                        _enqueue_video(session, batch, video, "verify_link", suffix=str(action.id))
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
            # the identity unresolved until the strict marker scan supplies it.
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
        elif outcome == "candidates_observed":
            if action.operation != "scan_link_candidates" or facts.get("scanComplete") is not True or not isinstance(facts.get("rows"), list):
                raise DailyError("CANDIDATE_SCAN_INCOMPLETE")
            require_evidence(params)
            expected = {identifier(v["videoTaskId"]) for v in action.input["expectedVideos"]}
            matched = []
            ambiguous = []
            for candidate_video in _videos(session, batch):
                if candidate_video.id not in expected or candidate_video.shop_pk != action.shop_pk or candidate_video.submitted_at is None:
                    continue
                candidates = match_platform_candidates(facts["rows"], candidate_video.snapshot, candidate_video.submitted_at, now)
                available = []
                for candidate in candidates:
                    used = session.scalar(select(DailyVideoTask.id).where(DailyVideoTask.platform_video_id == candidate["platformVideoId"], DailyVideoTask.id != candidate_video.id).limit(1))
                    if used is None:
                        available.append(candidate)
                if len(available) != 1:
                    ambiguous.append(str(candidate_video.id))
                    continue
                candidate_video.platform_video_id = available[0]["platformVideoId"]
                candidate_video.publish_status = "published_verified"
                candidate_video.verified_at = now
                matched.append(str(candidate_video.id))
                # A completed tool call plus platform receipt can close the
                # upload uncertainty without assuming lease expiry stopped it.
                # A still-running/missing executor remains quarantined.
                for source in session.scalars(select(DailyAction).where(DailyAction.video_task_id == candidate_video.id, DailyAction.operation == "publish_one", DailyAction.status == "settled")):
                    if source.result and source.result.get("facts", {}).get("executorStopped") is True:
                        owned = list(session.scalars(select(DailyResourceLease).where(DailyResourceLease.action_id == source.id, DailyResourceLease.state == "quarantined")))
                        if owned and not manual_device_busy(session, candidate_video.device_serial):
                            _release(session, source)
                            queue_event(session, actor=actor, kind="resource.reconciled_from_platform", batch_id=batch.id, action_id=source.id, payload={"scanActionId": str(action.id), "platformVideoId": candidate_video.platform_video_id})
                for observation in session.scalars(select(DailyAction).where(DailyAction.video_task_id == candidate_video.id, DailyAction.operation == "verify_submission", DailyAction.status.in_(["queued", "blocked"]))):
                    prior = observation.result or {}
                    stopped = prior.get("facts", {}).get("executorStopped") is True and prior.get("facts", {}).get("noInFlight") is True
                    occupied = session.scalar(select(DailyResourceLease.resource_key).where(DailyResourceLease.action_id == observation.id, DailyResourceLease.state != "idle").limit(1))
                    if observation.write_intent or occupied or (observation.status == "blocked" and not stopped):
                        continue
                    # Preserve the failed observation and its evidence; only
                    # this video's stopped read is superseded by a unique,
                    # authoritative platform identity. Never cancel a writer.
                    observation.status = "cancelled"
                    observation.result = {**prior, "supersededByScanActionId": str(action.id), "supersededByPlatformVideoId": candidate_video.platform_video_id}
            action.result = {**action.result, "matchedVideoTaskIds": matched, "unresolvedVideoTaskIds": ambiguous}
            action.status = "settled" if not ambiguous else "blocked"
        elif outcome == "linked_verified":
            if action.operation not in {"link_one", "verify_link"} or video is None:
                raise DailyError("OUTCOME_NOT_ALLOWED")
            linked_evidence(facts, video.snapshot, video.platform_video_id, params)
            video.link_status = "linked_verified"
            action.status = "settled"
        elif outcome == "audit_passed":
            if action.operation != "audit_batch" or facts.get("scanComplete") is not True or set(facts.get("verifiedVideoTaskIds", [])) != set(action.input["videoTaskIds"]):
                raise DailyError("AUDIT_COVERAGE_INCOMPLETE")
            require_evidence(params)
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
                        source_video.publish_status = "planned"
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
    owner = execution_session(session, actor, params)
    action = session.get(DailyAction, identifier(params.get("actionId"), "actionId"))
    if action is None:
        raise DailyError("ACTION_NOT_FOUND", 404)
    if action.execution_session_id != owner.id:
        raise DailyError("ACTION_OWNER_MISMATCH", 403)
    batch = session.get(DailyBatch, action.batch_id)
    assert batch is not None
    return {"action": _action_wire(action, batch), **_time(session)}


def pause_batch(session: Session, actor: str, params: dict) -> dict:
    def execute() -> dict:
        batch = batch_get(session, params.get("batchId"))
        if batch.deleted_at is not None:
            raise DailyError("BATCH_NOT_FOUND", 404)
        if batch.phase in {"complete", "partial"}:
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
            DailyAction.batch_id == batch.id, DailyAction.status.in_(["leased", "inflight"])))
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
    query = select(DailyBatch).where(DailyBatch.phase.not_in(["complete", "partial"]), DailyBatch.deleted_at.is_(None))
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
    batch = batch_get(session, initial.batch_id)
    hold = session.scalar(select(DailyHold).where(DailyHold.id == hid).execution_options(populate_existing=True))
    assert hold is not None
    _version(params, hold.version)
    if hold.status == "resolved":
        raise DailyError("INCIDENT_ALREADY_RESOLVED")
    return hold, batch


def acknowledge_incident(session: Session, actor: str, params: dict) -> dict:
    def execute() -> dict:
        hold, batch = _incident_pair(session, params)
        if hold.status == "awaiting_human":
            hold.status = "acknowledged"
            hold.acknowledged_by = actor
            hold.version += 1
            add_event(session, actor=actor, kind="human.acknowledged", batch_id=batch.id, incident_id=hold.id, payload={"incidentId": str(hold.id)})
        return {**_hold_wire(hold), **_time(session)}
    return idempotent(session, actor, "acknowledge_incident", params, execute)


def request_recheck(session: Session, actor: str, params: dict) -> dict:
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
        hold.status = "resolution_check_requested"
        hold.requested_by = actor
        hold.version += 1
        action = enqueue(session, batch=batch, operation="verify_human_resolution", logical_key=f"human:{hold.id}:{hold.version}", shop_pk=source.shop_pk, device_serial=hold.scope_key, resources=[f"device:{hold.scope_key}"], inputs={"incidentId": str(hold.id), "incidentVersion": hold.version, "deviceSerial": hold.scope_key})
        hold.recheck_action_id = action.id
        add_event(session, actor=actor, kind="human.recheck_requested", batch_id=batch.id, incident_id=hold.id, payload={"incidentId": str(hold.id), "actionId": str(action.id), "rowVersion": hold.version})
        return {**_hold_wire(hold), **_time(session)}
    return idempotent(session, actor, "request_recheck", params, execute)


def read_events(session: Session, actor: str, params: dict) -> dict:
    advisory_lock(session, "event-stream")
    query = select(DailyEvent).order_by(DailyEvent.id)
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
            verify = "verify_link" if action.operation == "link_one" else "verify_submission"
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
