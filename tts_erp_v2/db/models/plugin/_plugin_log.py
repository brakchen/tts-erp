"""插件端运行时日志表。"""


from __future__ import annotations


from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


# plugin_logs ────────────────────────────────────────────────────────
# 插件端日志上传表（Chrome 扩展运行时日志）。
# migration 0019；所有读写走 tts_erp_v2/plugin/ads/repository.py（raw SQL）。
class PluginLog(Base):
    __tablename__ = "plugin_logs"
    __table_args__ = (
        CheckConstraint(
            "level IN ('info', 'warn', 'error')",
            name="ck_plugin_logs_level",
        ),
        Index("idx_plugin_logs_seller_time", "seller_id", "occurred_at"),
        Index("idx_plugin_logs_level", "level", "occurred_at"),
        Index("idx_plugin_logs_plugin_name", "plugin_name"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    seller_id: Mapped[str] = mapped_column(Text, nullable=False)
    advertiser_id: Mapped[str] = mapped_column(Text, nullable=False)
    plugin_version: Mapped[str] = mapped_column(Text, nullable=False)
    plugin_name: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("''")
    )
    level: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[dict | None] = mapped_column(JSONB)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=text("now()"),
    )
