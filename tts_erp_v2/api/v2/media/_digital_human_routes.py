"""数字人路由：增删改查、资源绑定与解绑。"""


from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session, require_role_at_least
from tts_erp_v2.media import packs, repository
from tts_erp_v2.media.domain import (
    DigitalHumanStatus,
)

from ._asset_routes import router
from ._helpers import (
    _actor,
    _after,
    _asset_with_preview,
    _csrf,
    _human_out,
    _human_outs,
    _next_cursor,
)
from ._schemas import (
    AssetOut,
    DigitalHumanDetailOut,
    DigitalHumanIn,
    DigitalHumanOut,
    DigitalHumanPageOut,
    DigitalHumanUpdateIn,
    LinkAssetIn,
    UnlinkAssetsIn,
)

# --- GET /digital-humans -----------------------------------------------------


@router.get(
    "/digital-humans", response_model=list[DigitalHumanOut] | DigitalHumanPageOut
)
def list_digital_humans(
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
    keyword: str | None = Query(default=None, max_length=120),
    human_status: Annotated[DigitalHumanStatus | None, Query(alias="status")] = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    cursor: str | None = Query(default=None, max_length=256),
) -> list[DigitalHumanOut] | DigitalHumanPageOut:
    """List live personas with their linked asset ids."""
    require_role_at_least(request, "readonly")
    humans = repository.list_digital_humans(
        sess,
        keyword=keyword,
        status=human_status,
        limit=limit + (cursor is not None),
        offset=offset,
        recent=cursor is not None,
        after=_after(cursor, offset),
    )
    items = _human_outs(sess, humans[:limit])
    if cursor is None:
        return items
    return DigitalHumanPageOut(
        items=items,
        total=repository.count_digital_humans(sess, keyword, human_status),
        next_cursor=_next_cursor(humans, limit),
    )


# --- POST /digital-humans ----------------------------------------------------


@router.post(
    "/digital-humans",
    response_model=DigitalHumanOut,
    status_code=status.HTTP_201_CREATED,
)
def create_digital_human(
    body: DigitalHumanIn,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> DigitalHumanOut:
    """Create one persona record."""
    require_role_at_least(request, "readwrite")
    _csrf(request)
    try:
        human = repository.create_digital_human(
            sess,
            name=body.name,
            description=body.description,
            created_by=_actor(request),
            portrait_asset_id=body.portrait_asset_id,
        )
    except repository.PortraitNotReady as error:
        raise HTTPException(status.HTTP_409_CONFLICT, "PORTRAIT_NOT_READY") from error
    return _human_out(sess, human, [])


# --- GET /digital-humans/{id} ------------------------------------------------


@router.get("/digital-humans/{digital_human_id}", response_model=DigitalHumanDetailOut)
def get_digital_human(
    digital_human_id: int,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
    include_assets: bool = Query(default=True, alias="includeAssets"),
    include_pack_videos: bool = Query(default=False, alias="includePackVideos"),
) -> DigitalHumanDetailOut:
    """Return one persona with the full asset records it references."""
    require_role_at_least(request, "readonly")
    human = repository.get_digital_human(sess, digital_human_id)
    if human is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"digital human not found: {digital_human_id}",
        )
    asset_ids = repository.asset_ids_for_digital_human(
        sess, human.id, include_pack_videos=include_pack_videos
    )
    if not include_assets:
        return DigitalHumanDetailOut(**_human_out(sess, human, asset_ids).model_dump())
    usage_counts = repository.usage_counts_for_assets(sess, asset_ids)
    # One query for every referenced asset instead of one per asset id.
    assets_by_id = repository.get_assets(sess, asset_ids)
    contexts = packs.pack_contexts_for_assets(sess, asset_ids)
    assets: list[AssetOut] = []
    for asset_id in asset_ids:
        asset = assets_by_id.get(asset_id)
        if asset is None:
            continue
        assets.append(_asset_with_preview(
            asset,
            usage_count=usage_counts[asset.id],
            pack_contexts=contexts.get(asset.id, []),
        ))
    return DigitalHumanDetailOut(
        **_human_out(sess, human, [asset.asset_id for asset in assets]).model_dump(),
        assets=assets,
    )


# --- PATCH /digital-humans/{id} ----------------------------------------------


@router.patch("/digital-humans/{digital_human_id}", response_model=DigitalHumanOut)
def update_digital_human(
    digital_human_id: int,
    body: DigitalHumanUpdateIn,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> DigitalHumanOut:
    """Edit one persona."""
    require_role_at_least(request, "readwrite")
    _csrf(request)
    try:
        human = repository.update_digital_human(
            sess,
            digital_human_id,
            name=body.name,
            description=body.description,
            status=body.status,
            portrait_asset_id=body.portrait_asset_id,
        )
    except repository.PortraitNotReady as error:
        raise HTTPException(status.HTTP_409_CONFLICT, "PORTRAIT_NOT_READY") from error
    if human is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"digital human not found: {digital_human_id}",
        )
    return _human_out(sess, human)


# --- DELETE /digital-humans/{id} ---------------------------------------------


@router.delete(
    "/digital-humans/{digital_human_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_digital_human(
    digital_human_id: int,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> Response:
    """Soft-delete one persona and drop its asset links.

    The assets themselves stay in the global pool — deleting a persona never
    destroys media.
    """
    require_role_at_least(request, "readwrite")
    _csrf(request)
    repository.soft_delete_digital_human(sess, digital_human_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- POST /digital-humans/{id}/assets ----------------------------------------


@router.post(
    "/digital-humans/{digital_human_id}/assets",
    response_model=DigitalHumanOut,
)
def link_asset(
    digital_human_id: int,
    body: LinkAssetIn,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> DigitalHumanOut:
    """Attach one asset to one persona. Idempotent."""
    require_role_at_least(request, "readwrite")
    _csrf(request)
    human = repository.link_asset_to_digital_human(
        sess, digital_human_id, body.asset_id
    )
    if human is repository.LinkAssetError.HUMAN_NOT_FOUND:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"digital human not found: {digital_human_id}",
        )
    if human is repository.LinkAssetError.ASSET_NOT_FOUND:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"asset not found: {body.asset_id}",
        )
    if human is repository.LinkAssetError.ASSET_NOT_READY:
        raise HTTPException(status.HTTP_409_CONFLICT, "ASSET_NOT_READY")
    return _human_out(sess, human)


@router.post(
    "/digital-humans/{digital_human_id}/assets/batch-remove",
    status_code=status.HTTP_204_NO_CONTENT,
)
def unlink_assets(
    digital_human_id: int,
    body: UnlinkAssetsIn,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> Response:
    """Remove multiple links in one transaction. Repeating the request is safe."""
    require_role_at_least(request, "readwrite")
    _csrf(request)
    if (
        repository.unlink_assets_from_digital_human(
            sess, digital_human_id, body.asset_ids
        )
        is None
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "DIGITAL_HUMAN_NOT_FOUND")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- DELETE /digital-humans/{id}/assets/{asset_id} ---------------------------


@router.delete(
    "/digital-humans/{digital_human_id}/assets/{asset_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def unlink_asset(
    digital_human_id: int,
    asset_id: int,
    request: Request,
    sess: Annotated[Session, Depends(get_session)],
) -> Response:
    """Detach one asset from one persona. Idempotent."""
    require_role_at_least(request, "readwrite")
    _csrf(request)
    repository.unlink_asset_from_digital_human(sess, digital_human_id, asset_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
