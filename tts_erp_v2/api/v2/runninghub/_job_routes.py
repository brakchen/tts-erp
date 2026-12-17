"""RunningHub 任务路由：任务详情、定价解析、恢复与重试。"""


from __future__ import annotations

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import require_role_at_least
from tts_erp_v2.db.models.runninghub import (
    GenerationAttempt,
    GenerationBatch,
    GenerationJob,
    new_id,
)
from tts_erp_v2.runninghub.repository import (
    STOPPING_BATCH_STATES,
    complete_batch,
)

from ._batch_routes import _batch, _job_out
from ._runtime import SessionDep, _actor, router
from ._schemas import ResolutionIn


def _job(session: Session, job_id: str) -> GenerationJob:
    row = session.get(GenerationJob, job_id)
    if not row:
        raise HTTPException(404, "JOB_NOT_FOUND")
    return row


def _lock_batch_job(
    session: Session, job_id: str
) -> tuple[GenerationBatch, GenerationJob]:
    batch = _batch(session, _job(session, job_id).batch_id, lock=True)
    job = session.scalar(
        select(GenerationJob)
        .where(GenerationJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return batch, job


@router.get("/jobs/{job_id}")
def job_detail(job_id: str, session: SessionDep) -> dict:
    job = _job(session, job_id)
    # Only the columns the attempt payload reads.
    attempts = session.execute(
        select(
            GenerationAttempt.id,
            GenerationAttempt.number,
            GenerationAttempt.task_id,
            GenerationAttempt.cloud_status,
            GenerationAttempt.reserved,
            GenerationAttempt.request_hash,
            GenerationAttempt.asset_hashes,
            GenerationAttempt.receipt,
            GenerationAttempt.usage,
            GenerationAttempt.error,
            GenerationAttempt.last_polled_at,
            GenerationAttempt.resolution,
        )
        .where(GenerationAttempt.job_id == job.id)
        .order_by(GenerationAttempt.number)
    ).all()
    return {
        **_job_out(job),
        "attempts": [
            {
                "id": a.id,
                "number": a.number,
                "taskId": a.task_id,
                "cloudStatus": a.cloud_status,
                "reserved": a.reserved,
                "requestHash": a.request_hash,
                "assetHashes": a.asset_hashes,
                "receipt": a.receipt,
                "usage": a.usage,
                "error": a.error,
                "lastPolledAt": a.last_polled_at,
                "resolution": a.resolution,
            }
            for a in attempts
        ],
    }


@router.post("/jobs/{job_id}/resolve")
def resolve(
    job_id: str, body: ResolutionIn, request: Request, session: SessionDep
) -> dict:
    require_role_at_least(request, "readwrite")
    batch, job = _lock_batch_job(session, job_id)
    if (
        job.status != "SUBMISSION_UNKNOWN"
        or bool(body.taskId) == body.confirmedNotCreated
    ):
        raise HTTPException(409, "UNKNOWN_SUBMISSION_REQUIRES_ONE_RESOLUTION")
    attempt = session.get(GenerationAttempt, job.current_attempt_id)
    if attempt.task_id or (
        body.taskId
        and session.scalar(
            select(GenerationAttempt.id).where(GenerationAttempt.task_id == body.taskId)
        )
    ):
        raise HTTPException(409, "TASK_ID_ALREADY_ASSOCIATED")
    attempt.resolution = {
        "actor": _actor(request),
        "note": body.note,
        "confirmedNotCreated": body.confirmedNotCreated,
        "at": session.scalar(select(func.now())).isoformat(),
    }
    if body.taskId:
        attempt.task_id, job.status, attempt.cloud_status = (
            body.taskId,
            "QUEUED",
            "UNVERIFIED",
        )
    else:
        attempt.reserved, job.status, attempt.cloud_status = (
            False,
            "TERMINATED" if batch.status in STOPPING_BATCH_STATES else "FAILED",
            "CONFIRMED_NOT_CREATED",
        )
    attempt.lease_token, attempt.lease_until, attempt.next_poll_at = (
        new_id(),
        None,
        None,
    )
    job.error = None
    if batch.status == "TERMINATING":
        complete_batch(session, batch)
    session.commit()
    return job_detail(job.id, session)


@router.post("/jobs/{job_id}/recover")
def recover(job_id: str, session: SessionDep) -> dict:
    _, job = _lock_batch_job(session, job_id)
    attempt = (
        session.get(GenerationAttempt, job.current_attempt_id)
        if job.current_attempt_id
        else None
    )
    phases = {
        "DOWNLOAD_FAILED": "DOWNLOADING",
        "FINALIZE_FAILED": "FINALIZING",
        "TRACKING_INTERRUPTED": "QUEUED",
    }
    if job.status not in phases or not attempt or not attempt.task_id:
        raise HTTPException(409, "KNOWN_TASK_LOCAL_OR_TRACKING_FAILURE_REQUIRED")
    job.status, job.error = phases[job.status], None
    (
        attempt.lease_token,
        attempt.lease_until,
        attempt.next_poll_at,
        attempt.poll_failures,
    ) = new_id(), None, None, 0
    session.commit()
    return job_detail(job.id, session)


@router.post("/jobs/{job_id}/retry")
def retry(job_id: str, session: SessionDep) -> dict:
    batch, job = _lock_batch_job(session, job_id)
    if batch.status in STOPPING_BATCH_STATES:
        raise HTTPException(409, "BATCH_TERMINATION_REQUESTED")
    attempt = (
        session.get(GenerationAttempt, job.current_attempt_id)
        if job.current_attempt_id
        else None
    )
    if job.status not in {"FAILED", "PREPARATION_FAILED"} or (
        attempt and attempt.reserved
    ):
        raise HTTPException(409, "ONLY_CONFIRMED_FAILURE_CAN_REGENERATE")
    # Regeneration is explicit and produces another attempt when the batch is resumed.
    job.status, job.error = "PLANNED", None
    session.commit()
    return job_detail(job.id, session)
