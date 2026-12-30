"""Allow descriptive names for reusable RunningHub clip templates."""

from __future__ import annotations

from alembic import op

revision = "0145_runninghub_template_names"
down_revision = "0144_ordered_media_packs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("templates_name_check", "templates", schema="runninghub")


def downgrade() -> None:
    raise NotImplementedError("Restore a database snapshot to revert RunningHub template names")
