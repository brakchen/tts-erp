"""Seed the finance page for administrators."""

from __future__ import annotations

from alembic import op

revision = "0122_finance_page"
down_revision = "0121_after_sales_events"


def upgrade() -> None:
    op.execute("""INSERT INTO security.permissions(code, kind, name)
        VALUES ('page:finance','page','财务中心') ON CONFLICT DO NOTHING""")
    op.execute("""INSERT INTO security.role_permissions(role_code, permission_code)
        SELECT code, 'page:finance' FROM security.roles WHERE code = 'admin'
        ON CONFLICT DO NOTHING""")


def downgrade() -> None:
    op.execute(
        "DELETE FROM security.role_permissions WHERE permission_code='page:finance'"
    )
    op.execute("DELETE FROM security.permissions WHERE code='page:finance'")
