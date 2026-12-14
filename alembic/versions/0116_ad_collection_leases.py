"""Fence advertising collectors per shop and advertiser."""

from alembic import op

revision = "0116_ad_collection_leases"
down_revision = "0115_ads_t0_hourly_sync"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE plugin.ad_collection_leases (
            seller_id TEXT NOT NULL, advertiser_id TEXT NOT NULL,
            instance_id UUID, plugin_version TEXT,
            lease_generation BIGINT NOT NULL DEFAULT 0,
            acquired_at TIMESTAMPTZ, heartbeat_at TIMESTAMPTZ, expires_at TIMESTAMPTZ,
            enforced BOOLEAN NOT NULL DEFAULT false,
            task_success_at JSONB NOT NULL DEFAULT '{}',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (seller_id, advertiser_id)
        )
    """)
    op.execute("""
        ALTER TABLE plugin.ad_sync_runs
            ADD COLUMN instance_id UUID,
            ADD COLUMN lease_generation BIGINT,
            ADD COLUMN superseded_at TIMESTAMPTZ
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE plugin.ad_sync_runs
            DROP COLUMN superseded_at, DROP COLUMN lease_generation, DROP COLUMN instance_id
    """)
    op.execute("DROP TABLE plugin.ad_collection_leases")
