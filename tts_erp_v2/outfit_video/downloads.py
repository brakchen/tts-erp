from __future__ import annotations

import json
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.outfit_video import DriveDelivery
from tts_erp_v2.outfit_video.delivery import delivery_is_ready
from tts_erp_v2.outfit_video.drive_client import GoogleDriveDeliveryClient
from tts_erp_v2.runninghub.media import ObjectStore


def require_downloadable(
    session: Session, delivery_id: str, *, drive: GoogleDriveDeliveryClient
) -> tuple[DriveDelivery, dict]:
    row = session.get(DriveDelivery, delivery_id)
    if row is None or row.upload_state != "ready" or not row.drive_file_id:
        raise HTTPException(404, "下载对象不存在或尚未就绪")
    metadata = drive.metadata(row.drive_file_id)
    if not delivery_is_ready(row, metadata):
        raise HTTPException(409, "Drive 对象未通过当前完整性或权限校验")
    return row, metadata


def delivery_out(row: DriveDelivery, metadata: dict | None) -> dict:
    eligible = metadata is not None and delivery_is_ready(row, metadata)
    if eligible:
        reason = None
    elif row.upload_state == "ready":
        reason = "DRIVE_OBJECT_UNAVAILABLE"
    else:
        reason = row.error or f"DRIVE_UPLOAD_{row.upload_state.upper()}"
    return {
        "id": row.id,
        "name": row.source_object_key.rsplit("/", 1)[-1],
        "kind": row.kind,
        "sizeBytes": row.size_bytes,
        "sha256": row.source_sha256,
        "downloadEligible": eligible,
        "reason": reason,
        "webViewLink": row.web_view_link if eligible else None,
        "driveFileId": row.drive_file_id,
        "driveId": metadata.get("driveId") if metadata else row.drive_id,
    }


def export_zip(
    session: Session,
    delivery_ids: list[str],
    *,
    drive: GoogleDriveDeliveryClient,
    store: ObjectStore,
) -> dict:
    rows = [require_downloadable(session, row_id, drive=drive)[0] for row_id in delivery_ids]
    zip_file_id = drive.generate_id()
    manifest_file_id = drive.generate_id()
    zip_writer = drive.open_upload(
        file_id=zip_file_id,
        name=f"exports/{delivery_ids[0]}.zip",
        content_type="application/zip",
    )
    manifest_items = []
    with zipfile.ZipFile(zip_writer, "w", zipfile.ZIP_STORED) as archive:
        for row in rows:
            with tempfile.TemporaryDirectory(prefix="outfit-export-") as directory:
                path = Path(directory) / "source.mp4"
                source = SimpleNamespace(
                    bucket=row.source_bucket,
                    object_key=row.source_object_key,
                    sha256=row.source_sha256,
                )
                store.fetch_artifact(source, path)
                archive.write(path, arcname=row.source_object_key)
            manifest_items.append(
                {
                    "deliveryId": row.id,
                    "qcJobId": row.qc_job_id,
                    "generationArtifactId": row.generation_artifact_id,
                    "driveFileId": row.drive_file_id,
                    "kind": row.kind,
                    "sha256": row.source_sha256,
                    "path": row.source_object_key,
                }
            )
    zip_writer.close()
    zip_metadata = zip_writer.metadata
    if zip_metadata is None:
        raise ValueError("DRIVE_ZIP_UPLOAD_INCOMPLETE")
    manifest = {"items": manifest_items, "zipSha256": zip_writer.sha256.hexdigest()}
    manifest_writer = drive.open_upload(
        file_id=manifest_file_id,
        name=f"exports/{delivery_ids[0]}.manifest.json",
        content_type="application/json",
    )
    manifest_writer.write(json.dumps(manifest, ensure_ascii=False).encode())
    manifest_writer.close()
    manifest_metadata = manifest_writer.metadata
    if manifest_metadata is None:
        raise ValueError("DRIVE_MANIFEST_UPLOAD_INCOMPLETE")
    return {
        "zip": {
            "fileId": zip_file_id,
            "sha256": zip_writer.sha256.hexdigest(),
            "webViewLink": zip_metadata.get("webViewLink"),
        },
        "manifest": {
            "fileId": manifest_file_id,
            "sha256": manifest_writer.sha256.hexdigest(),
            "webViewLink": manifest_metadata.get("webViewLink"),
        },
    }
