"""Persistence for shared video packs and their associations."""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Numeric, case, delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.media import (
    DigitalHuman,
    DigitalHumanPack,
    MediaAsset,
    MediaPack,
    MediaPackVideo,
)


class PackError(ValueError):
    """Stable error code for a rejected pack operation."""


@dataclass(frozen=True, slots=True)
class PackSummary:
    id: int
    name: str
    video_count: int

    @property
    def category(self) -> str:
        return self.name.split(" / ", 1)[0].strip()

    @property
    def template_number(self) -> int:
        match = re.search(r"模板([0-9]+)", self.name)
        return int(match.group(1)) if match else 0

    @property
    def sort_key(self) -> tuple[str, int, str, int]:
        return self.category.lower(), self.template_number, self.name, self.id


@dataclass(frozen=True, slots=True)
class PackVideo:
    position: int
    asset: MediaAsset


def _summary_query():
    count = (
        select(func.count())
        .where(MediaPackVideo.pack_id == MediaPack.id)
        .correlate(MediaPack)
        .scalar_subquery()
    )
    return select(MediaPack.id, MediaPack.name, count)


def get_pack(session: Session, pack_id: int) -> PackSummary:
    row = session.execute(_summary_query().where(MediaPack.id == pack_id)).one_or_none()
    if row is None:
        raise PackError("PACK_NOT_FOUND")
    return PackSummary(*row)


def list_pack_videos(session: Session, pack_id: int) -> list[PackVideo]:
    get_pack(session, pack_id)
    rows = session.execute(
        select(MediaPackVideo.position, MediaAsset)
        .join(MediaAsset, MediaAsset.id == MediaPackVideo.asset_id)
        .where(MediaPackVideo.pack_id == pack_id, MediaAsset.deleted_at.is_(None))
        .order_by(MediaPackVideo.position)
    ).all()
    return [PackVideo(position, asset) for position, asset in rows]


def _category_expression():
    return func.lower(func.trim(func.split_part(MediaPack.name, " / ", 1)))


def _template_expression():
    return func.coalesce(
        func.cast(func.substring(MediaPack.name, "模板([0-9]+)"), Numeric),
        0,
    )


def list_packs(
    session: Session,
    *,
    digital_human_id: int | None,
    exclude_digital_human_id: int | None,
    after: tuple[str, int, str, int] | None,
    limit: int,
    category: str | None = None,
    keyword: str | None = None,
) -> tuple[list[PackSummary], int]:
    filters = []
    if digital_human_id is not None:
        if (
            session.scalar(
                select(DigitalHuman.id).where(
                    DigitalHuman.id == digital_human_id,
                    DigitalHuman.deleted_at.is_(None),
                )
            )
            is None
        ):
            raise PackError("HUMAN_NOT_FOUND")
        filters.append(
            MediaPack.id.in_(
                select(DigitalHumanPack.pack_id).where(
                    DigitalHumanPack.digital_human_id == digital_human_id
                )
            )
        )
    if exclude_digital_human_id is not None:
        filters.append(
            MediaPack.id.not_in(
                select(DigitalHumanPack.pack_id).where(
                    DigitalHumanPack.digital_human_id == exclude_digital_human_id
                )
            )
        )
    if category:
        filters.append(_category_expression() == category.strip().lower())
    if keyword:
        filters.append(MediaPack.name.icontains(keyword, autoescape=True))
    total = session.scalar(select(func.count()).select_from(MediaPack).where(*filters))
    query = _summary_query().where(*filters)
    if after is not None:
        query = query.where(
            tuple_(_category_expression(), _template_expression(), MediaPack.name, MediaPack.id) > tuple_(*after)
        )
    rows = session.execute(
        query.order_by(
            _category_expression(), _template_expression(), MediaPack.name, MediaPack.id
        ).limit(limit)
    )
    return [PackSummary(*row) for row in rows], total or 0


def list_pack_categories(session: Session) -> list[str]:
    expression = func.trim(func.split_part(MediaPack.name, " / ", 1))
    rows = session.scalars(
        select(func.min(expression)).group_by(func.lower(expression)).order_by(func.lower(expression))
    ).all()
    return [row for row in rows if row]


def _lock_human(session: Session, human_id: int) -> None:
    if (
        session.scalar(
            select(DigitalHuman.id)
            .where(DigitalHuman.id == human_id, DigitalHuman.deleted_at.is_(None))
            .with_for_update()
        )
        is None
    ):
        raise PackError("HUMAN_NOT_FOUND")


def _lock_pack(session: Session, pack_id: int) -> None:
    if (
        session.scalar(
            select(MediaPack.id).where(MediaPack.id == pack_id).with_for_update()
        )
        is None
    ):
        raise PackError("PACK_NOT_FOUND")


