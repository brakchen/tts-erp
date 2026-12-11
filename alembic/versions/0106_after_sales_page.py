"""Seed the after-sales management page permission."""
from __future__ import annotations

from alembic import op

revision = "0106_after_sales_page"
down_revision = "0105_supplier_soft_delete"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO security.permissions(code, kind, name)"
        " VALUES ('page:after-sales','page','售后管理') ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO security.role_permissions(role_code, permission_code)"
        " SELECT code, 'page:after-sales' FROM security.roles"
        " WHERE code IN ('admin','operator','viewer') ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM security.role_permissions"
        " WHERE permission_code = 'page:after-sales'"
    )
    op.execute(
        "DELETE FROM security.permissions WHERE code = 'page:after-sales'"
    )
