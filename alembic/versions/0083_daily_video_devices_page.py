"""Seed the daily-video device-binding management page permission."""
from __future__ import annotations

from sqlalchemy import text
from alembic import op

revision = "0083_daily_video_devices_page"
down_revision = "0082_daily_device_bindings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(text(
        "INSERT INTO security.permissions(code, kind, name)"
        " VALUES ('page:daily-video-devices','page','设备绑定') ON CONFLICT DO NOTHING"
    ))
    op.execute(text(
        "INSERT INTO security.role_permissions(role_code, permission_code)"
        " SELECT code, 'page:daily-video-devices' FROM security.roles"
        " WHERE code = 'admin' ON CONFLICT DO NOTHING"
    ))


def downgrade() -> None:
    op.execute(text(
        "DELETE FROM security.role_permissions"
        " WHERE permission_code = 'page:daily-video-devices'"
    ))
    op.execute(text(
        "DELETE FROM security.permissions WHERE code = 'page:daily-video-devices'"
    ))
