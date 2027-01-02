"""全局媒体资源库路由：上传签名、确认、列表 / 标签、详情、更新、字幕与软删除。"""


from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session, require_role_at_least
from tts_erp_v2.db.models.media import MediaAsset
from tts_erp_v2.media import covers, packs, repository
from tts_erp_v2.media.domain import (
    AssetKind,
    AssetStatus,
    allowed_content_types,
    kind_for_content_type,
    max_bytes_for,
)
from tts_erp_v2.media.object_store import (
    ObjectNotFound,
)

from ._helpers import (
    _after,
    _asset_preview,
    _asset_with_preview,
    _csrf,
    _next_cursor,
    _required_store,
    get_cover_generator,
    get_store,
    logger,
)
from ._schemas import (
    AssetDetailOut,
    AssetListOut,
    AssetOut,
    AssetUpdateIn,
    CaptionUploadIn,
    CaptionUploadOut,
    ConfirmOut,
    PackReferenceOut,
    UploadUrlIn,
    UploadUrlOut,
)

router = APIRouter(prefix="/v2/media", tags=["media"])


# --- POST /assets/upload-url ------------------------------------------------


@router.post(
    "/assets/upload-url",
    response_model=UploadUrlOut,
    status_code=status.HTTP_201_CREATED,
)
def create_upload_url(
    body: UploadUrlIn,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> UploadUrlOut:
    """Issue a presigned PUT URL so the browser can upload straight to MinIO."""
    require_role_at_least(request, "readwrite")
    _csrf(request)

    kind = kind_for_content_type(body.content_type)
    if kind is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"content_type {body.content_type!r} not allowed; expected one of "
            f"{list(allowed_content_types())}",
        )
    cap = max_bytes_for(kind)
    if body.size_bytes > cap:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"size_bytes exceeds {cap} ({kind.value} cap)",
        )

    store = _required_store()
    key_id = request.scope.get("api_key_id")
    key_prefix = request.scope.get("api_key_prefix") or ""

    asset = repository.create_asset(
        sess,
        kind=kind,
        filename=body.filename,
        content_type=body.content_type,
        size_bytes=body.size_bytes,
        bucket=store.bucket(),
        uploaded_by_key_id=key_id,
        uploaded_by_prefix=key_prefix,
        tags=body.tags,
    )
    upload_url = store.presign_put(asset.object_key, body.content_type)
    expires_at = datetime.now(UTC) + store.default_expiry
    ticket = UploadUrlOut(
        asset_id=asset.id,
        object_key=asset.object_key,
        upload_url=upload_url,
        upload_expires_at=expires_at,
        required_headers={"Content-Type": body.content_type},
    )
    sess.commit()
    return ticket


# --- POST /assets/{id}/confirm ----------------------------------------------


def _schedule_cover_extraction(asset: MediaAsset) -> None:
    """Queue background cover extraction; covers are optional and never fail confirm."""
    if asset.kind != AssetKind.VIDEO.value or asset.status != AssetStatus.READY.value:
        return
    try:
        covers.schedule_cover_extraction(
            asset.id, store=get_store(), generator=get_cover_generator()
        )
    except Exception as error:  # noqa: BLE001 — a confirmed upload stays confirmed
        logger.warning(
            "media cover extraction was not scheduled",
            extra={"asset_id": asset.id, "error_type": type(error).__name__},
        )


