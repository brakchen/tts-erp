"""Add nullable execution ownership and append-only human decisions."""

from __future__ import annotations

from alembic import op

revision = "0125_sync_run_recovery"
down_revision = "0124_sync_run_cancellations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE integration.sync_runs
            ADD COLUMN worker_instance text,
            ADD COLUMN claim_id text,
            ADD COLUMN child_pid integer,
            ADD COLUMN heartbeat_at timestamptz,
            ADD COLUMN progress_at timestamptz,
            ADD COLUMN progress text,
            ADD COLUMN replay_of bigint UNIQUE REFERENCES integration.sync_runs(id)
    """)
    op.execute("""
        CREATE TABLE integration.sync_run_reviews (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id bigint NOT NULL REFERENCES integration.sync_runs(id),
            claim_id text,
            action text NOT NULL CHECK (action IN ('review','succeeded','failed','replay')),
            actor text NOT NULL,
            evidence jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            recorded_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (run_id, action)
        )
    """)
    op.execute("""
        CREATE TRIGGER trg_sync_run_reviews_touch BEFORE UPDATE ON integration.sync_run_reviews
        FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at()
    """)
    op.execute("""
        COMMENT ON COLUMN integration.sync_run_reviews.updated_at IS '操作审计记录最近更新时间'
    """)


def downgrade() -> None:
    raise NotImplementedError("Keep execution identity and recovery audits")
