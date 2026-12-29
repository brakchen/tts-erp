from __future__ import annotations

from datetime import datetime

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


class VideoDataset(Base):
    __tablename__ = "datasets"
    __table_args__ = (
        CheckConstraint("dimension = 768", name="ck_video_search_dataset_dimension"),
        CheckConstraint("dtype = '<f4'", name="ck_video_search_dataset_dtype"),
        {"schema": "video_search"},
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    dimension: Mapped[int] = mapped_column(nullable=False)
    dtype: Mapped[str] = mapped_column(Text, nullable=False)
    frame_fractions: Mapped[list[float]] = mapped_column(JSONB, nullable=False)
    ranker_version: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("now()"), onupdate=text("now()")
    )


class VideoVector(Base):
    __tablename__ = "videos"
    __table_args__ = (
        UniqueConstraint("dataset_id", "aweme_id", name="uq_video_search_aweme"),
        CheckConstraint("video_pk >= 0", name="ck_video_search_video_pk"),
        CheckConstraint("aweme_id ~ '^[0-9]+$'", name="ck_video_search_aweme_digits"),
        CheckConstraint("length(author_name) > 0", name="ck_video_search_author"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_video_search_sha256"),
        CheckConstraint("size_bytes > 0", name="ck_video_search_size"),
        CheckConstraint(
            "abs(vector_norm(embedding) - 1.0) <= 0.001",
            name="ck_video_search_unit_norm",
        ),
        Index(
            "ix_video_search_author_snapshot",
            "dataset_id",
            "author_name",
            "video_pk",
        ),
        Index("ix_video_search_hash", "dataset_id", "sha256", "video_pk"),
        {"schema": "video_search"},
    )

    dataset_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("video_search.datasets.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    video_pk: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    aweme_id: Mapped[str] = mapped_column(Text, nullable=False)
    author_name: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    original_path: Mapped[str] = mapped_column(Text, nullable=False)
    local_path: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_completed_at: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(VECTOR(768), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("now()"), onupdate=text("now()")
    )


__all__ = ["VideoDataset", "VideoVector"]
