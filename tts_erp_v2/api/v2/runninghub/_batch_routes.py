"""RunningHub 批次路由：计划预览、创建批次、批次查询、终止 / 继续 / 切换动作与批次任务列表。"""


from __future__ import annotations

from typing import Any, Literal

from fastapi import HTTPException, Query, Request
from minio.error import S3Error
from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.runninghub import (
    GenerationBatch,
    GenerationJob,
)
from tts_erp_v2.runninghub.media import MediaError
from tts_erp_v2.runninghub.planner import (
    PlanError,
    batch_summary,
    build_plan,
    config_snapshot,
    create_batch,
)
from tts_erp_v2.runninghub.repository import (
    STOPPING_BATCH_STATES,
    request_termination,
)
from tts_erp_v2.runninghub.workflow import SPEC, digest
from tts_erp_v2.storage.minio_client import MinioConfigError

from ._runtime import SessionDep, _actor, _profile, get_store, router
from ._schemas import BatchIn, PlanIn, StartIn, TerminateIn


def _plan(body: PlanIn, session: Session) -> list[dict]:
    try:
        return build_plan(
            session,
            [image.model_dump() for image in body.images],
            body.templateIds,
            single=body.single,
        )
    except PlanError as error:
        raise HTTPException(422, str(error)) from None


@router.post("/plan")
def preview_plan(body: PlanIn, session: SessionDep) -> dict:
    plan = _plan(body, session)
    paths = [row["inputs"]["archivePath"] for row in plan]
    return {
        "total": 1 if body.single else len(plan),
        "fullTotal": len(plan),
        "groups": len({path.rsplit("/", 1)[0] for path in paths}),
        "spec": SPEC,
        "paths": paths[:1] if body.single else paths,
        "single": body.single,
    }


@router.post("/batches", status_code=201)
def add_batch(body: BatchIn, request: Request, session: SessionDep) -> dict:
    request_hash = digest(body.model_dump())
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:id,0))"),
        {"id": "rh-plan:" + body.requestId},
    )
    existing = session.get(GenerationBatch, body.requestId)
    if existing:
        if existing.request_hash != request_hash:
            raise HTTPException(409, "REQUEST_ID_REUSED_WITH_DIFFERENT_PLAN")
        return batch_summary(session, existing)
    plan = _plan(body, session)
    try:
        frozen_config = config_snapshot(_profile(session), body.instructions)
        store = get_store()
        images: dict[str, dict] = {}
        for item in plan:
            source = item["inputs"]["image"]
            asset_id = source["assetId"]
            if asset_id not in images:
                images[asset_id] = store.freeze(
                    source, f"sources/batches/{body.requestId}/{asset_id}"
                )
            item["inputs"]["image"] = images[asset_id]
        batch = create_batch(
            session,
            body.requestId,
            body.mode,
            frozen_config,
            plan,
            request_hash,
            _actor(request),
            single=body.single,
        )
    except PlanError as error:
        raise HTTPException(422, str(error)) from None
    except (S3Error, MinioConfigError, MediaError, OSError, SQLAlchemyError):
        raise HTTPException(503, "SOURCE_SNAPSHOT_FAILED") from None
    session.commit()
    return batch_summary(session, batch)


def _batch(session: Session, batch_id: str, *, lock: bool = False) -> GenerationBatch:
    query = select(GenerationBatch).where(GenerationBatch.id == batch_id)
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "BATCH_NOT_FOUND")
    return row


@router.get("/batches")
def batches(
    session: SessionDep,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict:
    rows = session.scalars(
        select(GenerationBatch)
        .order_by(GenerationBatch.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return {"items": [batch_summary(session, b) for b in rows]}


@router.get("/batches/{batch_id}")
def batch_detail(batch_id: str, session: SessionDep) -> dict:
    return batch_summary(session, _batch(session, batch_id))


@router.post("/batches/{batch_id}/terminate")
def terminate_batch(batch_id: str, body: TerminateIn, session: SessionDep) -> dict:
    batch = _batch(session, batch_id, lock=True)
    if batch.status == "SUCCEEDED":
        raise HTTPException(409, "BATCH_ALREADY_COMPLETE")
    if batch.status not in STOPPING_BATCH_STATES:
        request_termination(session, batch)
        session.commit()
    return batch_summary(session, batch)


@router.post("/batches/{batch_id}/continue")
def continue_batch(batch_id: str, body: StartIn, session: SessionDep) -> dict:
    batch = _batch(session, batch_id, lock=True)
    if batch.status != "FIRST_CLIP_READY":
        raise HTTPException(409, "FIRST_CLIP_READY_REQUIRED")
    if batch.mode == "live" and not body.confirmPaid:
        raise HTTPException(409, "EXPLICIT_PAID_CONFIRMATION_REQUIRED")
    session.execute(
        update(GenerationJob)
        .where(GenerationJob.batch_id == batch.id, GenerationJob.status == "DEFERRED")
        .values(status="PLANNED")
    )
    batch.status, batch.error = "ACTIVE", None
    session.commit()
    return batch_summary(session, batch)


@router.post("/batches/{batch_id}/{action}")
def batch_action(
    batch_id: str,
    action: Literal["start", "pause", "resume"],
    body: StartIn,
    session: SessionDep,
) -> dict:
    batch = _batch(session, batch_id, lock=True)
    if batch.status == "SUCCEEDED":
        raise HTTPException(409, "BATCH_ALREADY_COMPLETE")
    if batch.status in STOPPING_BATCH_STATES:
        raise HTTPException(409, "BATCH_TERMINATION_REQUESTED")
    if batch.status == "FIRST_CLIP_READY":
        raise HTTPException(409, "EXPLICIT_CONTINUATION_REQUIRED")
    if action != "pause" and batch.mode == "live" and not body.confirmPaid:
        raise HTTPException(409, "EXPLICIT_PAID_CONFIRMATION_REQUIRED")
    batch.status, batch.error = ("PAUSED" if action == "pause" else "ACTIVE"), None
    session.commit()
    return batch_summary(session, batch)


@router.get("/batches/{batch_id}/jobs")
def jobs(
    batch_id: str,
    session: SessionDep,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict:
    _batch(session, batch_id)
    # Only the columns _job_out reads.
    rows = session.execute(
        select(
            GenerationJob.id,
            GenerationJob.batch_id,
            GenerationJob.status,
            GenerationJob.error,
            GenerationJob.seed,
            GenerationJob.inputs,
            GenerationJob.current_attempt_id,
        )
        .where(GenerationJob.batch_id == batch_id)
        .order_by(
            GenerationJob.inputs["imageId"].astext,
            GenerationJob.inputs["templateId"].astext,
            GenerationJob.inputs["clip"].as_integer(),
            GenerationJob.id,
        )
        .limit(limit)
        .offset(offset)
    ).all()
    return {"items": [_job_out(job) for job in rows]}


def _job_out(job: Any) -> dict:
    return {
        "id": job.id,
        "batchId": job.batch_id,
        "status": job.status,
        "error": job.error,
        "seed": job.seed,
        "identity": {
            k: v for k, v in job.inputs.items() if k not in {"image", "video"}
        },
        "referenceFilename": job.inputs["video"]["filename"],
        "attemptId": job.current_attempt_id,
    }
