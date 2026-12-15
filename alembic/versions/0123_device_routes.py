"""Device agent storage."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0123_device_routes"
down_revision = "0122_device_agents"


def upgrade() -> None:
    op.create_table(
        "device_agent_credentials",
        sa.Column(
            "id",
            sa.Uuid(),
            nullable=False,
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.Text(), nullable=False, unique=True),
        sa.Column(
            "issued_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rotation_request_id", sa.Uuid(), nullable=True),
        schema="publishing",
    )
    op.create_table(
        "device_agent_requests",
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
            nullable=False,
            primary_key=True,
        ),
        sa.Column("operation", sa.Text(), nullable=False, primary_key=True),
        sa.Column("request_id", sa.Uuid(), nullable=False, primary_key=True),
        sa.Column("body_hash", sa.Text(), nullable=False),
        sa.Column("reply_json", JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        schema="publishing",
    )
    op.create_table(
        "device_admin_requests",
        sa.Column("actor", sa.Text(), nullable=False, primary_key=True),
        sa.Column("operation", sa.Text(), nullable=False, primary_key=True),
        sa.Column("request_id", sa.Uuid(), nullable=False, primary_key=True),
        sa.Column("body_hash", sa.Text(), nullable=False),
        sa.Column("reply_json", JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        schema="publishing",
    )
    op.create_table(
        "device_routes",
        sa.Column("device_serial", sa.Text(), nullable=False, primary_key=True),
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "shop_pk",
            sa.BigInteger(),
            sa.ForeignKey("commerce.shops.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("binding_version", sa.BigInteger(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "state in ('active','conflict','blocked','legacy')",
            name="ck_device_routes_state",
        ),
        sa.CheckConstraint("generation>0", name="ck_device_routes_generation"),
        schema="publishing",
    )
    op.create_table(
        "device_agent_policies",
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
            nullable=False,
            primary_key=True,
        ),
        sa.Column("source_key", sa.Text(), nullable=True),
        sa.Column(
            "assignment_version",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "target_version",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "applied_version",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("last_ack_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_result", sa.Text(), nullable=True),
        sa.Column("reason_code", sa.Text(), nullable=True),
        sa.Column(
            "is_available",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.CheckConstraint(
            "assignment_version>=0 and target_version>=applied_version and applied_version>=0",
            name="ck_device_agent_policies_versions",
        ),
        schema="publishing",
    )
    op.create_table(
        "device_agent_revisions",
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
            nullable=False,
            primary_key=True,
        ),
        sa.Column("version", sa.BigInteger(), nullable=False, primary_key=True),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("source_version", sa.BigInteger(), nullable=False),
        sa.Column("assignment_version", sa.BigInteger(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("version>0", name="ck_device_agent_revisions_version"),
        schema="publishing",
    )
    op.create_table(
        "device_agent_acks",
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
            nullable=False,
            primary_key=True,
        ),
        sa.Column("request_id", sa.Uuid(), nullable=False, primary_key=True),
        sa.Column("target_version", sa.BigInteger(), nullable=False),
        sa.Column("applied_version", sa.BigInteger(), nullable=False),
        sa.Column("result", sa.Text(), nullable=False),
        sa.Column("reason_code", sa.Text(), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        schema="publishing",
    )
    op.create_table(
        "device_agent_tickets",
        sa.Column("ticket_hash", sa.Text(), nullable=False, primary_key=True),
        sa.Column("sid", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("publishing.device_agents.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("route_generation", sa.BigInteger(), nullable=False),
        sa.Column("channel_id", sa.Uuid(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        schema="publishing",
    )
    op.create_table(
        "device_agent_events",
        sa.Column("id", sa.BigInteger(), nullable=False, primary_key=True),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("target", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("reason_code", sa.Text(), nullable=True),
        sa.Column("request_id", sa.Uuid(), nullable=True),
        sa.Column("sid", sa.Uuid(), nullable=True),
        schema="publishing",
    )

    op.create_index(
        "uq_agent_live_credential",
        "device_agent_credentials",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
        schema="publishing",
    )
    for name, kind in (
        ("agent_id", sa.Uuid()),
        ("agent_epoch", sa.BigInteger()),
        ("route_generation", sa.BigInteger()),
        ("channel_id", sa.Uuid()),
    ):
        op.add_column(
            "daily_device_control_leases",
            sa.Column(name, kind, nullable=True),
            schema="publishing",
        )


def downgrade() -> None:
    for name in ("agent_id", "agent_epoch", "route_generation", "channel_id"):
        op.drop_column("daily_device_control_leases", name, schema="publishing")
    op.drop_table("device_agent_events", schema="publishing")
    op.drop_table("device_agent_tickets", schema="publishing")
    op.drop_table("device_agent_acks", schema="publishing")
    op.drop_table("device_agent_revisions", schema="publishing")
    op.drop_table("device_agent_policies", schema="publishing")
    op.drop_table("device_routes", schema="publishing")
    op.drop_table("device_admin_requests", schema="publishing")
    op.drop_table("device_agent_requests", schema="publishing")
    op.drop_table("device_agent_credentials", schema="publishing")
