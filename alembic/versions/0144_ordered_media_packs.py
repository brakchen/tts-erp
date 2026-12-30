"""Persist the ordered clips in each shared media pack."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0144_ordered_media_packs"
down_revision = "0143_video_qc"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "media_pack_videos",
        sa.Column("position", sa.Integer(), nullable=True),
        schema="media",
    )
    op.execute("""
        WITH ordered AS (
            SELECT pack_id, asset_id,
                   row_number() OVER (
                       PARTITION BY pack_id ORDER BY created_at, asset_id
                   ) AS position
            FROM media.media_pack_videos
        )
        UPDATE media.media_pack_videos AS member
        SET position = ordered.position
        FROM ordered
        WHERE member.pack_id = ordered.pack_id
          AND member.asset_id = ordered.asset_id
    """)
    op.alter_column("media_pack_videos", "position", nullable=False, schema="media")
    op.create_check_constraint(
        "ck_media_pack_videos_position_positive",
        "media_pack_videos",
        "position > 0",
        schema="media",
    )
    op.create_unique_constraint(
        "uq_media_pack_videos_pack_position",
        "media_pack_videos",
        ["pack_id", "position"],
        schema="media",
    )


def downgrade() -> None:
    raise NotImplementedError("Restore a database snapshot to revert media pack ordering")
