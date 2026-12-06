"""Daily publication ledger. Manual Artemis tasks retain their own contract.

All identifiers exposed to executors are opaque UUIDs. JSON snapshots are replaced,
never mutated in place, and service writes run in the caller's transaction.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


class DailyBatch(Base):
    __tablename__ = "daily_batches"
    __table_args__ = (
        Index("uq_daily_batch_day", "workflow_key", "business_date", unique=True,
              postgresql_where=text("deleted_at IS NULL")),
        CheckConstraint("phase IN ('planned','publishing','linking','complete','partial')", name="daily_batch_phase_check"),
        {"schema": "publishing"},
    )
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    workflow_key: Mapped[str] = mapped_column(Text, nullable=False)
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    timezone: Mapped[str] = mapped_column(Text, nullable=False, default="Asia/Shanghai")
    policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    policy: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    phase: Mapped[str] = mapped_column(Text, nullable=False, default="planned")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    control_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    # Soft delete: voided batches keep their ledger rows but leave the day's scope.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DailyStorePlan(Base):
    __tablename__ = "daily_store_plans"
    __table_args__ = (UniqueConstraint("batch_id", "shop_pk", name="uq_daily_store_plan"), {"schema": "publishing"})
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("publishing.daily_batches.id", ondelete="RESTRICT"), nullable=False)
    shop_pk: Mapped[int] = mapped_column(BigInteger, nullable=False)
    manifest_hash: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    original_count: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class DailyVideoTask(Base):
    __tablename__ = "daily_video_tasks"
    __table_args__ = (
        UniqueConstraint("plan_id", "publication_key", name="uq_daily_video_intent"),
        CheckConstraint("recovery_round BETWEEN 0 AND 3", name="daily_video_round_check"),
        Index("uq_daily_platform_publication", "platform_video_id", unique=True, postgresql_where=text("platform_video_id IS NOT NULL")),
        Index("uq_daily_video_hash", "batch_id", "shop_pk", "video_hash", unique=True,
              postgresql_where=text("video_hash IS NOT NULL")),
        {"schema": "publishing"},
    )
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("publishing.daily_batches.id", ondelete="RESTRICT"), nullable=False, index=True)
    # Legacy frozen-plan lineage. New rows are registered by the publisher at
    # send time and carry no plan.
    plan_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_store_plans.id", ondelete="RESTRICT"))
    shop_pk: Mapped[int] = mapped_column(BigInteger, nullable=False)
    publication_key: Mapped[str] = mapped_column(Text, nullable=False)
    device_serial: Mapped[str] = mapped_column(Text, nullable=False)
    product_id: Mapped[str] = mapped_column(Text, nullable=False)
    # Declared by the publishing host before the upload starts; this is the
    # dedupe identity, not a planned scope.
    video_hash: Mapped[str | None] = mapped_column(Text)
    video_path: Mapped[str | None] = mapped_column(Text)
    publication_marker: Mapped[str | None] = mapped_column(Text)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    publish_status: Mapped[str] = mapped_column(Text, nullable=False, default="planned")
    link_status: Mapped[str] = mapped_column(Text, nullable=False, default="not_started")
    music_status: Mapped[str] = mapped_column(Text, nullable=False, default="unknown")
    recovery_round: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    platform_video_id: Mapped[str | None] = mapped_column(Text)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)


class DailyExecutorGrant(Base):
    """Server-managed principal scope; registration never grants itself access."""
    __tablename__ = "daily_executor_grants"
    __table_args__ = ({"schema": "publishing"},)
    actor: Mapped[str] = mapped_column(Text, primary_key=True)
    resources: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    operations: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    shop_pks: Mapped[list[int]] = mapped_column(JSONB, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class DailyDeviceBinding(Base):
    """Authoritative device-to-shop binding; serial is the hardware id, never an address."""
    __tablename__ = "daily_device_bindings"
    __table_args__ = (
        UniqueConstraint("shop_pk", "machine_index", name="uq_daily_device_binding_machine"),
        CheckConstraint("device_serial ~ '^[A-Za-z0-9]{4,64}$'", name="daily_device_binding_serial_check"),
        CheckConstraint("machine_index >= 1", name="daily_device_binding_index_check"),
        {"schema": "publishing"},
    )
    device_serial: Mapped[str] = mapped_column(Text, primary_key=True)
    shop_pk: Mapped[int] = mapped_column(BigInteger, ForeignKey("commerce.shops.id", ondelete="RESTRICT"), nullable=False)
    machine_label: Mapped[str] = mapped_column(Text, nullable=False)
    machine_index: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class DailyDeviceControlLease(Base):
    """One active browser-control holder per device; TTL-bound, not an action lease."""
    __tablename__ = "daily_device_control_leases"
    __table_args__ = (
        UniqueConstraint("session_id", name="uq_daily_device_control_session"),
        CheckConstraint("generation >= 1", name="daily_device_control_generation_check"),
        CheckConstraint("device_serial ~ '^[A-Za-z0-9]{4,64}$'", name="daily_device_control_serial_check"),
        Index("ix_daily_device_control_expires_at", "expires_at"),
        {"schema": "publishing"},
    )
    device_serial: Mapped[str] = mapped_column(Text, primary_key=True)
    session_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    holder_actor: Mapped[str] = mapped_column(Text, nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()"))
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    forced_from_session_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    forced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DailyExecutionSession(Base):
    __tablename__ = "daily_execution_sessions"
    __table_args__ = (UniqueConstraint("actor", "request_id", name="uq_daily_session_request"), {"schema": "publishing"})
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    request_id: Mapped[str] = mapped_column(Text, nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False)
    client_instance: Mapped[str] = mapped_column(Text, nullable=False)
    protocol_version: Mapped[str] = mapped_column(Text, nullable=False)
    resources: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    operations: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    shop_pks: Mapped[list[int]] = mapped_column(JSONB, nullable=False)
    grant_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class DailyAction(Base):
    __tablename__ = "daily_actions"
    __table_args__ = (
        UniqueConstraint("logical_key", name="uq_daily_action_logical"),
        CheckConstraint("status IN ('queued','leased','inflight','settled','blocked','orphaned','cancelled')", name="daily_action_status_check"),
        Index("uq_daily_session_active_slot", "execution_session_id", unique=True, postgresql_where=text("status IN ('leased','inflight')")),
        {"schema": "publishing"},
    )
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("publishing.daily_batches.id", ondelete="RESTRICT"), nullable=False, index=True)
    video_task_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_video_tasks.id", ondelete="RESTRICT"))
    logical_key: Mapped[str] = mapped_column(Text, nullable=False)
    operation: Mapped[str] = mapped_column(Text, nullable=False)
    shop_pk: Mapped[int] = mapped_column(BigInteger, nullable=False)
    device_serial: Mapped[str | None] = mapped_column(Text)
    resources: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    input: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    input_hash: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="queued")
    execution_session_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_execution_sessions.id", ondelete="RESTRICT"))
    owner_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    control_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    write_intent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    permits: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DailyResourceLease(Base):
    __tablename__ = "daily_resource_leases"
    __table_args__ = (CheckConstraint("state IN ('idle','leased','quarantined')", name="daily_resource_state_check"), {"schema": "publishing"})
    resource_key: Mapped[str] = mapped_column(Text, primary_key=True)
    action_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_actions.id", ondelete="RESTRICT"))
    execution_session_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_execution_sessions.id", ondelete="RESTRICT"))
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    state: Mapped[str] = mapped_column(Text, nullable=False, default="idle")
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DailyHold(Base):
    __tablename__ = "daily_holds"
    __table_args__ = (
        Index("uq_daily_active_hold", "kind", "scope_type", "scope_key", unique=True, postgresql_where=text("status <> 'resolved'")),
        {"schema": "publishing"},
    )
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_batches.id", ondelete="RESTRICT"))
    source_action_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_actions.id", ondelete="RESTRICT"))
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    scope_type: Mapped[str] = mapped_column(Text, nullable=False)
    scope_key: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="awaiting_human")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    recheck_action_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_actions.id", ondelete="RESTRICT"))
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    acknowledged_by: Mapped[str | None] = mapped_column(Text)
    requested_by: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[str | None] = mapped_column(Text)
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DailyEvent(Base):
    __tablename__ = "daily_events"
    __table_args__ = (
        UniqueConstraint("action_id", "sequence", name="uq_daily_event_sequence"),
        UniqueConstraint("event_key", name="uq_daily_event_key"),
        {"schema": "publishing"},
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_batches.id", ondelete="RESTRICT"))
    action_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_actions.id", ondelete="RESTRICT"))
    incident_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_holds.id", ondelete="RESTRICT"))
    event_key: Mapped[str] = mapped_column(Text, nullable=False)
    sequence: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    notification_state: Mapped[str] = mapped_column(Text, nullable=False, default="none")
    notification_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class DailyEventOutbox(Base):
    """Audit events queued without the ordered stream lock.

    A business transaction appends here with a plain insert, so it never holds
    ``daily:event-stream`` until commit. ``drain_events`` assigns
    ``daily_events`` identities in a short serialized transaction, keeping the
    reader contract (id order == commit order) while claims run concurrently.
    """

    __tablename__ = "daily_event_outbox"
    __table_args__ = (
        UniqueConstraint("event_key", name="uq_daily_event_outbox_key"),
        Index("ix_daily_event_outbox_pending", "id", postgresql_where=text("published_at IS NULL")),
        {"schema": "publishing"},
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_batches.id", ondelete="RESTRICT"))
    action_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_actions.id", ondelete="RESTRICT"))
    incident_id: Mapped[UUID | None] = mapped_column(ForeignKey("publishing.daily_holds.id", ondelete="RESTRICT"))
    event_key: Mapped[str] = mapped_column(Text, nullable=False)
    sequence: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    notification_state: Mapped[str] = mapped_column(Text, nullable=False, default="none")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DailyCommand(Base):
    __tablename__ = "daily_commands"
    __table_args__ = (UniqueConstraint("actor", "operation", "request_id", name="uq_daily_command_request"), {"schema": "publishing"})
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    operation: Mapped[str] = mapped_column(Text, nullable=False)
    request_id: Mapped[str] = mapped_column(Text, nullable=False)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)
    response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class DailyRecoveryRound(Base):
    __tablename__ = "daily_recovery_rounds"
    __table_args__ = (
        UniqueConstraint("batch_id", "device_serial", "round_no", name="uq_daily_recovery_round"),
        CheckConstraint("round_no BETWEEN 1 AND 3", name="daily_recovery_round_check"),
        {"schema": "publishing"},
    )
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("publishing.daily_batches.id", ondelete="RESTRICT"), nullable=False)
    device_serial: Mapped[str] = mapped_column(Text, nullable=False)
    round_no: Mapped[int] = mapped_column(Integer, nullable=False)
    video_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class DailyNotification(Base):
    __tablename__ = "daily_notifications"
    __table_args__ = (UniqueConstraint("dedupe_key", name="uq_daily_notification_dedupe"), {"schema": "publishing"})
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    event_id: Mapped[int] = mapped_column(ForeignKey("publishing.daily_events.id", ondelete="RESTRICT"), nullable=False)
    incident_id: Mapped[UUID] = mapped_column(ForeignKey("publishing.daily_holds.id", ondelete="RESTRICT"), nullable=False)
    channel_id: Mapped[str] = mapped_column(Text, nullable=False)
    config_version: Mapped[str] = mapped_column(Text, nullable=False)
    dedupe_key: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_owner: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


DAILY_TABLES = tuple(cls.__table__ for cls in (
    DailyBatch, DailyStorePlan, DailyVideoTask, DailyExecutorGrant,
    DailyDeviceBinding, DailyExecutionSession, DailyAction, DailyResourceLease, DailyHold,
    DailyEvent, DailyCommand, DailyRecoveryRound, DailyNotification,
))
