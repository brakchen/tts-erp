"""Record an operator cancellation atomically with its queued run."""

from __future__ import annotations

from alembic import op

revision = "0124_sync_run_cancellations"
down_revision = "0123_alibaba_refunds"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE integration.sync_run_cancellations (
            run_id bigint PRIMARY KEY REFERENCES integration.sync_runs(id),
            actor text NOT NULL,
            reason text NOT NULL CHECK (length(btrim(reason)) BETWEEN 1 AND 300),
            cancelled_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    raise NotImplementedError("Retain cancellation audits on application rollback")
