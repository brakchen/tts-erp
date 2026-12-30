"""媒体库对象存储访问、鉴权 / CSRF 校验、行到响应模型的组装与游标分页辅助。"""


from __future__ import annotations

import base64
import binascii
import json
import logging
from collections.abc import Sequence
from datetime import datetime

from fastapi import HTTPException, Request, status
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.media import DigitalHuman, MediaAsset
from tts_erp_v2.media import repository
from tts_erp_v2.media.domain import (
    AssetStatus,
)
from tts_erp_v2.media.object_store import (
    MediaObjectStore,
    media_store_from_env,
)
from tts_erp_v2.storage.minio_client import MinioConfigError

from ._schemas import AssetOut, DigitalHumanOut, PackReferenceOut

logger = logging.getLogger(__name__)


_store: MediaObjectStore | None = None


def get_store() -> MediaObjectStore:
    """Lazily construct the media object store (tests override this)."""
    global _store
    if _store is None:
        _store = media_store_from_env()
    return _store


# --- helpers -----------------------------------------------------------------


def _csrf(request: Request) -> None:
    """Cookie-authed writes must carry the CSRF header.

    Bearer-authed callers are exempt: they choose their own headers and the
    request is already a deliberate cross-site call.
    """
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
    usage_count: int | None = None,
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
        usage_count=usage_count,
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


def _asset_with_preview(
    asset: MediaAsset,
    *,
    usage_count: int | None = None,
    pack_contexts: list[tuple[int, str, int]] | None = None,
) -> AssetOut:
    output = _asset_out(asset, *_asset_preview(asset), usage_count=usage_count, pack_contexts=pack_contexts)
    if asset.caption_object_key:
        try:
            output.caption_url, _ = _presigned_get(get_store(), asset.caption_object_key)
        except Exception as error:  # noqa: BLE001 — captions remain optional metadata
            logger.warning(
                "media caption URL unavailable",
                extra={"asset_id": asset.id, "error_type": type(error).__name__},
            )
    return output


def _human_out_with(
    session: Session,
    human: DigitalHuman,
    *,
    asset_ids: list[int] | None,
    portrait: MediaAsset | None,
) -> DigitalHumanOut:
    """Render one persona from rows that are already loaded."""
    portrait_url = None
    if portrait is not None:
        portrait_url, _ = _asset_preview(portrait)
    return DigitalHumanOut(
        digital_human_id=human.id,
        name=human.name,
        description=human.description,
        status=human.status,
        created_at=human.created_at,
        asset_ids=asset_ids
        if asset_ids is not None
        else repository.asset_ids_for_digital_human(session, human.id),
        portrait_url=portrait_url,
    )


def _human_out(
    session: Session, human: DigitalHuman, asset_ids: list[int] | None = None
) -> DigitalHumanOut:
    return _human_out_with(
        session,
        human,
        asset_ids=asset_ids,
        portrait=(
            repository.get_asset(session, human.portrait_asset_id, include_portrait=True)
            if human.portrait_asset_id is not None
            else None
        ),
    )


def _human_outs(
    session: Session, humans: Sequence[DigitalHuman]
) -> list[DigitalHumanOut]:
    """Render many personas with two queries instead of two per persona.

    Same rows and same per-persona asset ordering as the single-persona
    helper; only the number of round-trips changes.
    """
    if not humans:
        return []
    portrait_ids = {
        human.portrait_asset_id for human in humans if human.portrait_asset_id is not None
    }
    portraits = repository.get_assets(session, sorted(portrait_ids), include_portrait=True)
    asset_ids_by_human = repository.asset_ids_for_digital_humans(
        session, [human.id for human in humans]
    )
    return [
        _human_out_with(
            session,
            human,
            asset_ids=asset_ids_by_human.get(human.id, []),
            portrait=(
                portraits.get(human.portrait_asset_id)
                if human.portrait_asset_id is not None
                else None
            ),
        )
        for human in humans
    ]


def _after(cursor: str | None, offset: int) -> tuple[datetime, int] | None:
    if cursor is not None and offset:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "OFFSET_WITH_CURSOR")
    if not cursor:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        updated_at = datetime.fromisoformat(payload["updatedAt"])
        row_id = payload["id"]
        if (
            updated_at.tzinfo is None
            or type(row_id) is not int
            or not 0 < row_id < 2**63
        ):
            raise ValueError
        return updated_at, row_id
    except (TypeError, KeyError, ValueError, binascii.Error) as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "INVALID_CURSOR") from error


def _next_cursor(rows: Sequence[MediaAsset | DigitalHuman], limit: int) -> str | None:
    if len(rows) <= limit:
        return None
    row = rows[limit - 1]
    payload = json.dumps({"updatedAt": row.updated_at.isoformat(), "id": row.id})
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