def _add_videos(session: Session, pack_id: int, asset_ids: list[int]) -> None:
    ids = list(dict.fromkeys(asset_ids))
    # Share the asset row lock with direct persona links and asset deletion.
    ready = session.scalars(
        select(MediaAsset.id)
        .where(
            MediaAsset.id.in_(ids),
            MediaAsset.kind == "video",
            MediaAsset.status == "ready",
            MediaAsset.deleted_at.is_(None),
            MediaAsset.is_portrait.is_(False),
        )
        .order_by(MediaAsset.id)
        .with_for_update(read=True)
    ).all()
    if len(ready) != len(ids):
        raise PackError("PACK_REQUIRES_READY_VIDEOS")
    existing = set(session.scalars(
        select(MediaPackVideo.asset_id).where(
            MediaPackVideo.pack_id == pack_id, MediaPackVideo.asset_id.in_(ids)
        )
    ).all())
    added = [asset_id for asset_id in ids if asset_id not in existing]
    if not added:
        return
    current_count = session.scalar(
        select(func.count()).where(MediaPackVideo.pack_id == pack_id)
    ) or 0
    if current_count + len(added) > 200:
        raise PackError("PACK_VIDEO_LIMIT_EXCEEDED")
    next_position = (session.scalar(
        select(func.coalesce(func.max(MediaPackVideo.position), 0)).where(
            MediaPackVideo.pack_id == pack_id
        )
    ) or 0) + 1
    session.execute(
        insert(MediaPackVideo).values([
            {"pack_id": pack_id, "asset_id": asset_id, "position": next_position + index}
            for index, asset_id in enumerate(added)
        ])
    )


def _link_pack(session: Session, human_id: int, pack_id: int) -> None:
    session.execute(
        insert(DigitalHumanPack)
        .values(digital_human_id=human_id, pack_id=pack_id)
        .on_conflict_do_nothing(index_elements=["digital_human_id", "pack_id"])
    )


def create_pack(
    session: Session, name: str, token: UUID, asset_ids: list[int], human_id: int | None
) -> PackSummary:
    if human_id is not None:
        _lock_human(session, human_id)
    pack_id = session.scalar(
        insert(MediaPack)
        .values(name=name, creation_token=token)
        .on_conflict_do_nothing(index_elements=["creation_token"])
        .returning(MediaPack.id)
    )
    if pack_id is None:
        existing = session.execute(
            select(MediaPack.id).where(MediaPack.creation_token == token)
        ).scalar_one()
        return get_pack(session, existing)
    _add_videos(session, pack_id, asset_ids)
    if human_id is not None:
        _link_pack(session, human_id, pack_id)
    result = get_pack(session, pack_id)
    session.commit()
    return result


def add_videos(session: Session, pack_id: int, asset_ids: list[int]) -> PackSummary:
    _lock_pack(session, pack_id)
    _add_videos(session, pack_id, asset_ids)
    result = get_pack(session, pack_id)
    session.commit()
    return result


def _rewrite_order(session: Session, pack_id: int, asset_ids: list[int]) -> None:
    if not asset_ids:
        return
    session.execute(
        update(MediaPackVideo)
        .where(MediaPackVideo.pack_id == pack_id)
        .values(position=MediaPackVideo.position + 1_000_000)
    )
    session.execute(
        update(MediaPackVideo)
        .where(MediaPackVideo.pack_id == pack_id)
        .values(position=case(
            {asset_id: index for index, asset_id in enumerate(asset_ids, 1)},
            value=MediaPackVideo.asset_id,
        ))
    )


def remove_video(session: Session, pack_id: int, asset_id: int) -> None:
    _lock_pack(session, pack_id)
    result = session.execute(
        delete(MediaPackVideo).where(
            MediaPackVideo.pack_id == pack_id, MediaPackVideo.asset_id == asset_id
        )
    )
    if result.rowcount:
        remaining = list(session.scalars(
            select(MediaPackVideo.asset_id)
            .where(MediaPackVideo.pack_id == pack_id)
            .order_by(MediaPackVideo.position)
        ).all())
        _rewrite_order(session, pack_id, remaining)
    session.commit()


def reorder_videos(session: Session, pack_id: int, asset_ids: list[int]) -> list[PackVideo]:
    _lock_pack(session, pack_id)
    current = list(session.scalars(
        select(MediaPackVideo.asset_id)
        .where(MediaPackVideo.pack_id == pack_id)
        .order_by(MediaPackVideo.position)
    ).all())
    if len(asset_ids) != len(current) or len(set(asset_ids)) != len(current) or set(asset_ids) != set(current):
        raise PackError("PACK_ORDER_MEMBERS_REQUIRED")
    _rewrite_order(session, pack_id, asset_ids)
    session.commit()
    return list_pack_videos(session, pack_id)


def attach_pack(session: Session, human_id: int, pack_id: int) -> PackSummary:
    _lock_human(session, human_id)
    pack = get_pack(session, pack_id)
    _link_pack(session, human_id, pack_id)
    session.commit()
    return pack


def detach_pack(session: Session, human_id: int, pack_id: int) -> None:
    _lock_human(session, human_id)
    session.execute(
        delete(DigitalHumanPack).where(
            DigitalHumanPack.digital_human_id == human_id,
            DigitalHumanPack.pack_id == pack_id,
        )
    )
    session.commit()


def pack_contexts_for_assets(session: Session, asset_ids: list[int]) -> dict[int, list[tuple[int, str, int]]]:
    if not asset_ids:
        return {}
    rows = session.execute(
        select(MediaPackVideo.asset_id, MediaPack.id, MediaPack.name, MediaPackVideo.position)
        .join(MediaPack, MediaPack.id == MediaPackVideo.pack_id)
        .where(MediaPackVideo.asset_id.in_(asset_ids))
        .order_by(MediaPack.id.desc(), MediaPackVideo.position)
    ).all()
    result: dict[int, list[tuple[int, str, int]]] = {}
    for asset_id, pack_id, name, position in rows:
        result.setdefault(asset_id, []).append((pack_id, name, position))
    return result


def packs_for_video(session: Session, asset_id: int) -> list[tuple[int, str, int]]:
    return pack_contexts_for_assets(session, [asset_id]).get(asset_id, [])
