"""Store current advertising campaign observations independently of daily costs."""

from __future__ import annotations

from alembic import op

revision = "0078_ad_campaign_status"
down_revision = "0077_shop_alias"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE plugin.ad_campaigns (
            seller_id text NOT NULL,
            advertiser_id text NOT NULL,
            campaign_id text NOT NULL,
            campaign_name text,
            raw_primary_status text,
            raw_status text,
            raw_opt_status text,
            raw_data jsonb NOT NULL,
            observed_at timestamptz NOT NULL,
            received_at timestamptz NOT NULL,
            source_endpoint text NOT NULL,
            snapshot_id text NOT NULL,
            PRIMARY KEY (seller_id, advertiser_id, campaign_id)
        )
    """)
    # 0018's inline CHECK retained its generated name after the schema move;
    # 0048 added a second named CHECK without removing that original constraint.
    op.execute(
        "ALTER TABLE plugin.ad_raw_log DROP CONSTRAINT IF EXISTS ad_raw_log_kind_check"
    )
    op.execute("ALTER TABLE plugin.ad_raw_log DROP CONSTRAINT ck_ad_raw_log_kind")
    # The new allowed set contains every value accepted by the validated old
    # constraint. Avoid scanning the raw-log table while holding the DDL lock;
    # PostgreSQL still checks every subsequent INSERT/UPDATE with NOT VALID.
    op.execute("""
        ALTER TABLE plugin.ad_raw_log ADD CONSTRAINT ck_ad_raw_log_kind
        CHECK (kind IN ('daily', 'today', 'campaignSnapshot')) NOT VALID
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Campaign observations are source facts; use a forward migration to preserve them"
    )
