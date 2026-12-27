from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import mapped_column

from tts_erp_v2.db.base import Base


class DeviceAgentCredential(Base):
    __tablename__ = "device_agent_credentials"
    __table_args__ = (
        sa.Index(
            "uq_agent_live_credential",
            "agent_id",
            unique=True,
            postgresql_where=sa.text("revoked_at IS NULL"),
        ),
        {"schema": "publishing"},
    )
    id = mapped_column(
        sa.Uuid(),
        nullable=False,
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    agent_id = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    token_hash = mapped_column(sa.Text(), nullable=False, unique=True)
    issued_at = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )
    expires_at = mapped_column(sa.DateTime(timezone=True), nullable=False)
    revoked_at = mapped_column(sa.DateTime(timezone=True), nullable=True)
    rotation_request_id = mapped_column(sa.Uuid(), nullable=True)


class DeviceAgentRequest(Base):
    __tablename__ = "device_agent_requests"
    __table_args__ = ({"schema": "publishing"},)
    agent_id = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
        nullable=False,
        primary_key=True,
    )
    operation = mapped_column(sa.Text(), nullable=False, primary_key=True)
    request_id = mapped_column(sa.Uuid(), nullable=False, primary_key=True)
    body_hash = mapped_column(sa.Text(), nullable=False)
    reply_json = mapped_column(JSONB(), nullable=False)
    created_at = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class DeviceAdminRequest(Base):
    __tablename__ = "device_admin_requests"
    __table_args__ = ({"schema": "publishing"},)
    actor = mapped_column(sa.Text(), nullable=False, primary_key=True)
    operation = mapped_column(sa.Text(), nullable=False, primary_key=True)
    request_id = mapped_column(sa.Uuid(), nullable=False, primary_key=True)
    body_hash = mapped_column(sa.Text(), nullable=False)
    reply_json = mapped_column(JSONB(), nullable=False)
    created_at = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class DeviceRoute(Base):
    __tablename__ = "device_routes"
    __table_args__ = (
        sa.CheckConstraint(
            "state in ('active','conflict','blocked','legacy')",
            name="ck_device_routes_state",
        ),
        sa.CheckConstraint("generation>0", name="ck_device_routes_generation"),
        {"schema": "publishing"},
    )
    device_serial = mapped_column(sa.Text(), nullable=False, primary_key=True)
    agent_id = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    # Historical publishing metadata only. Ownership follows the physical
    # device and its enrolled host, including phones with no publishing setup.
    shop_pk = mapped_column(
        sa.BigInteger(),
        sa.ForeignKey("commerce.shops.id", ondelete="RESTRICT"),
        nullable=True,
    )
    binding_version = mapped_column(sa.BigInteger(), nullable=True)
    generation = mapped_column(sa.BigInteger(), nullable=False)
    state = mapped_column(sa.Text(), nullable=False)
    changed_by = mapped_column(sa.Text(), nullable=False)
    updated_at = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class DeviceAgentPolicy(Base):
    __tablename__ = "device_agent_policies"
    __table_args__ = (
        sa.CheckConstraint(
            "assignment_version>=0 and target_version>=applied_version and applied_version>=0",
            name="ck_device_agent_policies_versions",
        ),
        {"schema": "publishing"},
    )
    agent_id = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
        nullable=False,
        primary_key=True,
    )
    source_key = mapped_column(sa.Text(), nullable=True)
    assignment_version = mapped_column(
        sa.BigInteger(), nullable=False, server_default=sa.text("0")
    )
    target_version = mapped_column(
        sa.BigInteger(), nullable=False, server_default=sa.text("0")
    )
    applied_version = mapped_column(
        sa.BigInteger(), nullable=False, server_default=sa.text("0")
    )
    last_ack_at = mapped_column(sa.DateTime(timezone=True), nullable=True)
    last_result = mapped_column(sa.Text(), nullable=True)
    reason_code = mapped_column(sa.Text(), nullable=True)
    is_available = mapped_column(
        sa.Boolean(), nullable=False, server_default=sa.text("false")
    )


class DeviceAgentRevision(Base):
    __tablename__ = "device_agent_revisions"
    __table_args__ = (
        sa.CheckConstraint("version>0", name="ck_device_agent_revisions_version"),
        {"schema": "publishing"},
    )
    agent_id = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
        nullable=False,
        primary_key=True,
    )
    version = mapped_column(sa.BigInteger(), nullable=False, primary_key=True)
    source_key = mapped_column(sa.Text(), nullable=False)
    source_version = mapped_column(sa.BigInteger(), nullable=False)
    assignment_version = mapped_column(sa.BigInteger(), nullable=False)
    payload = mapped_column(JSONB(), nullable=False)
    created_at = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class DeviceAgentAck(Base):
    __tablename__ = "device_agent_acks"
    __table_args__ = ({"schema": "publishing"},)
    agent_id = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
        nullable=False,
        primary_key=True,
    )
    request_id = mapped_column(sa.Uuid(), nullable=False, primary_key=True)
    target_version = mapped_column(sa.BigInteger(), nullable=False)
    applied_version = mapped_column(sa.BigInteger(), nullable=False)
    result = mapped_column(sa.Text(), nullable=False)
    reason_code = mapped_column(sa.Text(), nullable=True)
    received_at = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class DeviceAgentTicket(Base):
    __tablename__ = "device_agent_tickets"
    __table_args__ = ({"schema": "publishing"},)
    ticket_hash = mapped_column(sa.Text(), nullable=False, primary_key=True)
    sid = mapped_column(sa.Uuid(), nullable=False)
    generation = mapped_column(sa.BigInteger(), nullable=False)
    agent_id = mapped_column(
        sa.Uuid(),
        sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    route_generation = mapped_column(sa.BigInteger(), nullable=False)
    channel_id = mapped_column(sa.Uuid(), nullable=False)
    actor = mapped_column(sa.Text(), nullable=False)
    expires_at = mapped_column(sa.DateTime(timezone=True), nullable=False)
    consumed_at = mapped_column(sa.DateTime(timezone=True), nullable=True)


class DeviceAgentEvent(Base):
    __tablename__ = "device_agent_events"
    __table_args__ = ({"schema": "publishing"},)
    id = mapped_column(sa.BigInteger(), nullable=False, primary_key=True)
    event_type = mapped_column(sa.Text(), nullable=False)
    target = mapped_column(sa.Text(), nullable=False)
    actor = mapped_column(sa.Text(), nullable=False)
    created_at = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )
    reason_code = mapped_column(sa.Text(), nullable=True)
    request_id = mapped_column(sa.Uuid(), nullable=True)
    sid = mapped_column(sa.Uuid(), nullable=True)