@router.post("/assets/{asset_id}/confirm", response_model=ConfirmOut)
def confirm_upload(
    asset_id: int,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> ConfirmOut:
    """HEAD the object; a size match flips the asset to ``ready``."""
    require_role_at_least(request, "readwrite")
    _csrf(request)

    asset = repository.get_asset(sess, asset_id)
    if asset is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"asset not found: {asset_id}",
        )

    if asset.status != AssetStatus.READY.value:
        store = _required_store()
        failure_reason = None
        failure_code = None
        try:
            meta = store.stat(asset.object_key)
        except ObjectNotFound:
            failure_reason = "object not found in object storage"
            failure_code = "UPLOAD_NOT_FOUND"
        else:
            if meta["size"] != asset.size_bytes:
                failure_reason = "size mismatch"
                failure_code = "SIZE_MISMATCH"
        asset = repository.record_upload_verification(sess, asset_id, failure_reason)
        if asset is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, f"asset not found: {asset_id}"
            )
        if failure_code is not None and asset.status != AssetStatus.READY.value:
            raise HTTPException(status.HTTP_409_CONFLICT, failure_code)

    url, expires_at = _asset_preview(asset)
    _schedule_cover_extraction(asset)
    return ConfirmOut(
        asset_id=asset.id,
        status=asset.status,
        object_key=asset.object_key,
        size_bytes=asset.size_bytes,
        content_type=asset.content_type,
        url=url,
        url_expires_at=expires_at,
    )


# --- GET /assets -------------------------------------------------------------


@router.get("/assets", response_model=AssetListOut)
def list_assets(
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
    kind: str | None = Query(default=None),
    asset_status: Annotated[AssetStatus | None, Query(alias="status")] = None,
    keyword: str | None = Query(default=None, max_length=120),
    tag: str | None = Query(default=None),
    pack_id: int | None = Query(default=None, ge=1, alias="packId"),
    exclude_pack_id: int | None = Query(default=None, ge=1, alias="excludePackId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    cursor: str | None = Query(default=None, max_length=1024),
    sort: str | None = Query(default=None),
) -> AssetListOut:
    """List live assets with optional filters and a total count."""
    require_role_at_least(request, "readonly")

    parsed_kind: AssetKind | None = None
    if kind is not None:
        try:
            parsed_kind = AssetKind(kind)
        except ValueError as e:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"kind must be one of {[k.value for k in AssetKind]}",
            ) from e

    parsed_sort = repository.AssetSort.CREATED_DESC
    if sort is not None:
        try:
            parsed_sort = repository.AssetSort(sort)
        except ValueError as e:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "INVALID_SORT"
            ) from e

    page = repository.list_assets(
        sess,
        repository.AssetFilter(
            kind=parsed_kind,
            keyword=keyword,
            tag=tag,
            pack_id=pack_id,
            exclude_pack_id=exclude_pack_id,
            status=asset_status,
            limit=limit + (cursor is not None),
            offset=offset,
            sort=parsed_sort,
            after=_after(cursor, offset, parsed_sort),
        ),
    )
    rows = page.items[:limit]
    contexts = packs.pack_contexts_for_assets(sess, [asset.id for asset in rows])
    items = [
        _asset_with_preview(asset, pack_contexts=contexts.get(asset.id, []))
        for asset in rows
    ]
    return AssetListOut(
        items=items,
        total=page.total,
        limit=limit,
        offset=offset,
        next_cursor=_next_cursor(page.items, limit, parsed_sort),
    )


