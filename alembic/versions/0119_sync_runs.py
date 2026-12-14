"""Durable single-flight execution requests for shop sync."""

from alembic import op

revision = "0119_sync_runs"
down_revision = "0118_bi_business_daily"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE integration.sync_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            job_name text NOT NULL,
            source text NOT NULL,
            targets text[] NOT NULL,
            status text NOT NULL DEFAULT 'queued',
            queued_at timestamptz NOT NULL DEFAULT now(),
            started_at timestamptz,
            finished_at timestamptz,
            successes integer NOT NULL DEFAULT 0,
            failures integer NOT NULL DEFAULT 0
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX sync_runs_active ON integration.sync_runs(job_name)
        WHERE status IN ('queued', 'running', 'needs_review')
    """)


def downgrade() -> None:
    raise NotImplementedError("Preserve execution history on application rollback")
