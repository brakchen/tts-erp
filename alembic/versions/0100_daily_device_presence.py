"""daily_device_presence：桥接上报的设备在线状态。

每个设备一行，只保留最近一次 ADB 观察；是否在线由 reported_at 的新鲜度判断，
不做历史留存，也不参与每日发布状态机。
"""
from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0100_daily_device_presence"
down_revision = "0099_daily_device_soft_delete"
branch_labels = None
depends_on = None

DDL = r"""
CREATE TABLE IF NOT EXISTS publishing.daily_device_presence (
    device_serial TEXT PRIMARY KEY,
    adb_state TEXT NOT NULL,
    reported_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    CONSTRAINT daily_device_presence_state_check
        CHECK (adb_state IN ('device','offline','unauthorized','unknown')),
    CONSTRAINT daily_device_presence_serial_check
        CHECK (device_serial ~ '^[A-Za-z0-9]{4,64}$')
);
"""

DROP = "DROP TABLE IF EXISTS publishing.daily_device_presence"


def upgrade() -> None:
    op.execute(text(DDL))


def downgrade() -> None:
    op.execute(text(DROP))
