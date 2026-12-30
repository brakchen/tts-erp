from __future__ import annotations

import os

from sqlalchemy.orm import Session

from tts_erp_v2.db.models.media import MediaAsset


class PlanError(ValueError):
    pass


def max_batch_jobs() -> int:
    return int(os.environ.get("RUNNINGHUB_MAX_BATCH_JOBS", "2000"))


def asset_snapshot(session: Session, asset_id: str, kind: str) -> dict:
    if not asset_id.isdecimal():
        raise PlanError("INVALID_ASSET_ID")
    asset = session.get(MediaAsset, int(asset_id))
    if not asset or asset.deleted_at or asset.status != "ready" or asset.kind != kind:
        raise PlanError("READY_ASSET_REQUIRED")
    return {
        "assetId": str(asset.id),
        "bucket": asset.bucket,
        "objectKey": asset.object_key,
        "filename": asset.filename,
        "sizeBytes": asset.size_bytes,
        "contentType": asset.content_type,
    }
