"""Retire legacy config.enum_map table after verified backup."""

from __future__ import annotations

from alembic import op

revision = "0134_drop_enum_map"
down_revision = "0133_media_captions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The shared destructive guard runs in alembic/env.py.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE IF EXISTS config.enum_map")


def downgrade() -> None:
    raise RuntimeError("config.enum_map requires an explicit backup restore")
