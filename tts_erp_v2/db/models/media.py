"""SQLAlchemy models for the global media asset library and shared video packs."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


class MediaAsset(Base):
    """One uploaded image or video stored in the media bucket."""

    __tablename__ = "media_assets"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('image','video')",
            name="media_asset_kind_check",
        ),
        CheckConstraint(
            "status IN ('awaiting_upload','ready','failed')",
            name="media_asset_status_check",
        ),
        CheckConstraint("size_bytes > 0", name="media_asset_size_check"),
        Index("ix_media_assets_status", "status"),
        Index("ix_media_assets_created", text("created_at DESC"), text("id DESC")),
        {"schema": "media"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    bucket: Mapped[str] = mapped_column(Text, nullable=False)
    object_key: Mapped[str] = mapped_column(Text, nullable=False)
    caption_object_key: Mapped[str | None] = mapped_column(Text)
    caption_language: Mapped[str | None] = mapped_column(Text)
    cover_object_key: Mapped[str | None] = mapped_column(Text)
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'awaiting_upload'")
    )
    failure_reason: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    uploaded_by_key_id: Mapped[str | None] = mapped_column(Text)
    uploaded_by_prefix: Mapped[str | None] = mapped_column(Text)
    uploaded_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False,
        server_default=text("now()"),
        onupdate=text("now()"),
    )


class MediaPack(Base):
    """A named collection of references to existing library videos."""

    __tablename__ = "media_packs"
    __table_args__ = (
        UniqueConstraint("creation_token", name="uq_media_packs_creation_token"),
        {"schema": "media"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    creation_token: Mapped[UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), onupdate=text("now()")
    )


class MediaPackVideo(Base):
    __tablename__ = "media_pack_videos"
    __table_args__ = (
        CheckConstraint("position > 0", name="ck_media_pack_videos_position_positive"),
        UniqueConstraint("pack_id", "position", name="uq_media_pack_videos_pack_position"),
        Index("ix_media_pack_videos_asset", "asset_id"),
        {"schema": "media"},
    )

    pack_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("media.media_packs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    asset_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("media.media_assets.id", ondelete="CASCADE"),
        primary_key=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), onupdate=text("now()")
    )


__all__ = ["MediaAsset", "MediaPack", "MediaPackVideo"]
