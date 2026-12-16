"""Publish a dedicated default and assign only previously unconfigured hosts."""

import json

from sqlalchemy import text

from alembic import op

revision = "0130_agent_default"
down_revision = "0129_merge_daily_inventory"
branch_labels = None
depends_on = None

_KEY = "device.agent.v1.auto_default"
_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["presenceSeconds", "pollSeconds", "remoteAllowed"],
    "properties": {
        "presenceSeconds": {"type": "integer", "minimum": 10, "maximum": 30},
        "pollSeconds": {"type": "integer", "minimum": 30, "maximum": 600},
        "remoteAllowed": {"type": "boolean"},
    },
}
_DEFAULT = {"presenceSeconds": 30, "pollSeconds": 60, "remoteAllowed": False}


def upgrade() -> None:
    conn = op.get_bind()
    params = {
        "key": _KEY,
        "schema": json.dumps(_SCHEMA),
        "payload": json.dumps(_DEFAULT),
    }
    # Never implicitly adopt an unrelated operator-created template on collision.
    conn.execute(
        text("""
        INSERT INTO config.runtime_config_items
            (config_key, display_name, json_schema, draft_payload, draft_version, published_version)
        VALUES (:key, '安卓设备助手默认配置', CAST(:schema AS jsonb), CAST(:payload AS jsonb), 1, 1)
    """),
        params,
    )
    conn.execute(
        text("""
        INSERT INTO config.runtime_config_revisions (config_key, version, payload, created_by)
        VALUES (:key, 1, CAST(:payload AS jsonb), 'system:agent-default')
    """),
        params,
    )
    _backfill(conn)


def _backfill(conn) -> None:
    params = {"key": _KEY, "payload": json.dumps(_DEFAULT)}
    conn.execute(
        text("""
        WITH assigned AS (
            INSERT INTO publishing.device_agent_policies AS p
                (agent_id, source_key, assignment_version, target_version, is_available)
            SELECT id, :key, 1, 1, true FROM publishing.device_agents WHERE status = 'active'
            ON CONFLICT (agent_id) DO UPDATE
                SET source_key = EXCLUDED.source_key, assignment_version = p.assignment_version + 1,
                    target_version = 1, is_available = true
                WHERE p.source_key IS NULL AND p.target_version = 0
            RETURNING agent_id, assignment_version
        )
        INSERT INTO publishing.device_agent_revisions
            (agent_id, version, source_key, source_version, assignment_version, payload)
        SELECT agent_id, 1, :key, 1, assignment_version, CAST(:payload AS jsonb) FROM assigned
    """),
        params,
    )


def downgrade() -> None:
    # Published revisions and assignments may already have live acknowledgements.
    pass
