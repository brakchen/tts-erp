"""HTTP endpoints for shared video packs within the existing media API."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session, require_cookie_csrf, require_role_at_least
from tts_erp_v2.api.v2.media._helpers import _asset_with_preview
from tts_erp_v2.api.v2.media._schemas import AssetOut
from tts_erp_v2.media import packs

router = APIRouter()
SessionDep = Annotated[Session, Depends(get_session)]
RecordId = Annotated[int, Field(ge=1)]


class PackOut(BaseModel):
    pack_id: int = Field(serialization_alias="packId")
    name: str
    video_count: int = Field(serialization_alias="videoCount")
    category: str
    template_number: int = Field(serialization_alias="templateNumber")


class PackPageOut(BaseModel):
    items: list[PackOut]
    total: int
    next_cursor: str | None = Field(serialization_alias="nextCursor")


class PackVideoOut(BaseModel):
    position: int
    asset: AssetOut


class PackVideoListOut(BaseModel):
    items: list[PackVideoOut]
    total: int


class PackVideosIn(BaseModel):
    asset_ids: list[RecordId] = Field(alias="assetIds", min_length=1, max_length=200)


class PackCreateIn(PackVideosIn):
    name: str = Field(min_length=1, max_length=80)
    creation_token: UUID = Field(alias="creationToken")
    digital_human_id: int | None = Field(default=None, alias="digitalHumanId", ge=1)


class PackLinkIn(BaseModel):
    pack_id: int = Field(alias="packId", ge=1)


def _out(pack: packs.PackSummary) -> PackOut:
    return PackOut(
        pack_id=pack.id,
        name=pack.name,
        video_count=pack.video_count,
        category=pack.category,
        template_number=pack.template_number,
    )


def _cursor(pack: packs.PackSummary) -> str:
    category, template, name, pack_id = pack.sort_key
    raw = json.dumps(
        {"category": category, "template": template, "name": name, "id": pack_id},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _after_cursor(value: str) -> tuple[str, int, str, int]:
    try:
        payload = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
        if (
            not isinstance(payload["category"], str) or len(payload["category"]) > 80
            or type(payload["template"]) is not int or payload["template"] < 0
            or not isinstance(payload["name"], str) or len(payload["name"]) > 80
            or type(payload["id"]) is not int or payload["id"] <= 0
        ):
            raise ValueError
        return payload["category"], payload["template"], payload["name"], payload["id"]
    except (ValueError, TypeError, KeyError, binascii.Error) as error:
        raise HTTPException(400, "INVALID_CURSOR") from error


def _videos_out(session: Session, pack_id: int, rows: list[packs.PackVideo] | None = None) -> PackVideoListOut:
    rows = packs.list_pack_videos(session, pack_id) if rows is None else rows
    contexts = packs.pack_contexts_for_assets(session, [row.asset.id for row in rows])
    return PackVideoListOut(
        items=[
            PackVideoOut(
                position=row.position,
                asset=_asset_with_preview(row.asset, pack_contexts=contexts.get(row.asset.id, [])),
            )
            for row in rows
        ],
        total=len(rows),
    )


def _read(request: Request) -> None:
    require_role_at_least(request, "readonly")


def _write(request: Request) -> None:
    require_role_at_least(request, "readwrite")
    require_cookie_csrf(request)


@contextmanager
def _operation(session: Session) -> Iterator[None]:
    try:
        yield
    except packs.PackError as error:
        session.rollback()
        code = str(error)
        raise HTTPException(
            404 if code.endswith("_NOT_FOUND") else 422, code
        ) from error


@router.get("/packs", dependencies=[Depends(_read)])
def list_packs(
    session: SessionDep,
    digital_human_id: int | None = Query(default=None, alias="digitalHumanId", ge=1),
    exclude_digital_human_id: int | None = Query(
        default=None, alias="excludeDigitalHumanId", ge=1
    ),
    category: str | None = Query(default=None, max_length=80),
    keyword: str | None = Query(default=None, max_length=120),
    cursor: str = Query(default="", max_length=2048),
    limit: int = Query(default=12, ge=1, le=200),
) -> PackPageOut:
    after = _after_cursor(cursor) if cursor else None
    with _operation(session):
        rows, total = packs.list_packs(
            session,
            digital_human_id=digital_human_id,
            exclude_digital_human_id=exclude_digital_human_id,
            after=after,
            limit=limit + 1,
            category=category,
            keyword=keyword,
        )
    return PackPageOut(
        items=[_out(row) for row in rows[:limit]],
        total=total,
        next_cursor=_cursor(rows[limit - 1]) if len(rows) > limit else None,
    )


@router.get("/packs/categories", dependencies=[Depends(_read)])
def list_pack_categories(session: SessionDep) -> list[str]:
    return packs.list_pack_categories(session)


@router.get("/packs/{pack_id}", dependencies=[Depends(_read)])
def get_pack(pack_id: int, session: SessionDep) -> PackOut:
    with _operation(session):
        return _out(packs.get_pack(session, pack_id))


@router.get("/packs/{pack_id}/videos", dependencies=[Depends(_read)])
def list_pack_videos(pack_id: int, session: SessionDep) -> PackVideoListOut:
    with _operation(session):
        return _videos_out(session, pack_id)


@router.put("/packs/{pack_id}/videos/order", dependencies=[Depends(_write)])
def reorder_videos(pack_id: int, body: PackVideosIn, session: SessionDep) -> PackVideoListOut:
    with _operation(session):
        rows = packs.reorder_videos(session, pack_id, body.asset_ids)
        return _videos_out(session, pack_id, rows)


@router.post("/packs", status_code=201, dependencies=[Depends(_write)])
def create_pack(body: PackCreateIn, session: SessionDep) -> PackOut:
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "PACK_NAME_REQUIRED")
    with _operation(session):
        return _out(
            packs.create_pack(
                session,
                name,
                body.creation_token,
                body.asset_ids,
                body.digital_human_id,
            )
        )


@router.post("/packs/{pack_id}/videos", dependencies=[Depends(_write)])
def add_videos(pack_id: int, body: PackVideosIn, session: SessionDep) -> PackOut:
    with _operation(session):
        return _out(packs.add_videos(session, pack_id, body.asset_ids))


@router.delete(
    "/packs/{pack_id}/videos/{asset_id}",
    status_code=204,
    dependencies=[Depends(_write)],
)
def remove_video(pack_id: int, asset_id: int, session: SessionDep) -> Response:
    with _operation(session):
        packs.remove_video(session, pack_id, asset_id)
    return Response(status_code=204)


@router.post("/digital-humans/{digital_human_id}/packs", dependencies=[Depends(_write)])
def attach_pack(
    digital_human_id: int, body: PackLinkIn, session: SessionDep
) -> PackOut:
    with _operation(session):
        return _out(packs.attach_pack(session, digital_human_id, body.pack_id))


@router.delete(
    "/digital-humans/{digital_human_id}/packs/{pack_id}",
    status_code=204,
    dependencies=[Depends(_write)],
)
def detach_pack(digital_human_id: int, pack_id: int, session: SessionDep) -> Response:
    with _operation(session):
        packs.detach_pack(session, digital_human_id, pack_id)
    return Response(status_code=204)
