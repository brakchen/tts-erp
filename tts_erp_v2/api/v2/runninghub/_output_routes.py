"""RunningHub 产出路由：产物列表、产物字幕上传与确认、批次导出。"""


from __future__ import annotations

import os
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse
from minio.error import S3Error
from sqlalchemy import and_, select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from tts_erp_v2.api.v2.media import CaptionUploadIn
from tts_erp_v2.db.models.runninghub import (
    GenerationArtifact,
    GenerationJob,
)
from tts_erp_v2.runninghub.media import MediaError
from tts_erp_v2.storage.minio_client import MinioConfigError, ObjectNotFound

from ._batch_routes import _batch
from ._job_routes import _job
from ._runtime import SessionDep, get_store, router
from ._schemas import ArtifactCaptionUploadOut


def _caption_artifact(session: Session, job_id: str, artifact_id: str) -> GenerationArtifact:
    job = _job(session, job_id)
    artifact = session.get(GenerationArtifact, artifact_id)
    if artifact is None or artifact.attempt_id != job.current_attempt_id or artifact.kind != "final":
        raise HTTPException(404, "ARTIFACT_NOT_FOUND")
    return artifact


@router.post("/jobs/{job_id}/artifacts/{artifact_id}/caption/upload-url", response_model=ArtifactCaptionUploadOut, status_code=201)
def create_artifact_caption_upload_url(
    job_id: str, artifact_id: str, body: CaptionUploadIn, session: SessionDep,
) -> ArtifactCaptionUploadOut:
    artifact = _caption_artifact(session, job_id, artifact_id)
    store = get_store()
    key = f"{artifact.object_key}.captions.vtt"
    return ArtifactCaptionUploadOut(
        artifact_id=artifact.id,
        object_key=key,
        upload_url=store.presign_put(artifact.bucket, key),
        upload_expires_at=datetime.now(UTC) + store.default_expiry,
        required_headers={"Content-Type": "text/vtt"},
    )


@router.post("/jobs/{job_id}/artifacts/{artifact_id}/caption/confirm")
def confirm_artifact_caption(
    job_id: str, artifact_id: str, body: CaptionUploadIn, session: SessionDep,
) -> dict:
    artifact = _caption_artifact(session, job_id, artifact_id)
    store = get_store()
    key = f"{artifact.object_key}.captions.vtt"
    try:
        meta = store.stat(artifact.bucket, key)
        content = store.get_bytes(artifact.bucket, key)
    except ObjectNotFound:
        raise HTTPException(409, "CAPTION_NOT_FOUND") from None
    if meta["size"] != body.size_bytes or meta["size"] != len(content):
        raise HTTPException(409, "CAPTION_SIZE_MISMATCH")
    if not (content.startswith((b"WEBVTT", b"\xef\xbb\xbfWEBVTT"))):
        raise HTTPException(400, "INVALID_WEBVTT")
    artifact.caption_object_key = key
    artifact.caption_language = body.language
    session.commit()
    return {
        "artifactId": artifact.id,
        "captionLanguage": artifact.caption_language,
        "captionUrl": store.url(artifact.bucket, key),
    }


@router.get("/jobs/{job_id}/artifacts")
def artifacts(job_id: str, session: SessionDep) -> dict:
    job = _job(session, job_id)
    # Only the columns the artifact payload reads.
    rows = session.execute(
        select(
            GenerationArtifact.id,
            GenerationArtifact.kind,
            GenerationArtifact.spec,
            GenerationArtifact.sha256,
            GenerationArtifact.bucket,
            GenerationArtifact.object_key,
            GenerationArtifact.caption_object_key,
            GenerationArtifact.caption_language,
        ).where(GenerationArtifact.attempt_id == job.current_attempt_id)
    ).all()
    store = get_store()
    return {
        "items": [
            {
                "id": row.id,
                "kind": row.kind,
                "spec": row.spec,
                "sha256": row.sha256,
                "url": store.url(row.bucket, row.object_key),
                "captionUrl": store.url(row.bucket, row.caption_object_key) if row.caption_object_key else None,
                "captionLanguage": row.caption_language,
            }
            for row in rows
        ]
    }


@router.get("/batches/{batch_id}/export")
def export(batch_id: str, session: SessionDep) -> FileResponse:
    batch = _batch(session, batch_id)
    if batch.status != "SUCCEEDED":
        raise HTTPException(409, "EXPORT_REQUIRES_ALL_FINAL_VIDEOS")
    finals = session.execute(
        select(GenerationJob, GenerationArtifact)
        .outerjoin(
            GenerationArtifact,
            and_(
                GenerationArtifact.attempt_id == GenerationJob.current_attempt_id,
                GenerationArtifact.kind == "final",
            ),
        )
        .where(GenerationJob.batch_id == batch_id)
    ).all()
    if not finals or any(
        job.status != "SUCCEEDED" or not artifact for job, artifact in finals
    ):
        raise HTTPException(409, "FINAL_ARTIFACT_MISSING")
    # A disk-backed ZIP avoids keeping a large batch in API process memory.
    temporary = tempfile.TemporaryDirectory(
        prefix="rh-export-", dir=os.environ.get("RUNNINGHUB_SPOOL_DIR")
    )
    try:
        root = Path(temporary.name)
        archive = root / "videos.zip"
        store = get_store()
        names: set[str] = set()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as target:
            for job, artifact in sorted(
                finals,
                key=lambda row: (
                    row[0].inputs["archivePath"].rsplit("/", 1)[0],
                    row[0].inputs["clip"],
                ),
            ):
                path = job.inputs["archivePath"]
                if path.casefold() in names:
                    raise HTTPException(409, "EXPORT_PATH_COLLISION")
                names.add(path.casefold())
                local = root / (job.id + ".mp4")
                store.fetch_artifact(artifact, local)
                target.write(local, arcname=path)
                local.unlink()
        return FileResponse(
            archive,
            media_type="application/zip",
            filename=batch_id + ".zip",
            background=BackgroundTask(temporary.cleanup),
        )
    except (S3Error, MinioConfigError, MediaError, OSError):
        temporary.cleanup()
        raise HTTPException(503, "FINAL_ARCHIVE_PREPARATION_FAILED") from None
    except Exception:
        temporary.cleanup()
        raise
