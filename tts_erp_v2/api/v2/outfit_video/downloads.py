from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.db.models.outfit_video import DriveDelivery, DriveExport
from tts_erp_v2.outfit_video.downloads import (
    delivery_out,
    export_zip,
    require_downloadable,
)
from tts_erp_v2.outfit_video.drive_client import GoogleDriveDeliveryClient
from tts_erp_v2.runninghub.media import ObjectStore

router = APIRouter(prefix="/v2/video-generation", tags=["video-generation"])
SessionDep = Annotated[Session, Depends(get_session)]


def get_drive_client() -> GoogleDriveDeliveryClient:
    return GoogleDriveDeliveryClient()


DriveDep = Annotated[GoogleDriveDeliveryClient, Depends(get_drive_client)]


def get_object_store() -> ObjectStore:
    return ObjectStore()


StoreDep = Annotated[ObjectStore, Depends(get_object_store)]


class ExportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    deliveryIds: list[str] = Field(min_length=1, max_length=200)


def _export_out(row: DriveExport) -> dict:
    return {
        "id": row.id,
        "state": row.state,
        "zip": {
            "fileId": row.zip_file_id,
            "sha256": row.zip_sha256,
            "webViewLink": (
                f"https://drive.google.com/file/d/{row.zip_file_id}/view"
                if row.zip_file_id
                else None
            ),
        },
        "manifest": {
            "fileId": row.manifest_file_id,
            "sha256": row.manifest_sha256,
            "webViewLink": (
                f"https://drive.google.com/file/d/{row.manifest_file_id}/view"
                if row.manifest_file_id
                else None
            ),
        },
    }


@router.get("/downloads")
def list_downloads(
    session: SessionDep,
    drive: DriveDep,
    limit: int = Query(40, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict:
    rows = session.scalars(
        select(DriveDelivery)
        .order_by(DriveDelivery.created_at.desc(), DriveDelivery.id)
        .offset(offset)
        .limit(limit)
    ).all()
    total = session.scalar(select(func.count()).select_from(DriveDelivery))
    items = []
    for row in rows:
        if row.upload_state != "ready" or not row.drive_file_id:
            items.append(delivery_out(row, None))
            continue
        try:
            metadata = drive.metadata(row.drive_file_id)
            items.append(delivery_out(row, metadata))
        except (RuntimeError, ValueError):
            items.append(delivery_out(row, None))
    return {"items": items, "total": total or 0, "limit": limit, "offset": offset}


@router.get("/downloads/{delivery_id}")
def download_detail(delivery_id: str, session: SessionDep, drive: DriveDep) -> dict:
    row, metadata = require_downloadable(session, delivery_id, drive=drive)
    return delivery_out(row, metadata)


@router.get("/downloads/{delivery_id}/content")
def download_content(
    delivery_id: str, request: Request, session: SessionDep, drive: DriveDep
) -> StreamingResponse:
    row, metadata = require_downloadable(session, delivery_id, drive=drive)
    upstream = drive.open_content(
        row.drive_file_id, range_header=request.headers.get("range")
    )
    filename = Path(row.source_object_key).name or f"{row.id}.mp4"
    headers = {
        "Content-Length": upstream.headers.get("Content-Length", str(row.size_bytes)),
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Drive-File-Id": row.drive_file_id,
        "X-Content-SHA256": metadata["sha256Checksum"],
    }
    if upstream.headers.get("Content-Range"):
        headers["Content-Range"] = upstream.headers["Content-Range"]
    if upstream.headers.get("Accept-Ranges"):
        headers["Accept-Ranges"] = upstream.headers["Accept-Ranges"]

    def chunks():
        try:
            yield from upstream.iter_content(1024 * 1024)
        finally:
            close = getattr(upstream, "close", None)
            if callable(close):
                close()

    return StreamingResponse(
        chunks(),
        status_code=upstream.status_code,
        media_type=row.content_type,
        headers=headers,
    )


@router.post("/downloads/export")
def create_export(body: ExportIn, session: SessionDep, drive: DriveDep, store: StoreDep) -> dict:
    request_hash = hashlib.sha256(
        json.dumps(body.model_dump(), sort_keys=True).encode()
    ).hexdigest()
    existing = session.get(DriveExport, body.requestId, with_for_update=True)
    if existing is not None:
        if existing.request_hash != request_hash:
            raise HTTPException(409, "REQUEST_ID_REUSED_WITH_DIFFERENT_PLAN")
        if existing.state == "ready":
            return _export_out(existing)
        if existing.state == "pending":
            raise HTTPException(409, "DRIVE_EXPORT_IN_PROGRESS")
        row = existing
        row.state = "pending"
        row.error = None
    else:
        row = DriveExport(
            id=body.requestId,
            request_hash=request_hash,
            delivery_ids=body.deliveryIds,
            state="pending",
        )
        session.add(row)
    session.commit()
    try:
        result = export_zip(
            session,
            body.deliveryIds,
            drive=drive,
            store=store,
        )
    except (OSError, RuntimeError, ValueError) as error:
        row.state = "error"
        row.error = str(error)[:500]
        session.commit()
        raise HTTPException(503, "DRIVE_EXPORT_FAILED") from error
    row.state = "ready"
    row.zip_file_id = result["zip"]["fileId"]
    row.zip_sha256 = result["zip"]["sha256"]
    row.manifest_file_id = result["manifest"]["fileId"]
    row.manifest_sha256 = result["manifest"]["sha256"]
    session.commit()
    return _export_out(row)
