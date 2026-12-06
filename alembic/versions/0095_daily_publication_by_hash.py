"""每日发布：发布由发布机按店铺目录自行决定，服务端只记发送明细。

素材在发布机磁盘上，系统不再冻结逐视频计划。发布机在点击发布前用
``(batch, shop, video_hash)`` 占位（状态 sending），完成后再回传结果；同一 hash
的第二次占位被唯一索引拒绝，从而在发布前挡住重复。

同时放宽 ``uq_daily_session_active_slot``：一次发布运行（``publish_device``）
与它内部的逐视频 ``publish_one`` 属于同一执行会话，必须能同时持有租约。
"""
from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0095_daily_publication_by_hash"
down_revision = "0094_daily_drop_video_account"
branch_labels = None
depends_on = None

DDL = r"""
ALTER TABLE publishing.daily_video_tasks ALTER COLUMN plan_id DROP NOT NULL;
ALTER TABLE publishing.daily_video_tasks ADD COLUMN IF NOT EXISTS video_hash TEXT;
ALTER TABLE publishing.daily_video_tasks ADD COLUMN IF NOT EXISTS video_path TEXT;
ALTER TABLE publishing.daily_video_tasks ADD COLUMN IF NOT EXISTS publication_marker TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_daily_video_hash
    ON publishing.daily_video_tasks (batch_id, shop_pk, video_hash) WHERE video_hash IS NOT NULL;
DROP INDEX IF EXISTS publishing.uq_daily_session_active_slot;
CREATE UNIQUE INDEX uq_daily_session_active_slot
    ON publishing.daily_actions (execution_session_id)
    WHERE status IN ('leased','inflight') AND operation <> 'publish_device';
"""


def upgrade() -> None:
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(text(statement))


def downgrade() -> None:
    op.execute(text("DROP INDEX IF EXISTS publishing.uq_daily_session_active_slot"))
    op.execute(text(
        "CREATE UNIQUE INDEX uq_daily_session_active_slot"
        " ON publishing.daily_actions (execution_session_id)"
        " WHERE status IN ('leased','inflight')"
    ))
    op.execute(text("DROP INDEX IF EXISTS publishing.uq_daily_video_hash"))
    op.execute(text("ALTER TABLE publishing.daily_video_tasks DROP COLUMN IF EXISTS publication_marker"))
    op.execute(text("ALTER TABLE publishing.daily_video_tasks DROP COLUMN IF EXISTS video_path"))
    op.execute(text("ALTER TABLE publishing.daily_video_tasks DROP COLUMN IF EXISTS video_hash"))
    # Historical plan-less rows cannot satisfy the old NOT NULL constraint; the
    # downgrade is only for schema rollback, not data restoration.
    op.execute(text("ALTER TABLE publishing.daily_video_tasks ALTER COLUMN plan_id SET NOT NULL"))
