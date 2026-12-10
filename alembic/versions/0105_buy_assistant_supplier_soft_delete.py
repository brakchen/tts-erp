"""plugin.buy_assistant_suppliers：支揽率数据 7 天有效，过期软删（deleted_at）

背景：

- 支揽率是动态履约指标，超过 7 天未刷新的记录不再可信；插件图搜页
  GET 命中即直接展示，过期数据会长期误导采购决策
- 服务器经常重启导致插件查询偶发失败（插件侧已加本地缓存兜底），
  服务端侧对台账有效期做硬约束，避免「最后一次成功写入」无限期生效

设计：

- ``deleted_at NULL`` 为有效记录；非空为软删。GET 查询排除软删行
- 软删而非硬删：行保留（含 seller_identity 唯一键占位），
  ``buy_assistant_supplier_logs`` 的快照审计链不随 FK CASCADE 丢失
- 定时任务 ``buy_assistant.supplier_retention``（每小时）把 ``updated_at``
  早于 7 天前的有效行标记 ``deleted_at``；插件重新上报同一身份时
  repository 自动复活（``deleted_at`` 置 NULL），并由
  ``public.fn_touch_updated_at()`` 触发器刷新 ``updated_at`` 重新开始有效期
- 软删 UPDATE 同样触发该触发器，被软删行的 ``updated_at`` 会刷新为删除时间，
  属预期行为（复活前的原始刷新时间不再保留）

变更（prod-shape dbname 需 ``ALLOW_PROD_DESTRUCTIVE=1``；由
``alembic/env.py`` 中央 guard 拦截；agent 不自动跑 alembic upgrade）：

- ADD COLUMN deleted_at TIMESTAMPTZ（可空，NULL=有效）
- CREATE INDEX ix_buy_assistant_suppliers_stale
  ON (updated_at) WHERE deleted_at IS NULL（清扫扫描部分索引）
- COMMENT ON COLUMN deleted_at

对应代码侧 commit（同一 lane 同时改）：

- tts_erp_v2/db/models/plugin.py: BuyAssistantSupplier.deleted_at
- tts_erp_v2/plugin/buy_assistant/repository.py: 查询排除软删行、
  upsert 复活软删行、soft_delete_stale_suppliers 清扫函数
- tts_erp_v2/jobs/buy_assistant_supplier_retention.py: 定时清扫任务
- tts_erp_v2/sync_worker/registry.py: 注册任务（每小时）
- docs/schema/schema_tts_erp.sql / docs/api/external-api.md / CHANGELOG.md 同步
- tests/jobs/test_buy_assistant_supplier_retention.py、
  tests/api/test_buy_assistant_suppliers.py、
  tests/sync_worker/test_scheduler_jobs_coverage.py 用例

downgrade 删除索引与 deleted_at 列。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0105_supplier_soft_delete"
down_revision: str | None = "0104_bi_spu_daily"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE plugin.buy_assistant_suppliers "
        "ADD COLUMN deleted_at TIMESTAMP WITH TIME ZONE;"
    )
    op.execute(
        "CREATE INDEX ix_buy_assistant_suppliers_stale "
        "ON plugin.buy_assistant_suppliers (updated_at) "
        "WHERE deleted_at IS NULL;"
    )
    op.execute(
        "COMMENT ON COLUMN plugin.buy_assistant_suppliers.deleted_at IS "
        "'软删时间；NULL=有效。updated_at 超过 7 天未刷新由定时任务标记，插件重新上报自动复活'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS plugin.ix_buy_assistant_suppliers_stale;")
    op.execute(
        "ALTER TABLE plugin.buy_assistant_suppliers DROP COLUMN IF EXISTS deleted_at;"
    )
