"""Add optional WebVTT captions to media assets and generated artifacts."""

from __future__ import annotations

from alembic import op

revision = "0132_media_captions"
down_revision = "0131_agent_auto_control"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE media.media_assets
            ADD COLUMN caption_object_key TEXT,
            ADD COLUMN caption_language TEXT
    """)
    op.execute("""
        ALTER TABLE runninghub.artifacts
            ADD COLUMN caption_object_key TEXT,
            ADD COLUMN caption_language TEXT
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE media.media_assets
            DROP COLUMN caption_object_key,
            DROP COLUMN caption_language
    """)
    op.execute("""
        ALTER TABLE runninghub.artifacts
            DROP COLUMN caption_object_key,
            DROP COLUMN caption_language
    """)
