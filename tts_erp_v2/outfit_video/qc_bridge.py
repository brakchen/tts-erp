from __future__ import annotations

from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.runninghub import (
    GenerationArtifact,
    GenerationAttempt,
    GenerationJob,
)
from tts_erp_v2.db.models.video_qc import QCJob
from tts_erp_v2.runninghub.media import ObjectStore
from tts_erp_v2.video_qc.contracts import Settings


def enqueue_generated_artifact(session: Session, artifact_id: str) -> QCJob:
    artifact = session.get(GenerationArtifact, artifact_id)
    if artifact is None or artifact.kind != "final":
        raise ValueError("GENERATED_FINAL_ARTIFACT_REQUIRED")
    if session.get(GenerationAttempt, artifact.attempt_id) is None:
        raise ValueError("GENERATED_ATTEMPT_REQUIRED")
    session.execute(
        insert(QCJob)
        .values(
            id=uuid4().hex,
            name=f"generated-{artifact_id}.mp4",
            actor="video-generation-worker",
            generation_artifact_id=artifact_id,
            settings=Settings().model_dump(),
            state="queued",
        )
        .on_conflict_do_nothing(index_elements=["generation_artifact_id"])
    )
    job = session.scalar(
        select(QCJob).where(QCJob.generation_artifact_id == artifact_id)
    )
    if job is None:
        raise RuntimeError("GENERATED_QC_ENQUEUE_FAILED")
    return job


def generated_source_urls(
    session: Session, job: QCJob, *, store: ObjectStore | None = None
) -> dict[str, str | None]:
    artifact = session.get(GenerationArtifact, job.generation_artifact_id)
    if artifact is None:
        raise HTTPException(422, "生成成片不存在")
    attempt = session.get(GenerationAttempt, artifact.attempt_id)
    generation = session.get(GenerationJob, attempt.job_id) if attempt else None
    if generation is None:
        raise HTTPException(422, "生成任务不存在")
    image = generation.inputs.get("productImage") or {}
    bucket = store or ObjectStore()
    return {
        "videoUrl": bucket.url(artifact.bucket, artifact.object_key),
        "referenceUrl": (
            bucket.url(image["bucket"], image["objectKey"])
            if image.get("bucket") and image.get("objectKey")
            else None
        ),
    }


def verify_generated_hash(session: Session, job: QCJob, result_sha256: str) -> None:
    if not job.generation_artifact_id:
        return
    artifact = session.get(GenerationArtifact, job.generation_artifact_id)
    if artifact is None or artifact.sha256 != result_sha256:
        raise HTTPException(409, "QC_INPUT_ARTIFACT_HASH_MISMATCH")
