"""Seed the business-intelligence cockpit page permission."""
from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0098_bi_cockpit_page"
down_revision = "0097_daily_device_control_lease"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(text(
        "INSERT INTO security.permissions(code, kind, name)"
        " VALUES ('page:bi-cockpit','page','经营驾驶舱') ON CONFLICT DO NOTHING"
    ))
    op.execute(text(
        "INSERT INTO security.role_permissions(role_code, permission_code)"
        " SELECT code, 'page:bi-cockpit' FROM security.roles"
        " WHERE code IN ('admin','operator','viewer') ON CONFLICT DO NOTHING"
    ))


def downgrade() -> None:
    op.execute(text(
        "DELETE FROM security.role_permissions"
        " WHERE permission_code = 'page:bi-cockpit'"
    ))
    op.execute(text(
        "DELETE FROM security.permissions WHERE code = 'page:bi-cockpit'"
    ))
