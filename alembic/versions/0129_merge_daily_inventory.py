"""Join the device-agent and daily inventory migration chains without changing existing revisions."""

from __future__ import annotations

revision = "0129_merge_daily_inventory"
down_revision = ("0128_merge_device_agents", "0128_daily_inventory")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
