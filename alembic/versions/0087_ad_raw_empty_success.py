"""plugin.ad_raw_log.empty_table_success：空成功日结构化标记

背景：

- SPU 盈利对比的「空成功日」原先每次查询都扫描 plugin.ad_raw_log.response_body
- 判断语义是：kind=daily、HTTP 2xx、body.code 为 JSON 数字 0、
  body.data.table 为空数组；非 daily 或无法判断则为 NULL
- 不要用 ad_coverage_daily 替代（语义未对齐），也不要给 ad_raw_log
  加 JSONB 索引来「解决」这个问题

设计：

- 新增可空布尔列 empty_table_success
- 写入路径在插入 ad_raw_log 时按
  tts_erp_v2.plugin.ads.empty_table_success.compute_empty_table_success
  计算，语义与旧 JSON 判断完全一致
- 读路径改为读该列，不再扫 response_body
- 回填脚本：scripts/oneoff_backfill_ad_raw_log_empty_table_success.py
  （不要在本迁移里跑回填；生产回填需单独授权）

变更（prod-shape dbname 需 ``ALLOW_PROD_DESTRUCTIVE=1``；
由 ``alembic/env.py`` 中央 guard 拦截；agent 不自动跑 alembic upgrade）：

- ALTER TABLE plugin.ad_raw_log ADD COLUMN empty_table_success BOOLEAN
- COMMENT ON COLUMN

downgrade DROP 该列。
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import text

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0087_ad_raw_empty_success"
down_revision: str | None = "0086_daily_batch_void"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        text(
            "ALTER TABLE plugin.ad_raw_log "
            "ADD COLUMN IF NOT EXISTS empty_table_success BOOLEAN"
        )
    )
    op.execute(
        text(
            "COMMENT ON COLUMN plugin.ad_raw_log.empty_table_success IS "
            "'daily empty-table success: HTTP 2xx and body.code=0 and "
            "body.data.table=[]; null when not daily or not judgeable'"
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            "ALTER TABLE plugin.ad_raw_log "
            "DROP COLUMN IF EXISTS empty_table_success"
        )
    )
