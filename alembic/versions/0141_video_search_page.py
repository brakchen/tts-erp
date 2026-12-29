"""Authorize the same-style video search page for operators and administrators."""

from __future__ import annotations

from alembic import op

revision = "0141_video_search_page"
down_revision = "0140_video_search_pgvector"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO security.permissions(code,kind,name)
        VALUES ('page:video-search','page','同款检索') ON CONFLICT DO NOTHING
    """)
    op.execute("""
        INSERT INTO security.role_permissions(role_code,permission_code)
        SELECT code,'page:video-search' FROM security.roles WHERE code IN ('admin','operator')
        ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    op.execute("DELETE FROM security.role_permissions WHERE permission_code='page:video-search'")
    op.execute("DELETE FROM security.permissions WHERE code='page:video-search'")
