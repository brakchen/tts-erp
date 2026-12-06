"""daily_device_control_leases：浏览器远程操控的单设备人工租约。

自动发布仍使用 daily_resource_leases + 设备槽 advisory lock；本表只记录
人工操控会话，带 TTL、generation 和强抢来源，供心跳、抢占和桥接关闭旧连接
使用。它不参与 daily_actions 的状态机。
"""
from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0096_daily_device_control_lease"
down_revision = "0095_daily_publication_by_hash"
branch_labels = None
depends_on = None

DDL = r"""
CREATE TABLE IF NOT EXISTS publishing.daily_device_control_leases (
    device_serial TEXT PRIMARY KEY,
    session_id UUID NOT NULL,
    holder_actor TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 1,
    acquired_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT clock_timestamp(),
    heartbeat_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT clock_timestamp(),
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    forced_from_session_id UUID,
    forced_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT uq_daily_device_control_session UNIQUE (session_id),
    CONSTRAINT daily_device_control_generation_check CHECK (generation >= 1),
    CONSTRAINT daily_device_control_serial_check CHECK (device_serial ~ '^[A-Za-z0-9]{4,64}$')
);
CREATE INDEX IF NOT EXISTS ix_daily_device_control_expires_at
    ON publishing.daily_device_control_leases (expires_at);
"""


def upgrade() -> None:
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(text(statement))


def downgrade() -> None:
    op.execute(text("DROP INDEX IF EXISTS publishing.ix_daily_device_control_expires_at"))
    op.execute(text("DROP TABLE IF EXISTS publishing.daily_device_control_leases"))
