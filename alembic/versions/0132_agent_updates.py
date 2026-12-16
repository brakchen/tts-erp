"""Internal signed agent releases and short maintenance reservations."""

from alembic import op

revision = "0132_agent_updates"
down_revision = "0131_agent_auto_control"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE publishing.agent_rollouts (
      generation bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      request_id uuid UNIQUE NOT NULL, actor text NOT NULL,
      version text NOT NULL, digest text NOT NULL, state text NOT NULL,
      created_at timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE TABLE publishing.agent_update_events (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      agent_id uuid NOT NULL REFERENCES publishing.device_agents(id),
      request_id uuid NOT NULL, generation bigint NOT NULL,
      stage text NOT NULL, version text NOT NULL,
      created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      UNIQUE(agent_id,request_id)
    );
    CREATE INDEX agent_updates_latest ON publishing.agent_update_events(agent_id,id DESC);
    CREATE TABLE publishing.agent_maintenance (
      serial text PRIMARY KEY, agent_id uuid NOT NULL REFERENCES publishing.device_agents(id),
      expires_at timestamptz NOT NULL
    )
    """)


def downgrade():
    op.execute(
        "DROP TABLE publishing.agent_maintenance, publishing.agent_update_events, publishing.agent_rollouts"
    )
