"""Add advertising T+0 snapshot state and collection-run persistence."""

from __future__ import annotations

from alembic import op

revision: str = "0115_ads_t0_hourly_sync"
down_revision: str = "0114_profit_forecast_compare"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE plugin.ad_daily
            ADD COLUMN observed_at TIMESTAMPTZ,
            ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'daily',
            ADD COLUMN snapshot_id TEXT
    """)
    op.execute("""
        ALTER TABLE plugin.ad_daily
            ADD CONSTRAINT ck_ad_daily_source_kind
            CHECK (source_kind IN ('daily', 'today')) NOT VALID
    """)
    op.execute("""
        CREATE TABLE plugin.ad_sync_snapshots (
            seller_id TEXT NOT NULL,
            advertiser_id TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            campaign_id TEXT NOT NULL,
            day DATE NOT NULL,
            last_kind TEXT NOT NULL,
            last_snapshot_id TEXT NOT NULL,
            last_request_id TEXT,
            observed_at TIMESTAMPTZ NOT NULL,
            received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_replay_at TIMESTAMPTZ,
            row_count INTEGER NOT NULL,
            payload_hash TEXT NOT NULL,
            CONSTRAINT pk_ad_sync_snapshots PRIMARY KEY (
                seller_id, advertiser_id, endpoint, campaign_id, day
            ),
            CONSTRAINT ck_ad_sync_snapshots_kind CHECK (last_kind IN ('daily', 'today')),
            CONSTRAINT ck_ad_sync_snapshots_row_count CHECK (row_count >= 0),
            CONSTRAINT ck_ad_sync_snapshots_hash CHECK (payload_hash ~ '^[0-9a-f]{64}$')
        )
    """)
    op.execute("""
        CREATE INDEX ix_ad_sync_snapshots_seller_received
        ON plugin.ad_sync_snapshots (seller_id, received_at DESC)
    """)
    op.execute("""
        CREATE TABLE plugin.ad_sync_runs (
            snapshot_id TEXT PRIMARY KEY,
            seller_id TEXT NOT NULL,
            advertiser_id TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            day DATE NOT NULL,
            started_observed_at TIMESTAMPTZ NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL,
            listed_campaign_count INTEGER NOT NULL,
            selected_campaign_ids JSONB NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            completed_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_ad_sync_runs_listed_count CHECK (listed_campaign_count >= 0),
            CONSTRAINT ck_ad_sync_runs_selected_type CHECK (
                jsonb_typeof(selected_campaign_ids) = 'array'
            )
        )
    """)
    op.execute("""
        CREATE INDEX ix_ad_sync_runs_scope_day_observed
        ON plugin.ad_sync_runs (
            seller_id, advertiser_id, endpoint, day, observed_at DESC
        ) WHERE completed_at IS NOT NULL
    """)
    op.execute("""
        CREATE TABLE plugin.ad_sync_snapshot_parts (
            snapshot_id TEXT NOT NULL,
            seller_id TEXT NOT NULL,
            advertiser_id TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            campaign_id TEXT NOT NULL,
            day DATE NOT NULL,
            chunk_index INTEGER NOT NULL,
            chunk_count INTEGER NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL,
            request_id TEXT,
            payload_hash TEXT NOT NULL,
            rows JSONB NOT NULL,
            total_count INTEGER,
            received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT pk_ad_sync_snapshot_parts PRIMARY KEY (
                snapshot_id, seller_id, advertiser_id, endpoint,
                campaign_id, day, chunk_index
            ),
            CONSTRAINT ck_ad_sync_snapshot_parts_chunk CHECK (
                chunk_index >= 1 AND chunk_count >= 1 AND chunk_index <= chunk_count
            ),
            CONSTRAINT ck_ad_sync_snapshot_parts_hash CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
            CONSTRAINT ck_ad_sync_snapshot_parts_rows CHECK (jsonb_typeof(rows) = 'array'),
            CONSTRAINT ck_ad_sync_snapshot_parts_total_count CHECK (total_count >= 0)
        )
    """)


def downgrade() -> None:
    raise NotImplementedError(
        "Retain advertising facts and snapshot diagnostics on rollback."
    )