@router.get("/assets/tags", response_model=list[str])
def list_asset_tags(
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> list[str]:
    """Read tag candidates from ready, undeleted assets."""
    require_role_at_least(request, "readonly")
    return repository.list_asset_tags(sess)


# --- GET /assets/{id} --------------------------------------------------------


@router.get("/assets/{asset_id}", response_model=AssetDetailOut)
def get_asset_detail(
    asset_id: int,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> AssetDetailOut:
    """Return one asset with a read URL and its shared pack references."""
    require_role_at_least(request, "readonly")
    asset = repository.get_asset(sess, asset_id)
    if asset is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"asset not found: {asset_id}",
        )
    details = _asset_with_preview(asset).model_dump()
    details.pop("used_by_packs", None)
    return AssetDetailOut(
        **details,
        used_by_packs=[
            PackReferenceOut(pack_id=pack_id, name=name, position=position)
            for pack_id, name, position in packs.packs_for_video(sess, asset_id)
        ],
    )


# --- PATCH /assets/{id} ------------------------------------------------------


@router.patch("/assets/{asset_id}", response_model=AssetOut)
def update_asset(
    asset_id: int,
    body: AssetUpdateIn,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> AssetOut:
    """Edit the human-readable metadata of one asset."""
    require_role_at_least(request, "readwrite")
    _csrf(request)
    asset = repository.update_asset_metadata(
        sess,
        asset_id,
        filename=body.filename,
        description=body.description,
        tags=body.tags,
    )
    if asset is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"asset not found: {asset_id}",
        )
    return _asset_with_preview(asset)


# --- Video captions ----------------------------------------------------------


def _caption_asset(sess: Session, asset_id: int) -> MediaAsset:
    asset = repository.get_asset(sess, asset_id)
    if asset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"asset not found: {asset_id}")
    if asset.kind != AssetKind.VIDEO.value or asset.status != AssetStatus.READY.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "CAPTION_REQUIRES_READY_VIDEO")
    return asset


def _caption_key(asset: MediaAsset) -> str:
    return f"{asset.object_key}.captions.vtt"


@router.post("/assets/{asset_id}/caption/upload-url", response_model=CaptionUploadOut, status_code=status.HTTP_201_CREATED)
def create_caption_upload_url(
    asset_id: int, body: CaptionUploadIn, request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> CaptionUploadOut:
    require_role_at_least(request, "readwrite")
    _csrf(request)
    asset = _caption_asset(sess, asset_id)
    store = _required_store()
    key = _caption_key(asset)
    return CaptionUploadOut(
        asset_id=asset.id,
        object_key=key,
        upload_url=store.presign_put(key, "text/vtt"),
        upload_expires_at=datetime.now(UTC) + store.default_expiry,
        required_headers={"Content-Type": "text/vtt"},
    )


@router.post("/assets/{asset_id}/caption/confirm", response_model=AssetOut)
def confirm_caption(
    asset_id: int, body: CaptionUploadIn, request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> AssetOut:
    require_role_at_least(request, "readwrite")
    _csrf(request)
    asset = _caption_asset(sess, asset_id)
    store = _required_store()
    key = _caption_key(asset)
    try:
        meta = store.stat(key)
        content = store.get_bytes(key)
    except ObjectNotFound:
        raise HTTPException(status.HTTP_409_CONFLICT, "CAPTION_NOT_FOUND") from None
    if meta["size"] != body.size_bytes or meta["size"] != len(content):
        raise HTTPException(status.HTTP_409_CONFLICT, "CAPTION_SIZE_MISMATCH")
    if not (content.startswith((b"WEBVTT", b"\xef\xbb\xbfWEBVTT"))):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "INVALID_WEBVTT")
    asset.caption_object_key = key
    asset.caption_language = body.language
    sess.commit()
    return _asset_with_preview(asset)


# --- DELETE /assets/{id} -----------------------------------------------------


@router.delete("/assets/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_asset(
    asset_id: int,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> Response:
    """Reject referenced assets, otherwise delete their metadata and object."""
    require_role_at_least(request, "readwrite")
    _csrf(request)

    asset = repository.soft_delete_asset(sess, asset_id)
    if asset is repository.DeleteAssetError.ASSET_IN_USE:
        raise HTTPException(status.HTTP_409_CONFLICT, "ASSET_IN_USE")
    if asset is not None:
        for object_key in [
            asset.object_key,
            asset.caption_object_key,
            asset.cover_object_key,
        ]:
            if object_key is None:
                continue
            try:
                get_store().remove(object_key)
            except Exception as e:  # noqa: BLE001 — best-effort
                logger.warning(
                    "object removal failed for soft-deleted asset",
                    extra={
                        "asset_id": asset_id,
                        "object_key": object_key,
                        "error": str(e),
                    },
                )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
