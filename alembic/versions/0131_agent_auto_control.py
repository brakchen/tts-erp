"""Publish remote control for the original unmodified built-in profile."""

from sqlalchemy import text

from alembic import op

revision = "0131_agent_auto_control"
down_revision = "0130_agent_default"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Do not overwrite a user publication, a modified draft or a custom profile.
    op.get_bind().execute(
        text("""
        WITH published AS (
            UPDATE config.runtime_config_items AS i
            SET published_version = 2, draft_version = 2,
                draft_payload = jsonb_set(i.draft_payload, '{remoteAllowed}', 'true'::jsonb)
            FROM config.runtime_config_revisions AS r
            WHERE i.config_key = 'device.agent.v1.auto_default'
              AND i.published_version = 1 AND i.draft_version = 1 AND i.retired_at IS NULL
              AND r.config_key = i.config_key AND r.version = 1
              AND r.created_by = 'system:agent-default' AND i.draft_payload = r.payload
            RETURNING i.config_key, i.draft_payload
        ), revision AS (
            INSERT INTO config.runtime_config_revisions (config_key, version, payload, created_by)
            SELECT config_key, 2, draft_payload, 'system:agent-auto-control' FROM published
            RETURNING config_key
        )
        UPDATE publishing.device_agent_policies SET is_available = false
        WHERE source_key IN (SELECT config_key FROM revision)
    """)
    )


def downgrade() -> None:
    # Retain immutable revisions and live acknowledgements.
    pass
