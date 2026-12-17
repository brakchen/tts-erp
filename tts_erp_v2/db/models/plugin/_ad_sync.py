"""广告采集同步记账表：快照、分片、同步批次与采集租约。"""


from __future__ import annotations


from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


class AdSyncSnapshot(Base):
    __tablename__ = "ad_sync_snapshots"
    __table_args__ = (
        CheckConstraint("last_kind IN ('daily', 'today')", name="ck_ad_sync_snapshots_kind"),
        CheckConstraint("row_count >= 0", name="ck_ad_sync_snapshots_row_count"),
        CheckConstraint(
            "payload_hash ~ '^[0-9a-f]{64}$'", name="ck_ad_sync_snapshots_hash"
        ),
        Index(
            "ix_ad_sync_snapshots_seller_received",
            "seller_id",
            text("received_at DESC"),
        ),
        {"schema": "plugin"},
    )

    seller_id: Mapped[str] = mapped_column(Text, primary_key=True)
    advertiser_id: Mapped[str] = mapped_column(Text, primary_key=True)
    endpoint: Mapped[str] = mapped_column(Text, primary_key=True)
    campaign_id: Mapped[str] = mapped_column(Text, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    last_kind: Mapped[str] = mapped_column(Text, nullable=False)
    last_snapshot_id: Mapped[str] = mapped_column(Text, nullable=False)
    last_request_id: Mapped[str | None] = mapped_column(Text)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    last_replay_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)


class AdCollectionLease(Base):
    __tablename__ = "ad_collection_leases"
    __table_args__ = ({"schema": "plugin"},)

    seller_id: Mapped[str] = mapped_column(Text, primary_key=True)
    advertiser_id: Mapped[str] = mapped_column(Text, primary_key=True)
    instance_id: Mapped[UUID | None]
    plugin_version: Mapped[str | None] = mapped_column(Text)
    lease_generation: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    acquired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enforced: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    task_success_at: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))


class AdSyncRun(Base):
    __tablename__ = "ad_sync_runs"
    __table_args__ = (
        CheckConstraint(
            "listed_campaign_count >= 0", name="ck_ad_sync_runs_listed_count"
        ),
        CheckConstraint(
            "jsonb_typeof(selected_campaign_ids) = 'array'",
            name="ck_ad_sync_runs_selected_type",
        ),
        Index(
            "ix_ad_sync_runs_scope_day_observed",
            "seller_id",
            "advertiser_id",
            "endpoint",
            "day",
            text("observed_at DESC"),
            postgresql_where=text("completed_at IS NOT NULL"),
        ),
        {"schema": "plugin"},
    )

    snapshot_id: Mapped[str] = mapped_column(Text, primary_key=True)
    seller_id: Mapped[str] = mapped_column(Text, nullable=False)
    advertiser_id: Mapped[str] = mapped_column(Text, nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    instance_id: Mapped[UUID | None]
    lease_generation: Mapped[int | None] = mapped_column(BigInteger)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    listed_campaign_count: Mapped[int] = mapped_column(Integer, nullable=False)
    selected_campaign_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class AdSyncSnapshotPart(Base):
    __tablename__ = "ad_sync_snapshot_parts"
    __table_args__ = (
        CheckConstraint(
            "chunk_index >= 1 AND chunk_count >= 1 AND chunk_index <= chunk_count",
            name="ck_ad_sync_snapshot_parts_chunk",
        ),
        CheckConstraint(
            "payload_hash ~ '^[0-9a-f]{64}$'",
            name="ck_ad_sync_snapshot_parts_hash",
        ),
        CheckConstraint(
            "jsonb_typeof(rows) = 'array'", name="ck_ad_sync_snapshot_parts_rows"
        ),
        CheckConstraint(
            "total_count >= 0", name="ck_ad_sync_snapshot_parts_total_count"
        ),
        {"schema": "plugin"},
    )

    snapshot_id: Mapped[str] = mapped_column(Text, primary_key=True)
    seller_id: Mapped[str] = mapped_column(Text, primary_key=True)
    advertiser_id: Mapped[str] = mapped_column(Text, primary_key=True)
    endpoint: Mapped[str] = mapped_column(Text, primary_key=True)
    campaign_id: Mapped[str] = mapped_column(Text, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    chunk_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    request_id: Mapped[str | None] = mapped_column(Text)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)
    rows: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    total_count: Mapped[int | None] = mapped_column(Integer)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
