"""每日发布状态机精简：删除冻结计划/挂链/执行中/重试中等人为重复状态。

一次性收敛：
- ``daily_actions`` 去掉 ``inflight``（所有查询只区分租约有效），
  ``daily_resource_leases`` 去掉只增不读的 ``generation``；
- ``daily_batches`` 去掉 ``revision``，阶段收敛为 planned/publishing/complete；
- ``daily_video_tasks`` 去掉冻结计划列（plan_id/publication_key）、挂链状态和
  只写不读的 video_path/publication_marker；``link_status`` 整列删除；
- 删除 ``daily_store_plans``、``daily_recovery_rounds`` 两张遗留表；
- 历史数据先归一到新取值，再收紧 CHECK 约束。
"""
from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0096_daily_state_cleanup"
down_revision = "0095_daily_publication_by_hash"
branch_labels = None
depends_on = None

NORMALIZE = r"""
UPDATE publishing.daily_actions SET status = 'leased' WHERE status = 'inflight';
UPDATE publishing.daily_batches SET phase = 'publishing' WHERE phase = 'linking';
UPDATE publishing.daily_batches SET phase = 'complete' WHERE phase = 'partial';
UPDATE publishing.daily_video_tasks SET publish_status = 'sending' WHERE publish_status = 'planned';
UPDATE publishing.daily_video_tasks SET publish_status = 'unknown' WHERE publish_status = 'blocked';
UPDATE publishing.daily_holds SET status = 'awaiting_human' WHERE status = 'acknowledged';
UPDATE publishing.daily_notifications SET status = 'pending' WHERE status = 'retrying';
"""

DDL = r"""
ALTER TABLE publishing.daily_actions DROP CONSTRAINT IF EXISTS daily_action_status_check;
ALTER TABLE publishing.daily_actions ADD CONSTRAINT daily_action_status_check
    CHECK (status IN ('queued','leased','settled','blocked','orphaned','cancelled'));
DROP INDEX IF EXISTS publishing.uq_daily_session_active_slot;
CREATE UNIQUE INDEX uq_daily_session_active_slot
    ON publishing.daily_actions (execution_session_id)
    WHERE status = 'leased' AND operation <> 'publish_device';

ALTER TABLE publishing.daily_batches DROP CONSTRAINT IF EXISTS daily_batch_phase_check;
ALTER TABLE publishing.daily_batches ADD CONSTRAINT daily_batch_phase_check
    CHECK (phase IN ('planned','publishing','complete'));
ALTER TABLE publishing.daily_batches DROP COLUMN IF EXISTS revision;

ALTER TABLE publishing.daily_resource_leases DROP COLUMN IF EXISTS generation;

ALTER TABLE publishing.daily_video_tasks DROP CONSTRAINT IF EXISTS uq_daily_video_intent;
ALTER TABLE publishing.daily_video_tasks DROP COLUMN IF EXISTS plan_id;
ALTER TABLE publishing.daily_video_tasks DROP COLUMN IF EXISTS publication_key;
ALTER TABLE publishing.daily_video_tasks DROP COLUMN IF EXISTS link_status;
ALTER TABLE publishing.daily_video_tasks DROP COLUMN IF EXISTS video_path;
ALTER TABLE publishing.daily_video_tasks DROP COLUMN IF EXISTS publication_marker;

DROP TABLE IF EXISTS publishing.daily_store_plans;
DROP TABLE IF EXISTS publishing.daily_recovery_rounds;
"""


def upgrade() -> None:
    for statement in NORMALIZE.split(";"):
        if statement.strip():
            op.execute(text(statement))
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(text(statement))


def downgrade() -> None:
    op.execute(text("""CREATE TABLE IF NOT EXISTS publishing.daily_store_plans (
    id UUID NOT NULL, batch_id UUID NOT NULL, shop_pk BIGINT NOT NULL,
    manifest_hash TEXT NOT NULL, snapshot JSONB NOT NULL, original_count INTEGER NOT NULL,
    revision INTEGER NOT NULL, PRIMARY KEY (id),
    CONSTRAINT uq_daily_store_plan UNIQUE (batch_id, shop_pk),
    FOREIGN KEY(batch_id) REFERENCES publishing.daily_batches (id) ON DELETE RESTRICT)"""))
    op.execute(text("""CREATE TABLE IF NOT EXISTS publishing.daily_recovery_rounds (
    id UUID NOT NULL, batch_id UUID NOT NULL, device_serial TEXT NOT NULL,
    round_no INTEGER NOT NULL, video_ids JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, PRIMARY KEY (id),
    CONSTRAINT uq_daily_recovery_round UNIQUE (batch_id, device_serial, round_no),
    CONSTRAINT daily_recovery_round_check CHECK (round_no BETWEEN 1 AND 3),
    FOREIGN KEY(batch_id) REFERENCES publishing.daily_batches (id) ON DELETE RESTRICT)"""))
    op.execute(text("ALTER TABLE publishing.daily_video_tasks ADD COLUMN IF NOT EXISTS publication_key TEXT"))
    op.execute(text("ALTER TABLE publishing.daily_video_tasks ADD COLUMN IF NOT EXISTS link_status TEXT NOT NULL DEFAULT 'not_started'"))
    op.execute(text("ALTER TABLE publishing.daily_video_tasks ADD COLUMN IF NOT EXISTS video_path TEXT"))
    op.execute(text("ALTER TABLE publishing.daily_video_tasks ADD COLUMN IF NOT EXISTS publication_marker TEXT"))
    op.execute(text("ALTER TABLE publishing.daily_video_tasks ADD COLUMN IF NOT EXISTS plan_id UUID"))
    op.execute(text("ALTER TABLE publishing.daily_video_tasks ADD CONSTRAINT daily_video_tasks_plan_id_fkey FOREIGN KEY (plan_id) REFERENCES publishing.daily_store_plans (id) ON DELETE RESTRICT"))
    op.execute(text("ALTER TABLE publishing.daily_resource_leases ADD COLUMN IF NOT EXISTS generation INTEGER NOT NULL DEFAULT 0"))
    op.execute(text("ALTER TABLE publishing.daily_batches ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1"))
    op.execute(text("ALTER TABLE publishing.daily_actions DROP CONSTRAINT IF EXISTS daily_action_status_check"))
    op.execute(text("ALTER TABLE publishing.daily_actions ADD CONSTRAINT daily_action_status_check CHECK (status IN ('queued','leased','inflight','settled','blocked','orphaned','cancelled'))"))
    op.execute(text("ALTER TABLE publishing.daily_batches DROP CONSTRAINT IF EXISTS daily_batch_phase_check"))
    op.execute(text("ALTER TABLE publishing.daily_batches ADD CONSTRAINT daily_batch_phase_check CHECK (phase IN ('planned','publishing','linking','complete','partial'))"))
    op.execute(text("DROP INDEX IF EXISTS publishing.uq_daily_session_active_slot"))
    op.execute(text("CREATE UNIQUE INDEX uq_daily_session_active_slot ON publishing.daily_actions (execution_session_id) WHERE status IN ('leased','inflight') AND operation <> 'publish_device'"))
