from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.outfit_video import DriveDelivery
from tts_erp_v2.db.models.runninghub import GenerationArtifact
from tts_erp_v2.db.models.video_qc import QCJob
from tts_erp_v2.media.object_store import media_store_from_env
from tts_erp_v2.outfit_video.drive_client import GoogleDriveDeliveryClient
from tts_erp_v2.runninghub.media import ObjectStore
from tts_erp_v2.video_qc.queue import key as qc_object_key

DELIVERY_LEASE = timedelta(minutes=30)


def delivery_is_ready(row: DriveDelivery, metadata: dict) -> bool:
    try:
        remote_size = int(metadata["size"])
    except (KeyError, TypeError, ValueError):
        return False
    return (
        row.upload_state == "ready"
        and metadata.get("id") == row.drive_file_id
        and remote_size == row.size_bytes
        and metadata.get("sha256Checksum") == row.source_sha256
        and metadata.get("trashed") is False
        and metadata.get("capabilities", {}).get("canDownload") is True
    )


def register_delivery(
    session: Session, job: QCJob, *, repair_store: Any = None
) -> DriveDelivery | None:
    if not job.generation_artifact_id or not job.result:
        return None
    if job.result.get("final") != "通过":
        return None
    artifact = session.get(GenerationArtifact, job.generation_artifact_id)
    if artifact is None:
        raise ValueError("GENERATED_FINAL_ARTIFACT_REQUIRED")
    rechecked = bool(job.result.get("rechecked"))
    if rechecked:
        store = repair_store or media_store_from_env()
        source_bucket = store.bucket()
        source_object_key = qc_object_key(job, "video.mp4")
        response = store.client._sdk.get_object(source_bucket, source_object_key)
        try:
            digest = hashlib.sha256()
            for chunk in response.stream(8 * 1024 * 1024):
                digest.update(chunk)
            source_sha256 = digest.hexdigest()
        finally:
            response.close()
            response.release_conn()
    else:
        source_bucket = artifact.bucket
        source_object_key = artifact.object_key
        source_sha256 = artifact.sha256
    kind = "repaired" if rechecked else "original"
    delivery_id = uuid4().hex
    session.execute(
        insert(DriveDelivery)
        .values(
            id=delivery_id,
            qc_job_id=job.id,
            generation_artifact_id=artifact.id,
            kind=kind,
            source_bucket=source_bucket,
            source_object_key=source_object_key,
            source_sha256=source_sha256,
            upload_state="pending",
        )
        .on_conflict_do_nothing(index_elements=["qc_job_id", "kind", "source_sha256"])
    )
    return session.scalar(
        select(DriveDelivery).where(
            DriveDelivery.qc_job_id == job.id,
            DriveDelivery.kind == kind,
            DriveDelivery.source_sha256 == source_sha256,
        )
    )


def next_delivery_id(session: Session) -> str | None:
    now = datetime.now(UTC)
    return session.scalar(
        select(DriveDelivery.id)
        .where(
            or_(
                DriveDelivery.upload_state.in_(["pending", "error"]),
                and_(
                    DriveDelivery.upload_state == "uploading",
                    or_(
                        DriveDelivery.expires.is_(None),
                        DriveDelivery.expires <= now,
                    ),
                ),
            )
        )
        .order_by(DriveDelivery.created_at, DriveDelivery.id)
        .with_for_update(skip_locked=True)
        .limit(1)
    )


def upload_delivery(
    row: DriveDelivery,
    *,
    store: Any,
    drive: GoogleDriveDeliveryClient,
    renew: Callable[[], None] | None = None,
) -> DriveDelivery:
    row.upload_state = "uploading"
    row.error = None
    try:
        if row.drive_file_id:
            metadata = drive.metadata(row.drive_file_id)
            row.drive_id = metadata.get("driveId")
            row.size_bytes = int(metadata["size"])
            row.upload_state = "ready"
            if not delivery_is_ready(row, metadata):
                raise ValueError("DRIVE_CONTENT_HASH_MISMATCH")
            row.web_view_link = metadata.get("webViewLink")
            row.error = None
            return row
        row.drive_file_id = drive.generate_id()
        with tempfile.TemporaryDirectory(prefix="outfit-drive-") as directory:
            path = Path(directory) / "delivery.mp4"
            source = SimpleNamespace(
                bucket=row.source_bucket,
                object_key=row.source_object_key,
                sha256=row.source_sha256,
            )
            store.fetch_artifact(source, path)
            with path.open("rb") as stream:
                actual_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual_sha256 != row.source_sha256:
                raise ValueError("SOURCE_CONTENT_HASH_MISMATCH")
            row.size_bytes = path.stat().st_size
            metadata = drive.upload_resumable(
                path,
                file_id=row.drive_file_id,
                name=row.source_object_key.rsplit("/", 1)[-1],
                content_type=row.content_type,
                **({"on_chunk": renew} if renew else {}),
            )
        row.drive_id = metadata.get("driveId")
        row.upload_state = "ready"
        if not delivery_is_ready(row, metadata):
            raise ValueError("DRIVE_CONTENT_HASH_MISMATCH")
        row.web_view_link = metadata.get("webViewLink")
    except (OSError, ValueError, RuntimeError) as error:
        row.upload_state = "error"
        row.error = str(error) or "DRIVE_UPLOAD_FAILED"
        return row
    row.upload_state = "ready"
    row.error = None
    return row


def process_delivery_once(
    session: Session,
    delivery_id: str,
    *,
    store: Any = None,
    drive: GoogleDriveDeliveryClient | None = None,
) -> DriveDelivery:
    row = session.get(DriveDelivery, delivery_id, with_for_update=True)
    if row is None:
        raise ValueError("DRIVE_DELIVERY_NOT_FOUND")
    if row.upload_state == "ready":
        return row
    row.upload_state = "uploading"
    row.lease = uuid4().hex
    row.expires = datetime.now(UTC) + DELIVERY_LEASE
    session.commit()

    def renew() -> None:
        row.expires = datetime.now(UTC) + DELIVERY_LEASE
        session.commit()

    upload_delivery(
        row,
        store=store or ObjectStore(),
        drive=drive or GoogleDriveDeliveryClient(),
        renew=renew,
    )
    row.lease = None
    row.expires = None
    session.commit()
    return row


def main() -> None:
    import argparse

    from tts_erp_v2.db.base import get_session_factory

    parser = argparse.ArgumentParser(description="Upload qualified videos to Google Drive")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--delivery-id")
    args = parser.parse_args()
    sessions = get_session_factory()
    with sessions() as session:
        if args.delivery_id:
            delivery_id = args.delivery_id
        else:
            delivery_id = next_delivery_id(session)
        if delivery_id:
            process_delivery_once(session, delivery_id)
    if args.once:
        return
    import time

    while True:
        with sessions() as session:
            delivery_id = next_delivery_id(session)
            if delivery_id:
                process_delivery_once(session, delivery_id)
        time.sleep(5)


if __name__ == "__main__":
    main()
