from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import mapped_column

from tts_erp_v2.db.base import Base


class DeviceAgent(Base):
    __tablename__ = "device_agents"
    __table_args__ = (
        sa.CheckConstraint(
            "status in ('active','revoked')", name="ck_device_agents_status"
        ),
        sa.CheckConstraint(
            "epoch>=0 and last_seq>=0 and channel_epoch>=0",
            name="ck_device_agents_sequence",
        ),
        sa.CheckConstraint(
            "scan_state in ('ok','error')", name="ck_device_agents_scan"
        ),
        {"schema": "publishing"},
    )
    id = mapped_column(
        sa.Uuid(),
        nullable=False,
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    installation_id = mapped_column(sa.Uuid(), nullable=False, unique=True)
    display_name = mapped_column(sa.Text(), nullable=False)
    os = mapped_column(sa.Text(), nullable=False)
    agent_version = mapped_column(sa.Text(), nullable=False)
    status = mapped_column(
        sa.Text(), nullable=False, server_default=sa.text("'active'")
    )
    epoch = mapped_column(sa.BigInteger(), nullable=False, server_default=sa.text("0"))
    last_seq = mapped_column(
        sa.BigInteger(), nullable=False, server_default=sa.text("0")
    )
    last_body_hash = mapped_column(sa.Text(), nullable=True)
    last_reply_json = mapped_column(JSONB(), nullable=True)
    last_heartbeat_at = mapped_column(sa.DateTime(timezone=True), nullable=True)
    scan_state = mapped_column(sa.Text(), nullable=True)
    last_success_at = mapped_column(sa.DateTime(timezone=True), nullable=True)
    local_remote_allowed = mapped_column(
        sa.Boolean(), nullable=False, server_default=sa.text("false")
    )
    channel_id = mapped_column(sa.Uuid(), nullable=True)
    channel_epoch = mapped_column(sa.BigInteger(), nullable=True)
    channel_seen_at = mapped_column(sa.DateTime(timezone=True), nullable=True)
    created_at = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )
    revoked_at = mapped_column(sa.DateTime(timezone=True), nullable=True)


class DeviceAgentShop(Base):
    __tablename__ = "device_agent_shops"
    __table_args__ = ({"schema": "publishing"},)
    agent_id = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
        nullable=False,
        primary_key=True,
    )
    shop_pk = mapped_column(
        sa.BigInteger(),
        sa.ForeignKey("commerce.shops.id", ondelete="RESTRICT"),
        nullable=False,
        primary_key=True,
    )


class DeviceAgentObservation(Base):
    __tablename__ = "device_agent_observations"
    __table_args__ = (
        sa.CheckConstraint(
            "adb_state in ('device','offline','unauthorized','unknown')",
            name="ck_device_agent_observations_state",
        ),
        sa.CheckConstraint(
            "epoch>=0 and seq>=0", name="ck_device_agent_observations_sequence"
        ),
        sa.Index("ix_device_agent_observations_device_serial", "device_serial"),
        sa.Index("ix_device_agent_observations_observed_at", "observed_at"),
        {"schema": "publishing"},
    )
    agent_id = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
        nullable=False,
        primary_key=True,
    )
    device_serial = mapped_column(sa.Text(), nullable=False, primary_key=True)
    adb_state = mapped_column(sa.Text(), nullable=False)
    present = mapped_column(sa.Boolean(), nullable=False)
    remote_allowed = mapped_column(sa.Boolean(), nullable=False)
    observed_at = mapped_column(sa.DateTime(timezone=True), nullable=False)
    epoch = mapped_column(sa.BigInteger(), nullable=False)
    seq = mapped_column(sa.BigInteger(), nullable=False)


class DeviceAgentEnrollment(Base):
    __tablename__ = "device_agent_enrollments"
    __table_args__ = ({"schema": "publishing"},)
    id = mapped_column(
        sa.Uuid(),
        nullable=False,
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    request_id = mapped_column(sa.Uuid(), nullable=False, unique=True)
    code_hash = mapped_column(sa.Text(), nullable=False, unique=True)
    shop_pks = mapped_column(JSONB(), nullable=False)
    display_name = mapped_column(sa.Text(), nullable=False)
    expires_at = mapped_column(sa.DateTime(timezone=True), nullable=False)
    created_by = mapped_column(sa.Text(), nullable=False)
    consumed_at = mapped_column(sa.DateTime(timezone=True), nullable=True)
    agent_id = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
        nullable=True,
    )
    installation_id = mapped_column(sa.Uuid(), nullable=True)
    redeem_request_id = mapped_column(sa.Uuid(), nullable=True)
    redeem_hash = mapped_column(sa.Text(), nullable=True)
