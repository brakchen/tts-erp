"""媒体库对象存储访问、鉴权 / CSRF 校验、响应组装与游标分页辅助。"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from collections.abc import Sequence
from datetime import datetime

from fastapi import HTTPException, Request, status

from tts_erp_v2.db.models.media import MediaAsset
from tts_erp_v2.media import covers, repository
from tts_erp_v2.media.domain import AssetStatus
from tts_erp_v2.media.object_store import MediaObjectStore, media_store_from_env
from tts_erp_v2.storage.minio_client import MinioConfigError

from ._schemas import AssetOut, PackReferenceOut

logger = logging.getLogger(__name__)

_store: MediaObjectStore | None = None


def get_store() -> MediaObjectStore:
    """Lazily construct the media object store (tests override this)."""
    global _store
    if _store is None:
        _store = media_store_from_env()
    return _store


def get_cover_generator() -> covers.CoverGenerator:
    """Resolve the cover frame generator (tests override this)."""
    return covers.get_cover_generator()


def _csrf(request: Request) -> None:
    """Cookie-authed writes must carry the CSRF header."""
    if (
        request.scope.get("auth_method") == "cookie"
        and request.headers.get("X-Requested-With") != "tts-erp"
    ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "cookie-authed POST must set header X-Requested-With: tts-erp (CSRF guard)",
        )


def _actor(request: Request) -> str:
    """Render the acting principal without leaking the key itself."""
    user_id = request.scope.get("user_id")
    if user_id is not None:
        return f"user:{user_id}"
    key_prefix = request.scope.get("api_key_prefix")
    if key_prefix:
        return str(key_prefix)
    key_hash = request.scope.get("api_key_hash")
    return str(key_hash)[:12] if key_hash else "system"


def _asset_out(
    asset: MediaAsset,
    url: str | None,
    expires_at: datetime | None,
    *,
    cover_url: str | None = None,
    cover_url_expires_at: datetime | None = None,
    pack_contexts: list[tuple[int, str, int]] | None = None,
) -> AssetOut:
    return AssetOut(
        asset_id=asset.id,
        kind=asset.kind,
        filename=asset.filename,
        content_type=asset.content_type,
        size_bytes=asset.size_bytes,
        description=asset.description,
        tags=repository.normalize_tags(asset.tags or []),
        status=asset.status,
        failure_reason=asset.failure_reason,
        uploaded_at=asset.uploaded_at,
        uploaded_by_prefix=asset.uploaded_by_prefix,
        created_at=asset.created_at,
        url=url,
        url_expires_at=expires_at,
        caption_language=asset.caption_language,
        cover_url=cover_url,
        cover_url_expires_at=cover_url_expires_at,
        duration_seconds=asset.duration_seconds,
        width=asset.width,
        height=asset.height,
        used_by_packs=(
            [PackReferenceOut(pack_id=pack_id, name=name, position=position) for pack_id, name, position in pack_contexts]
            if pack_contexts is not None else None
        ),
    )


def _presigned_get(
    store: MediaObjectStore, object_key: str
) -> tuple[str | None, datetime | None]:
    """Return a presigned read URL for one object."""
    return store.presign_get(object_key)


def _required_store() -> MediaObjectStore:
    try:
        return get_store()
    except MinioConfigError as error:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Media object storage is unavailable"
        ) from error


def _asset_preview(asset: MediaAsset) -> tuple[str | None, datetime | None]:
    if asset.status != AssetStatus.READY.value:
        return None, None
    try:
        return _presigned_get(get_store(), asset.object_key)
    except MinioConfigError:
        return None, None
    except Exception as error:  # noqa: BLE001 — a preview is optional after persistence
        logger.warning(
            "media preview URL unavailable",
            extra={"asset_id": asset.id, "error_type": type(error).__name__},
        )
        return None, None


def _asset_cover_preview(asset: MediaAsset) -> tuple[str | None, datetime | None]:
    """Sign the cover object of a ready asset that already has one."""
    if asset.status != AssetStatus.READY.value or not asset.cover_object_key:
        return None, None
    try:
        return _presigned_get(get_store(), asset.cover_object_key)
    except MinioConfigError:
        return None, None
    except Exception as error:  # noqa: BLE001 — a cover URL is optional after persistence
        logger.warning(
            "media cover URL unavailable",
            extra={"asset_id": asset.id, "error_type": type(error).__name__},
        )
        return None, None


def _asset_with_preview(
    asset: MediaAsset,
    *,
    pack_contexts: list[tuple[int, str, int]] | None = None,
) -> AssetOut:
    cover_url, cover_url_expires_at = _asset_cover_preview(asset)
    output = _asset_out(
        asset,
        *_asset_preview(asset),
        cover_url=cover_url,
        cover_url_expires_at=cover_url_expires_at,
        pack_contexts=pack_contexts,
    )
    if asset.caption_object_key:
        try:
            output.caption_url, _ = _presigned_get(get_store(), asset.caption_object_key)
        except Exception as error:  # noqa: BLE001 — captions remain optional metadata
            logger.warning(
                "media caption URL unavailable",
                extra={"asset_id": asset.id, "error_type": type(error).__name__},
            )
    return output


def _cursor_key(sort: repository.AssetSort, raw: object) -> datetime | str:
    """Parse one cursor key, whose type must match the requested sort."""
    if not isinstance(raw, str):
        raise TypeError
    if repository.sort_uses_filename(sort):
        if not raw:
            raise ValueError
        return raw
    created_at = datetime.fromisoformat(raw)
    if created_at.tzinfo is None:
        raise ValueError
    return created_at


def _after(
    cursor: str | None, offset: int, sort: repository.AssetSort
) -> repository.AssetCursor | None:
    """Decode the cursor for this request's sort; reject any other shape."""
    if cursor is not None and offset:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "OFFSET_WITH_CURSOR")
    if not cursor:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if not isinstance(payload, dict) or payload.get("sort") != sort.value:
            raise ValueError
        row_id = payload["id"]
        if type(row_id) is not int or not 0 < row_id < 2**63:
            raise ValueError
        return repository.AssetCursor(
            sort=sort, key=_cursor_key(sort, payload["key"]), id=row_id
        )
    except (TypeError, KeyError, ValueError, binascii.Error) as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "INVALID_CURSOR") from error


def _next_cursor(
    rows: Sequence[MediaAsset], limit: int, sort: repository.AssetSort
) -> str | None:
    """Encode the keyset position of the last row handed out."""
    if len(rows) <= limit:
        return None
    row = rows[limit - 1]
    key = row.filename if repository.sort_uses_filename(sort) else row.created_at
    payload = json.dumps(
        {
            "sort": sort.value,
            "key": key.isoformat() if isinstance(key, datetime) else key,
            "id": row.id,
        }
    )
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
