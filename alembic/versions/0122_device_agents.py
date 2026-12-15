"""Device agent storage."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0122_device_agents"
down_revision = "0121_after_sales_events"


def upgrade() -> None:
    op.create_table(
        "device_agents",
        sa.Column(
            "id",
            sa.Uuid(),
            nullable=False,
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("installation_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("os", sa.Text(), nullable=False),
        sa.Column("agent_version", sa.Text(), nullable=False),
        sa.Column(
            "status", sa.Text(), nullable=False, server_default=sa.text("'active'")
        ),
        sa.Column(
            "epoch", sa.BigInteger(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "last_seq", sa.BigInteger(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("last_body_hash", sa.Text(), nullable=True),
        sa.Column("last_reply_json", JSONB(), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scan_state", sa.Text(), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "local_remote_allowed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("channel_id", sa.Uuid(), nullable=True),
        sa.Column("channel_epoch", sa.BigInteger(), nullable=True),
        sa.Column("channel_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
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
        schema="publishing",
    )
    op.create_table(
        "device_agent_shops",
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
            nullable=False,
            primary_key=True,
        ),
        sa.Column(
            "shop_pk",
            sa.BigInteger(),
            sa.ForeignKey("commerce.shops.id", ondelete="RESTRICT"),
            nullable=False,
            primary_key=True,
        ),
        schema="publishing",
    )
    op.create_table(
        "device_agent_observations",
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
            nullable=False,
            primary_key=True,
        ),
        sa.Column("device_serial", sa.Text(), nullable=False, primary_key=True),
        sa.Column("adb_state", sa.Text(), nullable=False),
        sa.Column("present", sa.Boolean(), nullable=False),
        sa.Column("remote_allowed", sa.Boolean(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("epoch", sa.BigInteger(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "adb_state in ('device','offline','unauthorized','unknown')",
            name="ck_device_agent_observations_state",
        ),
        sa.CheckConstraint(
            "epoch>=0 and seq>=0", name="ck_device_agent_observations_sequence"
        ),
        schema="publishing",
    )
    op.create_index(
        "ix_device_agent_observations_device_serial",
        "device_agent_observations",
        ["device_serial"],
        schema="publishing",
    )
    op.create_index(
        "ix_device_agent_observations_observed_at",
        "device_agent_observations",
        ["observed_at"],
        schema="publishing",
    )
    op.create_table(
        "device_agent_enrollments",
        sa.Column(
            "id",
            sa.Uuid(),
            nullable=False,
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("request_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("code_hash", sa.Text(), nullable=False, unique=True),
        sa.Column("shop_pks", JSONB(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("installation_id", sa.Uuid(), nullable=True),
        sa.Column("redeem_request_id", sa.Uuid(), nullable=True),
        sa.Column("redeem_hash", sa.Text(), nullable=True),
        schema="publishing",
    )


def downgrade() -> None:
    op.drop_table("device_agent_enrollments", schema="publishing")
    op.drop_table("device_agent_observations", schema="publishing")
    op.drop_table("device_agent_shops", schema="publishing")
    op.drop_table("device_agents", schema="publishing")
