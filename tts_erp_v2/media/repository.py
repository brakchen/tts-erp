"""Persistence for the global media asset library and shared video packs.

Writes use short transactions over the request-scoped session. Assets are not
partitioned by shop and may be referenced by multiple packs.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum

from sqlalchemy import Select, and_, func, or_, select, tuple_, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from tts_erp_v2.db.models.media import MediaAsset, MediaPackVideo
from tts_erp_v2.media.domain import AssetKind, AssetStatus, build_object_key

# Share Python's Unicode whitespace set explicitly with SQL. PostgreSQL's
# regex \s depends on its locale and can disagree for historical labels.
_TAG_WHITESPACE = (
    "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)
_TAG_SPACES = " " * len(_TAG_WHITESPACE)
_TAG_WHITESPACE_TRANSLATION = str.maketrans(_TAG_WHITESPACE, _TAG_SPACES)


class AssetSort(Enum):
    """Orderings accepted by the asset list endpoint."""

    CREATED_DESC = "created_desc"
    CREATED_ASC = "created_asc"
    FILENAME_ASC = "filename_asc"
    FILENAME_DESC = "filename_desc"


_ASCENDING_SORTS = frozenset({AssetSort.CREATED_ASC, AssetSort.FILENAME_ASC})
_FILENAME_SORTS = frozenset({AssetSort.FILENAME_ASC, AssetSort.FILENAME_DESC})


@dataclass(frozen=True, slots=True)
class AssetCursor:
    """Keyset position of the last row handed to the caller."""

    sort: AssetSort
    key: datetime | str
    id: int


@dataclass(frozen=True, slots=True)
class AssetFilter:
    """Filters for the asset list endpoint."""

    kind: AssetKind | None = None
    keyword: str | None = None
    tag: str | None = None
    limit: int = 50
    offset: int = 0
    status: AssetStatus | None = None
    sort: AssetSort = AssetSort.CREATED_DESC
    after: AssetCursor | None = None
    pack_id: int | None = None
    exclude_pack_id: int | None = None


@dataclass(frozen=True, slots=True)
class AssetPage:
    """One page of assets plus the total matching count."""

    items: list[MediaAsset]
    total: int


class DeleteAssetError(Enum):
    ASSET_IN_USE = "asset_in_use"


def normalize_tags(tags: Iterable[str]) -> list[str]:
    """Keep distinct, nonempty labels with consistent whitespace, in input order."""
    return list(dict.fromkeys(tag for value in tags if (tag := _normalize_tag(value))))


def _normalize_tag(value: str) -> str:
    return " ".join(
        part for part in value.translate(_TAG_WHITESPACE_TRANSLATION).split(" ") if part
    )


def _normalized_asset_tag() -> ColumnElement[str]:
    """Expand each stored label, including metadata saved before normalization."""
    tag = func.unnest(MediaAsset.tags).column_valued("asset_tag", joins_implicitly=True)
    translated = func.translate(tag, _TAG_WHITESPACE, _TAG_SPACES)
    return func.btrim(func.regexp_replace(translated, " +", " ", "g"))


def _asset_base_query() -> Select:
    return select(MediaAsset).where(MediaAsset.deleted_at.is_(None))


def create_asset(
    session: Session,
    *,
    kind: AssetKind,
    filename: str,
    content_type: str,
    size_bytes: int,
    bucket: str,
    uploaded_by_key_id: str | None,
    uploaded_by_prefix: str | None,
    tags: list[str] | None = None,
) -> MediaAsset:
    """Stage a ticket row with its final object key. The caller commits it after signing."""
    asset = MediaAsset(
        kind=kind.value,
        filename=filename,
        content_type=content_type,
        size_bytes=size_bytes,
        bucket=bucket,
        object_key="placeholder",
        status=AssetStatus.AWAITING_UPLOAD.value,
        uploaded_by_key_id=uploaded_by_key_id,
        uploaded_by_prefix=uploaded_by_prefix,
        tags=normalize_tags(tags or []),
    )
    session.add(asset)
    session.flush()
    asset.object_key = build_object_key(
        bucket=bucket, asset_id=asset.id, filename=filename, content_type=content_type
    ).key
    return asset


def get_asset(session: Session, asset_id: int) -> MediaAsset | None:
    """Return one live asset row, or ``None``."""
    return session.scalar(_asset_base_query().where(MediaAsset.id == asset_id))


def record_upload_verification(
    session: Session, asset_id: int, failure_reason: str | None
) -> MediaAsset | None:
    """Record a storage check without overwriting a concurrent success."""
    asset = session.scalar(
        _asset_base_query()
        .where(MediaAsset.id == asset_id)
        .execution_options(populate_existing=True)
    )
    if asset is None:
        return None
    if asset.status != AssetStatus.READY.value:
        # Optimistic CAS: the status predicate skips the write when a
        # concurrent verification already marked the asset READY.
        if failure_reason is None:
            session.execute(
                update(MediaAsset)
                .where(
                    MediaAsset.id == asset_id,
                    MediaAsset.status != AssetStatus.READY.value,
                )
                .values(
                    failure_reason=None,
                    status=AssetStatus.READY.value,
                    uploaded_at=datetime.now(UTC),
                )
            )
        else:
            session.execute(
                update(MediaAsset)
                .where(
                    MediaAsset.id == asset_id,
                    MediaAsset.status != AssetStatus.READY.value,
                )
                .values(
                    failure_reason=failure_reason,
                    status=AssetStatus.FAILED.value,
                )
            )
    session.commit()
    return session.scalar(
        _asset_base_query()
        .where(MediaAsset.id == asset_id)
        .execution_options(populate_existing=True)
    )


def update_asset_metadata(
    session: Session,
    asset_id: int,
    *,
    filename: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
) -> MediaAsset | None:
    """Edit the metadata supplied by the caller and leave other fields unchanged."""
    values: dict[str, object] = {}
    if filename is not None:
        values["filename"] = filename
    if description is not None:
        values["description"] = description
    if tags is not None:
        values["tags"] = normalize_tags(tags)
    if values:
        session.execute(
            update(MediaAsset)
            .where(MediaAsset.id == asset_id, MediaAsset.deleted_at.is_(None))
            .values(**values),
        )
        session.commit()
    return get_asset(session, asset_id)


def record_asset_cover(
    session: Session,
    asset_id: int,
    *,
    cover_object_key: str,
    width: int,
    height: int,
    duration_seconds: float | None,
) -> bool:
    """Record cover metadata once; a concurrent or deleted asset keeps it unset."""
    result = session.execute(
        update(MediaAsset)
        .where(
            MediaAsset.id == asset_id,
            MediaAsset.deleted_at.is_(None),
            MediaAsset.status == AssetStatus.READY.value,
            MediaAsset.cover_object_key.is_(None),
        )
        .values(
            cover_object_key=cover_object_key,
            duration_seconds=duration_seconds,
            width=width,
            height=height,
        )
    )
    session.commit()
    return bool(result.rowcount)


def soft_delete_asset(
    session: Session, asset_id: int
) -> MediaAsset | DeleteAssetError | None:
    """Delete only an asset with no pack references, serialized with pack writes."""
    # Pack writes take FOR SHARE on this same row. Once this lock is held, no
    # new reference can commit between the check and deletion.
    asset = session.scalar(
        _asset_base_query()
        .where(MediaAsset.id == asset_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if asset is None:
        return None
    in_use = session.scalar(
        select(
            select(MediaPackVideo.asset_id)
            .where(MediaPackVideo.asset_id == asset_id)
            .exists()
        )
    )
    if in_use:
        return DeleteAssetError.ASSET_IN_USE
    session.execute(
        update(MediaAsset)
        .where(MediaAsset.id == asset_id)
        .values(deleted_at=datetime.now(UTC)),
    )
    session.commit()
    return asset


def list_assets(session: Session, filters: AssetFilter) -> AssetPage:
    """List live assets with filters and a total count."""
    conditions = [MediaAsset.deleted_at.is_(None)]
    if filters.kind is not None:
        conditions.append(MediaAsset.kind == filters.kind.value)
    if filters.status is not None:
        conditions.append(MediaAsset.status == filters.status.value)
    if filters.keyword:
        keyword = filters.keyword
        matching_tag = (
            select(1)
            .where(_normalized_asset_tag().icontains(keyword, autoescape=True))
            .correlate(MediaAsset)
            .exists()
        )
        conditions.append(
            or_(
                MediaAsset.filename.icontains(keyword, autoescape=True),
                MediaAsset.description.icontains(keyword, autoescape=True),
                matching_tag,
            )
        )
    if filters.tag:
        conditions.append(
            select(1)
            .where(_normalized_asset_tag() == _normalize_tag(filters.tag))
            .correlate(MediaAsset)
            .exists()
        )
    if filters.pack_id is not None:
        members = select(MediaPackVideo.asset_id).where(
            MediaPackVideo.pack_id == filters.pack_id
        )
        conditions.append(MediaAsset.id.in_(members))
    if filters.exclude_pack_id is not None:
        members = select(MediaPackVideo.asset_id).where(
            MediaPackVideo.pack_id == filters.exclude_pack_id
        )
        conditions.append(MediaAsset.id.not_in(members))

    total = session.scalar(
        select(func.count()).select_from(MediaAsset).where(and_(*conditions))
    )
    query = select(MediaAsset).where(and_(*conditions))
    key_column = _sort_key_column(filters.sort)
    ascending = filters.sort in _ASCENDING_SORTS
    if filters.after is not None:
        position = tuple_(key_column, MediaAsset.id)
        boundary = tuple_(filters.after.key, filters.after.id)
        query = query.where(position > boundary if ascending else position < boundary)
    rows = session.scalars(
        query.order_by(
            key_column.asc() if ascending else key_column.desc(),
            MediaAsset.id.asc() if ascending else MediaAsset.id.desc(),
        )
        .limit(filters.limit)
        .offset(filters.offset)
    ).all()
    return AssetPage(items=list(rows), total=total or 0)


def sort_uses_filename(sort: AssetSort) -> bool:
    """Whether one sort option orders by filename instead of creation time."""
    return sort in _FILENAME_SORTS


def _sort_key_column(sort: AssetSort) -> ColumnElement:
    """Return the leading ORDER BY column of one sort option."""
    if sort_uses_filename(sort):
        return MediaAsset.filename
    return MediaAsset.created_at


def list_asset_tags(session: Session) -> list[str]:
    """Read candidate labels from live ready assets without creating records."""
    tags = session.scalars(
        select(_normalized_asset_tag())
        .select_from(MediaAsset)
        .where(
            MediaAsset.deleted_at.is_(None),
            MediaAsset.status == AssetStatus.READY.value,
        )
        .distinct()
    ).all()
    return sorted(normalize_tags(tags))


__all__ = [
    "AssetCursor",
    "AssetFilter",
    "AssetPage",
    "AssetSort",
    "DeleteAssetError",
    "create_asset",
    "get_asset",
    "list_asset_tags",
    "list_assets",
    "normalize_tags",
    "record_asset_cover",
    "record_upload_verification",
    "soft_delete_asset",
    "sort_uses_filename",
    "update_asset_metadata",
]
