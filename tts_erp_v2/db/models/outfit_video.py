from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


class DriveDelivery(Base):
    __tablename__ = "drive_deliveries"
    __table_args__ = (
        CheckConstraint("kind IN ('original','repaired')", name="drive_delivery_kind"),
        CheckConstraint(
            "upload_state IN ('pending','uploading','ready','error')",
            name="drive_delivery_state",
        ),
        UniqueConstraint("qc_job_id", "kind", "source_sha256", name="drive_delivery_identity"),
        UniqueConstraint("drive_file_id", name="drive_delivery_file_unique"),
        {"schema": "media"},
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    qc_job_id: Mapped[str] = mapped_column(ForeignKey("media.qc_jobs.id"))
    generation_artifact_id: Mapped[str] = mapped_column(
        ForeignKey("runninghub.artifacts.id")
    )
    kind: Mapped[str] = mapped_column(Text)
    source_bucket: Mapped[str] = mapped_column(Text)
    source_object_key: Mapped[str] = mapped_column(Text)
    source_sha256: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(Text, default="video/mp4")
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    drive_id: Mapped[str | None] = mapped_column(Text)
    drive_file_id: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[str | None] = mapped_column(Text)
    upload_state: Mapped[str] = mapped_column(Text, default="pending")
    web_view_link: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    lease: Mapped[str | None] = mapped_column(Text)
    expires: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("now()"), onupdate=text("now()")
    )


class DriveExport(Base):
    __tablename__ = "drive_exports"
    __table_args__ = (
        CheckConstraint("state IN ('pending','ready','error')", name="drive_export_state"),
        {"schema": "media"},
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    request_hash: Mapped[str] = mapped_column(Text)
    delivery_ids: Mapped[list[str]] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(Text, default="pending")
    zip_file_id: Mapped[str | None] = mapped_column(Text)
    manifest_file_id: Mapped[str | None] = mapped_column(Text)
    zip_sha256: Mapped[str | None] = mapped_column(Text)
    manifest_sha256: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("now()"), onupdate=text("now()")
    )
