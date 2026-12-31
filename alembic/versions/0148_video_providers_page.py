"""Authorize the video provider management page for administrators."""

from __future__ import annotations

from alembic import op

revision = "0148_video_providers_page"
down_revision = "0147_outfit_video_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO security.permissions(code,kind,name)
        VALUES ('page:video-providers','page','供应商管理') ON CONFLICT DO NOTHING
    """)
    op.execute("""
        INSERT INTO security.role_permissions(role_code,permission_code)
        SELECT code,'page:video-providers' FROM security.roles WHERE code = 'admin'
        ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    op.execute("DELETE FROM security.role_permissions WHERE permission_code='page:video-providers'")
    op.execute("DELETE FROM security.permissions WHERE code='page:video-providers'")
