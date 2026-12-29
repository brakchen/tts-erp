"""Link video works to their verified Google Drive file IDs."""

from __future__ import annotations

from alembic import op

revision = "0142_video_search_drive_file_id"
down_revision = "0141_video_search_page"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE video_search.videos
        ADD COLUMN drive_file_id TEXT
        CHECK (drive_file_id IS NULL OR drive_file_id ~ '^[A-Za-z0-9_-]{10,100}$')
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE video_search.videos DROP COLUMN drive_file_id")
