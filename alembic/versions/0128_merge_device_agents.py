"""Join the device-agent and finance migration chains without changing existing revisions."""

from __future__ import annotations

revision = "0128_merge_device_agents"
down_revision = ("0127_next_fee_rates", "0123_device_routes")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
