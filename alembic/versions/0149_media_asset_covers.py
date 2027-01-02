"""Add cover frame metadata columns to media assets."""

from __future__ import annotations

from alembic import op

revision = "0149_media_asset_covers"
down_revision = "0148_video_providers_page"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE media.media_assets
            ADD COLUMN cover_object_key TEXT,
            ADD COLUMN duration_seconds DOUBLE PRECISION,
            ADD COLUMN width INTEGER,
            ADD COLUMN height INTEGER
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE media.media_assets
            DROP COLUMN cover_object_key,
            DROP COLUMN duration_seconds,
            DROP COLUMN width,
            DROP COLUMN height
    """)
