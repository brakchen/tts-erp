"""Task creation and state-changing commands used by API handlers."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing import VideoPublishTask
from tts_erp_v2.db.optimistic import OptimisticConflictError, optimistic_retry
from tts_erp_v2.publishing.domain import (
    CANCELLABLE_RUNNING_STAGES,
    CleanupIntent,
    TaskStage,
    TaskStatus,
    object_cleanup_blocks_input,
    replace_upload_allowed,
    replacement_cleanup_pending,
    set_task_stage,
)
from tts_erp_v2.publishing.object_store import VideoObjectStore
from tts_erp_v2.publishing.observability import emit_publish_event
from tts_erp_v2.publishing.repository import (
    active_attempt_exists,
    claim_task_version,
    database_now,
    get_task,
    queue_task,
    release_lease,
)
from tts_erp_v2.storage.minio_client import ObjectNotFound

_BUCKET = os.environ.get("TIKTOK_PUBLISH_MINIO_BUCKET", "tiktok-video")
_PACKAGE = os.environ.get("ARTEMIS_APP_PACKAGE", "com.zhiliaoapp.musically")
MAX_UPLOAD_TICKET_TTL = timedelta(days=7)
_DEVICE_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_APP_PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")


def max_video_bytes() -> int:
    return int(os.environ.get("TIKTOK_PUBLISH_MAX_VIDEO_BYTES", str(500 * 1024 * 1024)))


def max_caption_chars() -> int:
    return int(os.environ.get("TIKTOK_PUBLISH_MAX_CAPTION_CHARS", "4000"))


def max_prompt_chars() -> int:
    return int(os.environ.get("TIKTOK_PUBLISH_MAX_PROMPT_CHARS", "4000"))


def configured_device_serial() -> str:
    return os.environ.get("ARTEMIS_DEVICE_SERIAL", "").strip()


def configured_bucket() -> str:
    return os.environ.get("TIKTOK_PUBLISH_MINIO_BUCKET", "tiktok-video").strip()


def upload_expires_at(
    store: VideoObjectStore, *, database_time: datetime | None = None
) -> datetime:
    """Return the DB-anchored cleanup fence for one issued PUT ticket."""
    expiry = getattr(store, "default_expiry", None)
    if not isinstance(expiry, timedelta):
        expiry = timedelta(
            seconds=int(os.environ.get("TIKTOK_PUBLISH_UPLOAD_TTL_SECONDS", "900"))
        )
    if expiry <= timedelta(0) or expiry > MAX_UPLOAD_TICKET_TTL:
        raise ValueError("UPLOAD_TTL_EXCEEDS_SAFE_MAX")
    return (database_time or datetime.now(UTC)) + expiry


def _issue_upload_ticket(
    session: Session, task: VideoPublishTask, store: VideoObjectStore
) -> tuple[str, datetime]:
    """Persist the ticket expiry before exposing its external PUT capability.

    The expiry fence is written under an optimistic ``row_version`` claim
    instead of a row lock: a concurrent editor of the task makes the guarded
    UPDATE miss and raises ``OptimisticConflictError``.
    """
    # URL creation is local and remains unobservable until this function returns.
    # Anchor the persisted fence after signing so cleanup cannot run before the
    # SDK-issued URL's lifetime ends.
    url = _presign_put(store, task.object_key, task.content_type)
    now = database_now(session)
    expires_at = upload_expires_at(store, database_time=now)
    fence = max(filter(None, (task.object_upload_expires_at, expires_at)))
    claimed = session.execute(
        update(VideoPublishTask)
        .where(
            VideoPublishTask.public_id == task.public_id,
            VideoPublishTask.row_version == task.row_version,
        )
        .values(object_upload_expires_at=fence, row_version=task.row_version + 1)
        .execution_options(synchronize_session="fetch")
    )
    if claimed.rowcount == 0:
        raise OptimisticConflictError()
    session.commit()
    return url, expires_at


def refresh_upload_ticket(
    session: Session, task_id: UUID, store: VideoObjectStore
) -> tuple[VideoPublishTask, str, datetime]:
    def attempt() -> tuple[VideoPublishTask, str, datetime]:
        task = get_task(session, task_id)
        if task is None:
            raise LookupError("TASK_NOT_FOUND")
        if task.stage != TaskStage.AWAITING_UPLOAD.value:
            raise TaskConflict("TASK_ACTION_NOT_ALLOWED", task)
        url, expires_at = _issue_upload_ticket(session, task, store)
        return task, url, expires_at

    try:
        return optimistic_retry(attempt, on_conflict=session.rollback)
    except OptimisticConflictError as exc:
        task = get_task(session, task_id)
        if task is None:
            raise LookupError("TASK_NOT_FOUND") from exc
        raise TaskConflict("TASK_VERSION_CONFLICT", task) from exc


class TaskConflict(ValueError):
    def __init__(self, code: str, task: VideoPublishTask) -> None:
        super().__init__(code)
        self.code = code
        self.task = task


@dataclass(frozen=True, slots=True)
class CreateCommand:
    client_request_id: UUID
    filename: str
    content_type: str
    size_bytes: int
    caption: str
    device_serial: str | None = None
    actor_user_id: int | None = None
    actor_key_hash: str | None = None


def normalize_caption(value: str) -> str:
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    if "\x00" in value:
        raise ValueError("caption contains NUL")
    return value


def original_basename(filename: str) -> str:
    """Return the bounded browser basename without object-key sanitization."""
    name = PurePosixPath(filename.replace("\\", "/")).name
    if not name or name in {".", ".."} or "\x00" in name:
        raise ValueError("INVALID_VIDEO_FILENAME")
    return name[:255]


def safe_filename(filename: str) -> str:
    name = original_basename(filename)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    return (stem or "video.mp4")[:180]


def _presign_put(store: VideoObjectStore, key: str, content_type: str) -> str:
    try:
        return cast(str, store.presign_put(key, content_type))
    except Exception as exc:
        raise ValueError("OBJECT_STORE_UNAVAILABLE") from exc


def _replay_existing_ticket(
    session: Session,
    task_id: UUID,
    command: CreateCommand,
    store: VideoObjectStore,
    *,
    caption: str,
    browser_filename: str,
) -> tuple[VideoPublishTask, str, bool]:
    """Replay path for an existing ``client_request_id`` row, with retry.

    Each attempt re-reads the task: after an optimistic conflict the previous
    snapshot is stale, and the retried read may reveal a state change (e.g. a
    concurrent cancel) that turns the replay into a plain idempotent return
    instead of a new ticket.
    """

    def attempt() -> tuple[VideoPublishTask, str, bool]:
        existing = get_task(session, task_id)
        if existing is None:
            raise LookupError("TASK_NOT_FOUND")
        owner_matches = (
            existing.created_by_user_id == command.actor_user_id
            and existing.created_by_key_hash == command.actor_key_hash
            if command.actor_user_id is not None or command.actor_key_hash is not None
            else existing.created_by_user_id is None
            and existing.created_by_key_hash is None
        )
        if not owner_matches:
            raise PermissionError("TASK_NOT_FOUND")
        if (
            existing.original_filename,
            existing.content_type,
            existing.size_bytes,
            existing.caption,
        ) != (
            browser_filename,
            command.content_type,
            command.size_bytes,
            caption,
        ):
            raise ValueError("IDEMPOTENCY_PAYLOAD_MISMATCH")
        if existing.stage != TaskStage.AWAITING_UPLOAD.value:
            return existing, "", True
        upload_url, _expires_at = _issue_upload_ticket(session, existing, store)
        return existing, upload_url, True

    try:
        return optimistic_retry(attempt, on_conflict=session.rollback)
    except OptimisticConflictError as exc:
        task = get_task(session, task_id)
        if task is None:
            raise LookupError("TASK_NOT_FOUND") from exc
        raise TaskConflict("TASK_VERSION_CONFLICT", task) from exc


def create_upload_ticket(
    session: Session,
    command: CreateCommand,
    store: VideoObjectStore,
    *,
    new_task_ready: Callable[[], bool] | None = None,
) -> tuple[VideoPublishTask, str, bool]:
    caption = normalize_caption(command.caption)
    browser_filename = original_basename(command.filename)
    object_filename = safe_filename(browser_filename)
    if command.content_type != "video/mp4" or not browser_filename.lower().endswith(
        ".mp4"
    ):
        raise ValueError("INVALID_VIDEO_TYPE")
    if not 0 < command.size_bytes <= max_video_bytes():
        raise ValueError("VIDEO_TOO_LARGE")
    if not caption.strip():
        raise ValueError("CAPTION_REQUIRED")
    if command.device_serial is None:
        device_serial = configured_device_serial()
        if not device_serial:
            raise ValueError("DEVICE_NOT_CONFIGURED")
    else:
        device_serial = command.device_serial.strip()
        if not _DEVICE_SERIAL_RE.fullmatch(device_serial):
            raise ValueError("DEVICE_SERIAL_INVALID")
    if getattr(store, "bucket", configured_bucket()) != configured_bucket():
        raise ValueError("PUBLISH_BUCKET_MISMATCH")
    if len(caption) > max_caption_chars():
        raise ValueError("CAPTION_TOO_LONG")
    # Plain read: the uq on client_request_id is the real race arbiter; the
    # ticket re-issue below guards itself with an optimistic row_version claim.
    existing = session.scalar(
        select(VideoPublishTask)
        .where(VideoPublishTask.client_request_id == command.client_request_id)
    )
    if existing:
        return _replay_existing_ticket(
            session,
            existing.public_id,
            command,
            store,
            caption=caption,
            browser_filename=browser_filename,
        )
    if new_task_ready is not None and not new_task_ready():
        raise ValueError("PUBLISH_WORKER_UNAVAILABLE")
    task_id = uuid4()
    generation = uuid4()
    now = database_now(session)
    key = f"video-publish/{now:%Y/%m}/{task_id}/{generation}/{object_filename}"
    task = VideoPublishTask(
        public_id=task_id,
        client_request_id=command.client_request_id,
        created_by_user_id=command.actor_user_id,
        created_by_key_hash=command.actor_key_hash,
        caption=caption,
        original_filename=browser_filename,
        object_filename=object_filename,
        content_type=command.content_type,
        size_bytes=command.size_bytes,
        object_bucket=getattr(store, "bucket", _BUCKET),
        object_key=key,
        object_generation=generation,
        status=TaskStatus.PENDING.value,
        stage=TaskStage.AWAITING_UPLOAD.value,
        stage_started_at=now,
        target_device_serial=device_serial,
        target_app_package=_PACKAGE,
    )
    session.add(task)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        # The concurrent winner's row is committed by definition of the
        # IntegrityError; a plain read sees it without a lock.
        winner = session.scalar(
            select(VideoPublishTask)
            .where(VideoPublishTask.client_request_id == command.client_request_id)
        )
        if winner is None:
            raise
        return _replay_existing_ticket(
            session,
            winner.public_id,
            command,
            store,
            caption=caption,
            browser_filename=browser_filename,
        )
    emit_publish_event(
        "publish_task_created",
        task_id=task.public_id,
        stage=task.stage,
        outcome=task.status,
    )
    task, upload_url, _expires_at = refresh_upload_ticket(
        session, task.public_id, store
    )
    return task, upload_url, False


def confirm_upload(
    session: Session,
    task_id: UUID,
    store: VideoObjectStore,
    *,
    expected_version: int | None = None,
) -> VideoPublishTask:
    """HEAD without a row lock, then claim the still-awaiting task optimistically."""
    observed = get_task(session, task_id)
    if observed is None:
        raise LookupError("TASK_NOT_FOUND")
    if observed.stage != TaskStage.AWAITING_UPLOAD.value:
        raise ValueError("TASK_ACTION_NOT_ALLOWED")
    if expected_version is None or observed.row_version != expected_version:
        raise ValueError("TASK_VERSION_CONFLICT")
    object_key = observed.object_key
    size_bytes = observed.size_bytes
    try:
        metadata = store.stat(object_key)
    except ObjectNotFound as exc:
        raise ValueError("UPLOAD_NOT_FOUND") from exc
    except Exception as exc:
        raise ValueError("OBJECT_STORE_UNAVAILABLE") from exc
    if metadata.get("size") != size_bytes:
        raise ValueError("UPLOAD_SIZE_MISMATCH")
    content_type = metadata.get("content_type")
    if not isinstance(content_type, str) or not content_type.strip():
        raise ValueError("UPLOAD_MIME_MISSING")
    if content_type.split(";", 1)[0].strip().lower() != "video/mp4":
        raise ValueError("UPLOAD_MIME_MISMATCH")
    etag = metadata.get("etag")
    if not isinstance(etag, str) or not etag.strip():
        raise ValueError("UPLOAD_ETAG_MISSING")

    session.expire_all()
    task = get_task(session, task_id)
    if task is None:
        raise LookupError("TASK_NOT_FOUND")
    if task.stage != TaskStage.AWAITING_UPLOAD.value:
        raise TaskConflict("TASK_ACTION_NOT_ALLOWED", task)
    if task.row_version != expected_version or task.object_key != object_key:
        raise TaskConflict("TASK_VERSION_CONFLICT", task)
    claim_task_version(session, task)
    now = database_now(session)
    task.object_etag = etag.strip()
    task.object_uploaded_at = now
    task.status = TaskStatus.PENDING.value
    set_task_stage(task, TaskStage.QUEUED, now=now)
    task.queued_at = now
    session.commit()
    emit_publish_event(
        "upload_confirmed",
        task_id=task.public_id,
        stage=task.stage,
        outcome=task.status,
    )
    return task


def replace_upload(session: Session, task_id: UUID) -> VideoPublishTask:
    task = get_task(session, task_id)
    if task is None:
        raise LookupError("TASK_NOT_FOUND")
    if task.status != TaskStatus.FAILED.value:
        raise ValueError("UPLOAD_REPLACEMENT_REQUIRED")
    if replacement_cleanup_pending(task):
        raise ValueError("CLEANUP_REQUIRED")
    if object_cleanup_blocks_input(task):
        raise ValueError("OBJECT_CLEANUP_IN_PROGRESS")
    if task.object_deleted_at is None:
        raise ValueError("UPLOAD_REPLACEMENT_REQUIRED")
    if not replace_upload_allowed(task):
        raise ValueError("RETRY_BUDGET_EXHAUSTED")
    claim_task_version(session, task)
    now = database_now(session)
    generation = uuid4()
    task.status = TaskStatus.PENDING.value
    set_task_stage(task, TaskStage.AWAITING_UPLOAD, now=now)
    task.object_generation = generation
    task.object_key = (
        f"video-publish/{now:%Y/%m}/{task.public_id}/{generation}/"
        f"{task.object_filename}"
    )
    task.object_upload_expires_at = None
    task.object_uploaded_at = None
    task.object_deleted_at = None
    task.object_etag = None
    task.object_sha256 = None
    for name in ("device", "spool", "object"):
        setattr(task, f"{name}_cleanup_status", "not_started")
        setattr(task, f"{name}_cleanup_error", None)
        setattr(task, f"{name}_cleanup_attempts", 0)
        setattr(task, f"{name}_cleanup_next_attempt_at", None)
    task.cleanup_intent = CleanupIntent.NONE.value
    task.cleanup_lease_owner = None
    task.cleanup_lease_expires_at = None
    task.cleanup_heartbeat_at = None
    release_lease(task)
    task.last_error_code = None
    task.last_error_message = None
    session.commit()
    return task


@dataclass(frozen=True, slots=True)
class SettingsCommand:
    """Pre-submission parameter edit (02 §9.5/§16.3).

    ``None`` means "field not supplied" and leaves the stored value alone; an
    empty ``prompt`` clears the override so the default body is used again.
    """

    prompt: str | None = None
    device_serial: str | None = None
    app_package: str | None = None


def update_settings(
    session: Session,
    task_id: UUID,
    command: SettingsCommand,
    *,
    expected_version: int | None = None,
) -> VideoPublishTask:
    """Edit publish parameters before Artemis admits the task (02 §16.3).

    ``params_locked_at`` is the permanent boundary: once it is set the phone
    owns the outcome and the parameters may never change again, so every later
    edit is refused with ``TASK_ALREADY_SUBMITTED``.
    """
    task = get_task(session, task_id)
    if task is None:
        raise LookupError("TASK_NOT_FOUND")
    if task.params_locked_at is not None:
        raise ValueError("TASK_ALREADY_SUBMITTED")
    if task.status != TaskStatus.PENDING.value:
        raise ValueError("TASK_BUSY")
    if expected_version is not None and expected_version != task.row_version:
        raise ValueError("TASK_VERSION_CONFLICT")
    # Validate every supplied field before touching the row: a rejected edit
    # must never leave half of the parameters written (02 §9.5).
    prompt = command.prompt
    if prompt is not None:
        prompt = prompt.replace("\r\n", "\n").replace("\r", "\n")
        if "\x00" in prompt:
            raise ValueError("PROMPT_INVALID")
        if len(prompt) > max_prompt_chars():
            raise ValueError("PROMPT_TOO_LONG")
    device_serial = command.device_serial
    if device_serial is not None:
        device_serial = device_serial.strip()
        if not _DEVICE_SERIAL_RE.fullmatch(device_serial):
            raise ValueError("DEVICE_SERIAL_INVALID")
    app_package = command.app_package
    if app_package is not None:
        app_package = app_package.strip()
        if not _APP_PACKAGE_RE.fullmatch(app_package):
            raise ValueError("APP_PACKAGE_INVALID")
    claim_task_version(session, task)
    if prompt is not None:
        task.prompt_override = prompt or None
    if device_serial is not None:
        task.target_device_serial = device_serial
    if app_package is not None:
        task.target_app_package = app_package
    session.commit()
    return task


def cancel_task(
    session: Session, task_id: UUID, store: VideoObjectStore
) -> VideoPublishTask:
    """Cancel an unpublished task (02 §6.5). Never deletes the source video."""
    task = get_task(session, task_id)
    if task is None:
        raise LookupError("TASK_NOT_FOUND")
    if task.params_locked_at is not None:
        # Artemis already accepted the publish: the phone owns the outcome.
        raise ValueError("TASK_ALREADY_SUBMITTED")
    claim_task_version(session, task)
    now = database_now(session)
    if task.status == TaskStatus.PENDING.value and task.stage in {
        TaskStage.AWAITING_UPLOAD.value,
        TaskStage.QUEUED.value,
        TaskStage.WAITING_DEVICE.value,
    }:
        task.status = TaskStatus.CANCELLED.value
        set_task_stage(task, TaskStage.DONE, now=now)
        task.completed_at = now
        release_lease(task)
        session.commit()
        return task
    if task.status == TaskStatus.RUNNING.value and (
        task.stage == TaskStage.DISPATCHING_ARTEMIS.value
    ):
        # The admission request is already in flight; the caller must retry
        # once the real outcome is visible instead of trusting a cancel flag
        # the worker would never read (02 §6.5).
        raise ValueError("TASK_SUBMITTING")
    if task.status == TaskStatus.RUNNING.value and (
        task.stage in CANCELLABLE_RUNNING_STAGES
    ):
        # The worker stops at the next stage boundary and never submits.
        task.cancel_requested = True
        session.commit()
        return task
    raise ValueError("TASK_ACTION_NOT_ALLOWED")


def retry_task(
    session: Session, task_id: UUID, store: VideoObjectStore | None = None
) -> VideoPublishTask:
    """Re-queue a failed task for another human-triggered round (02 §7.1).

    There is no attempt counter and no budget: a failed task may be retried as
    often as the operator needs, and the attempt history stays for display.
    """
    task = get_task(session, task_id)
    if task is None:
        raise LookupError("TASK_NOT_FOUND")
    if task.status != TaskStatus.FAILED.value or task.stage != TaskStage.DONE.value:
        raise ValueError("TASK_ACTION_NOT_ALLOWED")
    if object_cleanup_blocks_input(task):
        raise ValueError("OBJECT_CLEANUP_IN_PROGRESS")
    # Device/spool cleanup does NOT block retry (design §10.7: failed（可重试）→
    # 重试原任务). queue_task keeps the cleanup-gated marker so the readiness
    # gate still holds the task until the cleanup drains.
    if active_attempt_exists(session, task.id):
        raise ValueError("TASK_ACTION_NOT_ALLOWED")
    if task.object_uploaded_at is None or task.object_deleted_at is not None:
        raise ValueError("UPLOAD_REPLACEMENT_REQUIRED")
    if store is not None:
        try:
            store.stat(task.object_key)
        except ObjectNotFound as exc:
            # The retired object_cleanup_* statuses are never armed (02 §5.3):
            # no worker phase drains them, so writing one would strand the task
            # in preserve_state with a permanent 409 on every later retry. The
            # operator gets the same actionable signal on every attempt instead.
            raise ValueError("UPLOAD_REPLACEMENT_REQUIRED") from exc
        except Exception as exc:
            raise ValueError("OBJECT_STORE_UNAVAILABLE") from exc
    claim_task_version(session, task)
    queue_task(session, task)
    session.commit()
    return task
