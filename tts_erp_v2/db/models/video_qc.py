from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


class QCNode(Base):
    __tablename__ = "qc_nodes"
    __table_args__ = ({"schema": "media"},)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    owner: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(server_default=text("false"))
    info: Mapped[dict] = mapped_column(JSONB)
    seen: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("now()"), onupdate=text("now()")
    )


class QCJob(Base):
    __tablename__ = "qc_jobs"
    __table_args__ = (
        CheckConstraint(
            "state IN ('queued','running','done','error')", name="qc_job_state"
        ),
        Index("ix_qc_queue", "state", "created_at"),
        Index("ix_qc_generation_artifact", "generation_artifact_id", unique=True),
        {"schema": "media"},
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(Text)
    source: Mapped[int | None] = mapped_column(ForeignKey("media.media_assets.id"))
    generation_artifact_id: Mapped[str | None] = mapped_column(
        ForeignKey("runninghub.artifacts.id")
    )
    reference: Mapped[int | None] = mapped_column(ForeignKey("media.media_assets.id"))
    target: Mapped[str | None] = mapped_column(ForeignKey("media.qc_nodes.id"))
    node: Mapped[str | None] = mapped_column(ForeignKey("media.qc_nodes.id"))
    state: Mapped[str] = mapped_column(Text)
    settings: Mapped[dict] = mapped_column(JSONB)
    lease: Mapped[str | None] = mapped_column(Text)
    expires: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    review: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("now()"), onupdate=text("now()")
    )
