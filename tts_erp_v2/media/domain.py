"""Pure media-asset vocabulary: kinds, upload limits and object-key layout.

The media library is a global pool with no shop partition. This module does
not touch the database or object store.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum


class AssetKind(StrEnum):
    """The two media families the library stores."""

    IMAGE = "image"
    VIDEO = "video"


class AssetStatus(StrEnum):
    """Lifecycle of one asset row."""

    AWAITING_UPLOAD = "awaiting_upload"
    READY = "ready"
    FAILED = "failed"


ALLOWED_IMAGE_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
    }
)
ALLOWED_VIDEO_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "video/mp4",
        "video/webm",
        "video/quicktime",
    }
)
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_VIDEO_BYTES = 200 * 1024 * 1024
CONTENT_TYPE_EXTENSIONS: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/quicktime": "mov",
}


def kind_for_content_type(content_type: str) -> AssetKind | None:
    """Return the asset kind for a content type, or ``None`` when rejected."""
    if content_type in ALLOWED_IMAGE_CONTENT_TYPES:
        return AssetKind.IMAGE
    if content_type in ALLOWED_VIDEO_CONTENT_TYPES:
        return AssetKind.VIDEO
    return None


def max_bytes_for(kind: AssetKind) -> int:
    """Return the size cap that applies to ``kind``."""
    if kind is AssetKind.IMAGE:
        return MAX_IMAGE_BYTES
    return MAX_VIDEO_BYTES


def allowed_content_types() -> tuple[str, ...]:
    """Every accepted content type, sorted — used for error messages."""
    return tuple(sorted(ALLOWED_IMAGE_CONTENT_TYPES | ALLOWED_VIDEO_CONTENT_TYPES))


_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SLUG_MAX = 64
_SLUG_FALLBACK = "asset"


def slugify_filename(raw: str) -> str:
    """Lowercase / hyphen / strip; cap at 64 chars; default to ``asset``."""
    if not raw:
        return _SLUG_FALLBACK
    stem = raw.rsplit(".", 1)[0] if "." in raw else raw
    slug = _SLUG_RE.sub("-", stem.lower()).strip("-")
    if not slug:
        return _SLUG_FALLBACK
    return slug[:_SLUG_MAX]


@dataclass(frozen=True, slots=True)
class ObjectKey:
    """The object key and bucket one asset is stored under."""

    bucket: str
    key: str


def build_object_key(
    *,
    bucket: str,
    asset_id: int,
    filename: str,
    content_type: str,
    on_date: datetime | None = None,
) -> ObjectKey:
    """Compose the MinIO object key for one asset."""
    day = (on_date or datetime.now(UTC)).strftime("%Y-%m-%d")
    slug = slugify_filename(filename)
    ext = CONTENT_TYPE_EXTENSIONS.get(content_type, "bin")
    return ObjectKey(
        bucket=bucket,
        key=f"assets/{day}/{asset_id}-{slug}.{ext}",
    )
