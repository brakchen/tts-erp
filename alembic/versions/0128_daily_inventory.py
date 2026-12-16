"""Freeze daily shop inventories without changing legacy tasks."""

from __future__ import annotations

from alembic import op

revision = "0128_daily_inventory"
down_revision = "0127_next_fee_rates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE publishing.daily_shop_runs (
            batch_id UUID NOT NULL,
            shop_pk BIGINT NOT NULL,
            shop_name TEXT NOT NULL,
            scan_state TEXT DEFAULT 'pending' NOT NULL,
            scan_attempt INTEGER DEFAULT '0' NOT NULL,
            scan_started_at TIMESTAMP WITH TIME ZONE,
            scanned_at TIMESTAMP WITH TIME ZONE,
            scan_error JSONB,
            manifest_hash TEXT,
            manifest_version INTEGER DEFAULT '1' NOT NULL,
            probe_round INTEGER DEFAULT '0' NOT NULL,
            probe_deadline TIMESTAMP WITH TIME ZONE,
            probe_snapshot JSONB DEFAULT '{}' NOT NULL,
            device_blocks JSONB DEFAULT '{}' NOT NULL,
            assigned_at TIMESTAMP WITH TIME ZONE,
            plan_hash TEXT,
            plan_snapshot JSONB,
            block_code TEXT,
            closed_at TIMESTAMP WITH TIME ZONE,
            close_reason TEXT,
            row_version INTEGER DEFAULT '1' NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (batch_id, shop_pk),
            CONSTRAINT daily_scan_state CHECK (scan_state IN ('pending','scanning','failed','ready')),
            CONSTRAINT daily_ready_hash CHECK (scan_state <> 'ready' OR manifest_hash IS NOT NULL),
            CONSTRAINT daily_plan_complete CHECK (num_nonnulls(assigned_at, plan_hash, plan_snapshot) IN (0, 3)),
            CONSTRAINT daily_plan_ready CHECK (assigned_at IS NULL OR scan_state = 'ready'),
            FOREIGN KEY(batch_id) REFERENCES publishing.daily_batches (id) ON DELETE RESTRICT,
            FOREIGN KEY(shop_pk) REFERENCES commerce.shops (id) ON DELETE RESTRICT
        )
    """)
    op.execute("""
        CREATE TABLE publishing.daily_inventory_items (
            id UUID NOT NULL,
            batch_id UUID NOT NULL,
            shop_pk BIGINT NOT NULL,
            source_id TEXT NOT NULL,
            relative_path TEXT NOT NULL,
            product_id TEXT NOT NULL,
            product_order INTEGER NOT NULL,
            video_index INTEGER NOT NULL,
            sha256 TEXT,
            size_bytes BIGINT,
            material JSONB DEFAULT '{}' NOT NULL,
            issue_code TEXT,
            issue_detail JSONB,
            task_id UUID,
            device_order INTEGER,
            PRIMARY KEY (id),
            FOREIGN KEY(batch_id, shop_pk) REFERENCES publishing.daily_shop_runs (batch_id, shop_pk) ON DELETE RESTRICT,
            CONSTRAINT uq_daily_inventory_path UNIQUE (batch_id, shop_pk, source_id, relative_path),
            CONSTRAINT uq_daily_inventory_video UNIQUE (batch_id, shop_pk, product_id, video_index),
            CONSTRAINT uq_daily_inventory_task UNIQUE (task_id),
            CONSTRAINT daily_inventory_order CHECK (product_order > 0 AND video_index > 0 AND device_order > 0),
            CONSTRAINT daily_inventory_pair CHECK ((task_id IS NULL) = (device_order IS NULL)),
            CONSTRAINT daily_inventory_issue CHECK (issue_code IS NULL OR task_id IS NULL),
            FOREIGN KEY(task_id) REFERENCES publishing.daily_video_tasks (id) ON DELETE RESTRICT
        )
    """)
    op.execute("""
        CREATE INDEX ix_daily_inventory_order ON publishing.daily_inventory_items (batch_id, shop_pk, product_order, video_index)
    """)
    op.execute("""
        CREATE INDEX ix_daily_device_status ON publishing.daily_video_tasks (batch_id, shop_pk, device_serial, publish_status)
    """)


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT EXISTS (SELECT 1 FROM publishing.daily_shop_runs)").scalar():
        raise RuntimeError("Daily inventory data exists")
    op.drop_index("ix_daily_device_status", schema="publishing")
    op.drop_table("daily_inventory_items", schema="publishing")
    op.drop_table("daily_shop_runs", schema="publishing")
