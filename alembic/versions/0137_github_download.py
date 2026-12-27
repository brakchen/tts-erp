"""Add Git-only sessions and the administrator download page."""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0137_github_download"
down_revision = "0136_tiktok_purchase_order_links"


def upgrade() -> None:
    op.add_column("user_sessions", sa.Column("is_git", sa.Boolean(), nullable=False,
                                            server_default=sa.false()), schema="security")
    op.execute("""INSERT INTO security.permissions(code, kind, name)
        VALUES ('page:github-download','page','GitHub 下载') ON CONFLICT DO NOTHING""")
    op.execute("""INSERT INTO security.role_permissions(role_code, permission_code)
        SELECT code, 'page:github-download' FROM security.roles WHERE code = 'admin'
        ON CONFLICT DO NOTHING""")


def downgrade() -> None:
    # Keep the discriminator and session history, even on rollback.
    pass
