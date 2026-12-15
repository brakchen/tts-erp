"""Seed the alibaba-refunds management page permission."""
from __future__ import annotations

from alembic import op

revision = "0122_alibaba_refunds"
down_revision = "0121_after_sales_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO security.permissions(code, kind, name)"
        " VALUES ('page:alibaba-refunds','page','1688 退款核对（全部采购账号）') ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO security.role_permissions(role_code, permission_code)"
        " SELECT code, 'page:alibaba-refunds' FROM security.roles"
        " WHERE code = 'admin' ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM security.role_permissions"
        " WHERE permission_code = 'page:alibaba-refunds'"
    )
    op.execute(
        "DELETE FROM security.permissions WHERE code = 'page:alibaba-refunds'"
    )
