"""Join the independent daily ledger and advertising-status migrations.

Keep both published revision identities so databases on either branch converge.
Alembic merge-point contract: https://alembic.sqlalchemy.org/en/latest/branches.html
"""
from __future__ import annotations

revision = "0079_daily_ads_merge"
down_revision = ("0078_daily_video", "0078_ad_campaign_status")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    # This only separates revision heads; neither ledger nor source facts are removed.
    pass
