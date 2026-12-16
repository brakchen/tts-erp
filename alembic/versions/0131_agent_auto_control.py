"""Publish remote control for the original unmodified built-in profile."""

from sqlalchemy import text

from alembic import op

revision = "0131_agent_auto_control"
down_revision = "0130_agent_default"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Keep the former profile readable by older servers during rollback.
    # Explicit assignments and edited templates remain on their original key.
    op.get_bind().execute(
        text("""
        WITH profile AS (
            INSERT INTO config.runtime_config_items
                (config_key, display_name, json_schema, draft_payload, draft_version, published_version)
            SELECT 'device.agent.v1.auto_control', '安卓设备助手自动远控', json_schema,
                   jsonb_build_object('presenceSeconds', 30, 'pollSeconds', 60, 'remoteAllowed', true), 1, 1
            FROM config.runtime_config_items WHERE config_key = 'device.agent.v1.auto_default'
            RETURNING config_key, draft_payload
        ), published AS (
            INSERT INTO config.runtime_config_revisions (config_key, version, payload, created_by)
            SELECT config_key, 1, draft_payload, 'system:agent-auto-control' FROM profile
            RETURNING config_key
        )
        UPDATE publishing.device_agent_policies AS p
        SET source_key = published.config_key, assignment_version = p.assignment_version + 1,
            is_available = false
        FROM published, config.runtime_config_items AS i, publishing.device_agents AS a
        WHERE p.agent_id = a.id AND a.status = 'active'
          AND p.source_key = i.config_key AND i.config_key = 'device.agent.v1.auto_default'
          AND i.published_version = 1 AND i.draft_version = 1 AND i.retired_at IS NULL
          AND p.assignment_version = 1
    """)
    )


def downgrade() -> None:
    # Retain immutable revisions and live acknowledgements.
    pass
