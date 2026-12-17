"""每日批次创建、发送占位登记与批次/汇总查询。"""


from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyExecutionSession,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily._service_common import (
    WORKFLOW_KEY,
    _action_wire,
    _summary,
    _time,
)
from tts_erp_v2.publishing.daily._service_lifecycle import _open_publish_window
from tts_erp_v2.publishing.daily.domain import (
    LEASE_SECONDS,
    MAX_RECOVERY_ROUNDS,
    DailyError,
    canonical_hash,
    identifier,
    require_text,
)
from tts_erp_v2.publishing.daily.repository import (
    advisory_lock,
    database_now,
    enqueue,
    execution_session,
    idempotent,
    own_action,
    queue_event,
    require_legacy,
)

DEFAULT_POLICY = {"cutoff": "23:30"}


HASH_RE = re.compile(r"[0-9a-f]{64}")


MARKER_RE = re.compile(r"#tkd[0-9a-f]{32}")


def _shanghai_today() -> date:
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def _day_batch(session: Session, day: date, actor: str, *, policy_version: str = "v1",
               self_reported: bool = False) -> DailyBatch:
    """Return the workflow's root batch for one day, creating it once."""
    condition = (DailyBatch.workflow_key == WORKFLOW_KEY, DailyBatch.business_date == day,
                 DailyBatch.deleted_at.is_(None))
    advisory_lock(session, f"batch:{WORKFLOW_KEY}:{day.isoformat()}")
    batch = session.scalar(select(DailyBatch).where(*condition))
    if batch is not None:
        require_legacy(batch)
        if batch.policy_version != policy_version:
            raise DailyError("FROZEN_POLICY_CONFLICT")
        return batch
    if session.scalar(select(DailyBatch.id).where(
        *condition[:2], DailyBatch.policy.op("?")("executionMode")
    ).limit(1)):
        raise DailyError("EXECUTION_MODE_CONFLICT")
    policy = {**DEFAULT_POLICY, **({"selfReported": True} if self_reported else {})}
    batch = DailyBatch(workflow_key=WORKFLOW_KEY, business_date=day, timezone="Asia/Shanghai",
                       policy_version=policy_version, policy=policy, created_by=actor)
    session.add(batch)
    session.flush()
    queue_event(session, actor=actor, kind="batch.created", batch_id=batch.id,
                payload={"businessDate": day.isoformat(), "policyVersion": policy_version})
    return batch


def create_batch(session: Session, actor: str, params: dict) -> dict:
    """Ensure the day's root batch exists; no plan is frozen here.

    A payload that still carries ``storePlans`` takes the legacy frozen-plan
    path (kept for historical batches and their tests). New publishers never
    send one: they declare each video at send time.
    """
    if "executionMode" in params or "executionMode" in (params.get("policy") or {}):
        raise DailyError("EXECUTION_MODE_CONFLICT")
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
        if batch.deleted_at is not None or batch.phase in {"complete"}:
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
                DailyAction.status.in_(["leased"]),
                DailyAction.lease_expires_at > now,
            ).limit(1))
        if live is not None:
            if live.execution_session_id == owner.id:
                return {"status": "action", "videoTaskId": str(video.id),
                        "action": _action_wire(live, batch), **_time(session)}
            raise DailyError("PUBLICATION_IN_PROGRESS")
        if video is not None:
            status = video.publish_status
            if status in {"sending", "unknown"}:
                # Only an attempt that never authorized submit is provably safe
                # to repeat. Anything else may already be on the platform.
                if status == "sending" and (previous is None or previous.write_intent is False):
                    pass
                else:
                    return {"status": "pending", "videoTaskId": str(video.id),
                            "reasonCode": "PUBLICATION_UNRESOLVED", **_time(session)}
            if previous is not None and previous.status != "leased":
                if video.recovery_round >= MAX_RECOVERY_ROUNDS:
                    return {"status": "failed_limit", "videoTaskId": str(video.id),
                            "reasonCode": video.last_error or "RECOVERY_LIMIT", **_time(session)}
                video.recovery_round += 1
        if video is None:
            video = DailyVideoTask(
                batch_id=batch.id, shop_pk=action.shop_pk, device_serial=serial,
                product_id=spec["productId"], video_hash=spec["sha256"],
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
            video.product_id = spec["productId"]
            video.publish_status = "sending"
            video.last_error = None
            session.flush()
        child = _lease_publication(session, batch, video, owner, now)
        return {"status": "action", "videoTaskId": str(video.id), "action": _action_wire(child, batch), **_time(session)}

    return idempotent(session, actor, "start_publication", params, execute)


def _enqueue_video(session: Session, batch: DailyBatch, video: DailyVideoTask, operation: str, *, suffix: str = "0") -> DailyAction:
    inputs = {**video.snapshot, "shopPk": video.shop_pk, "videoTaskId": str(video.id), "platformVideoId": video.platform_video_id, "recoveryRound": video.recovery_round}
    if operation == "verify_submission":
        original = session.scalar(select(DailyAction).where(DailyAction.video_task_id == video.id, DailyAction.operation == "publish_one", DailyAction.result.is_not(None)).order_by(DailyAction.created_at.desc()).limit(1))
        if original and original.result:
            inputs["runId"] = original.result.get("facts", {}).get("runId")
    return enqueue(session, batch=batch, operation=operation, logical_key=f"{operation}:{video.id}:{suffix}", shop_pk=video.shop_pk, device_serial=video.device_serial, resources=[f"device:{video.device_serial}"], inputs=inputs, video_task_id=video.id)


def get_batch(session: Session, actor: str, params: dict) -> dict:
    batch = session.get(DailyBatch, identifier(params.get("batchId"), "batchId"))
    if batch is None:
        raise DailyError("BATCH_NOT_FOUND", 404)
    require_legacy(batch)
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
