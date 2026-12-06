"""每日发布：账号不再作为身份维度，删除 daily_video_tasks.account_id。

设备是唯一身份（一机一号，账号与店铺的对应由运营保证）；作品身份由冻结的
``#tkd<publicationKey>`` 标记确定。历史批次的账号信息随之删除（用户口径
2026-12-06：选 B，直接删列）。

同时把平台作品唯一索引从 ``(account_id, platform_video_id)`` 收敛为
``(platform_video_id)``：同一条平台作品不能再出现在两条计划里。
"""
from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0094_daily_drop_video_account"
down_revision = "0093_daily_event_outbox"
branch_labels = None
depends_on = None

DDL = r"""
DROP INDEX IF EXISTS publishing.uq_daily_platform_publication;
ALTER TABLE publishing.daily_video_tasks DROP COLUMN IF EXISTS account_id;
CREATE UNIQUE INDEX IF NOT EXISTS uq_daily_platform_publication
    ON publishing.daily_video_tasks (platform_video_id) WHERE platform_video_id IS NOT NULL;
"""


def upgrade() -> None:
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(text(statement))


def downgrade() -> None:
    op.execute(text("DROP INDEX IF EXISTS publishing.uq_daily_platform_publication"))
    op.execute(text("ALTER TABLE publishing.daily_video_tasks ADD COLUMN IF NOT EXISTS account_id TEXT"))
    op.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_daily_platform_publication"
        " ON publishing.daily_video_tasks (account_id, platform_video_id)"
        " WHERE platform_video_id IS NOT NULL"
    ))
