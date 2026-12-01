"""Soft-delete support for daily batches: deleted_at + partial root uniqueness."""
from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0086_daily_batch_void"
down_revision = "0085_device_devices_operator"
branch_labels = None
depends_on = None

# Frozen DDL: never import mutable application models in a migration.
# Idempotent guards: production already carries this change (applied ahead of
# the merge while stamped at 0085), so a plain ADD COLUMN/DROP CONSTRAINT fails
# both on prod upgrade and on template rebuilds from a prod-schema dump.
DDL = r"""
ALTER TABLE publishing.daily_batches ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE publishing.daily_batches DROP CONSTRAINT IF EXISTS uq_daily_batch_day;
CREATE UNIQUE INDEX IF NOT EXISTS uq_daily_batch_day ON publishing.daily_batches (workflow_key, business_date) WHERE deleted_at IS NULL
"""


def upgrade() -> None:
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(text(statement))


def downgrade() -> None:
    # Only valid while no batch is voided; voided rows would violate the
    # restored full-table uniqueness if they shared a (workflow_key, date).
    op.execute(text("DROP INDEX publishing.uq_daily_batch_day"))
    op.execute(text(
        "ALTER TABLE publishing.daily_batches"
        " ADD CONSTRAINT uq_daily_batch_day UNIQUE (workflow_key, business_date)"
    ))
    op.execute(text("ALTER TABLE publishing.daily_batches DROP COLUMN deleted_at"))
