"""Grant the daily-video device-binding page to the readwrite operator role."""
from __future__ import annotations

from sqlalchemy import text
from alembic import op

revision = "0085_device_devices_operator"
down_revision = "0084_alibaba_orders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(text(
        "INSERT INTO security.role_permissions(role_code, permission_code)"
        " SELECT code, 'page:daily-video-devices' FROM security.roles"
        " WHERE code = 'operator' ON CONFLICT DO NOTHING"
    ))


def downgrade() -> None:
    op.execute(text(
        "DELETE FROM security.role_permissions"
        " WHERE role_code = 'operator' AND permission_code = 'page:daily-video-devices'"
    ))
