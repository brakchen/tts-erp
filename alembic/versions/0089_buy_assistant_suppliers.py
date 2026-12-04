"""plugin.buy_assistant_suppliers + buy_assistant_supplier_logs：支揽率供应商台账

背景：

- buy-assistant（妙手 ERP 采购助手）插件在 1688 以图搜款结果页为每张卡片
  注入「支揽率」按钮，点击后调详情页 shopcard 接口拿支揽率等店铺指标；
  目前只在浏览器内展示，换设备/同事都要重复点击
- 本表做后台留存：点按钮后上报 /v2/buy-assistant/suppliers，
  图搜页扫描时按店铺名批量 GET，有记录直接展示，没有才显示按钮
- 支揽率等数据会随时间刷新，logs 表记录每次变更前后的快照

设计：

- 全站共享一份台账：ERP 数据查看页（cookie 会话）与插件（API key）
  读写同一份，故不做按 key 隔离
- seller_user_id（1688 卖家数字 userId，从图搜卡片 data-renderkey 的
  memberId「b2b-{userId}{5位随机后缀}」剥离）单独唯一，是唯一识别键；
  seller_member_id 为上报时拿到的原始串（含随机后缀），仅作参考
- created_by / changed_by 为信息性字段（会话用户名或 API key 哈希前缀）
- 只有 zhil_rate / shop_name / shop_data 变化才写日志；创建不写日志；
  last_offer_id / seller_member_id 变化静默更新不记日志
- 日志通过 FK ON DELETE CASCADE 随供应商删除清理

变更（prod-shape dbname 需 ``ALLOW_PROD_DESTRUCTIVE=1``；
由 ``alembic/env.py`` 中央 guard 拦截；agent 不自动跑 alembic upgrade）：

- CREATE TABLE IF NOT EXISTS plugin.buy_assistant_suppliers
- CREATE TABLE IF NOT EXISTS plugin.buy_assistant_supplier_logs
- CREATE INDEX ix_buy_assistant_suppliers_shop_name / logs 两个索引
- updated_at 触发器挂 public.fn_touch_updated_at()

对应代码侧 commit（同一 lane 同时改）：
- tts_erp_v2/db/models/plugin.py: 加 BuyAssistantSupplier / BuyAssistantSupplierLog
- tts_erp_v2/plugin/buy_assistant/: repository 加供应商函数
- tts_erp_v2/api/v2/buy_assistant.py: 新增 /v2/buy-assistant/suppliers 端点
- docs/schema/schema_tts_erp.sql: 同步加表
- docs/api/external-api.md: 端点契约
- tests/api/test_buy_assistant_suppliers.py: 端点测试

downgrade DROP 两张表。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0089_buy_assistant_suppliers"
down_revision: str | None = "0088_raw_cold_archive_ptr"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS plugin.buy_assistant_suppliers (
            id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            seller_user_id  TEXT NOT NULL,
            seller_member_id TEXT,
            shop_name       TEXT NOT NULL,
            last_offer_id   TEXT,
            zhil_rate       TEXT NOT NULL,
            shop_data       JSONB,
            created_by      TEXT NOT NULL DEFAULT '',
            created_at      TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at      TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_buy_assistant_suppliers_user UNIQUE (seller_user_id),
            CONSTRAINT ck_buy_assistant_suppliers_user_digits
                CHECK (seller_user_id ~ '^[0-9]+$'),
            CONSTRAINT ck_buy_assistant_suppliers_shop_name_length
                CHECK (length(shop_name) BETWEEN 1 AND 128)
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS plugin.buy_assistant_supplier_logs (
            id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            supplier_id     BIGINT NOT NULL
                REFERENCES plugin.buy_assistant_suppliers (id) ON DELETE CASCADE,
            before_data     JSONB NOT NULL,
            after_data      JSONB NOT NULL,
            changed_by      TEXT NOT NULL DEFAULT '',
            created_at      TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_buy_assistant_suppliers_shop_name "
        "ON plugin.buy_assistant_suppliers (shop_name);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_buy_assistant_supplier_logs_supplier "
        "ON plugin.buy_assistant_supplier_logs (supplier_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_buy_assistant_supplier_logs_created "
        "ON plugin.buy_assistant_supplier_logs (created_at DESC);"
    )
    op.execute(
        "CREATE OR REPLACE TRIGGER trg_plugin_buy_assistant_suppliers_touch "
        "BEFORE UPDATE ON plugin.buy_assistant_suppliers FOR EACH ROW "
        "EXECUTE FUNCTION public.fn_touch_updated_at()"
    )
    op.execute(
        "COMMENT ON TABLE plugin.buy_assistant_suppliers IS "
        "'buy-assistant 插件支揽率供应商台账（1688 图搜页上报，全站共享一份）'"
    )
    op.execute(
        "COMMENT ON TABLE plugin.buy_assistant_supplier_logs IS "
        "'buy-assistant 支揽率供应商数据刷新日志（记录变更前后快照）'"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_plugin_buy_assistant_suppliers_touch "
        "ON plugin.buy_assistant_suppliers"
    )
    op.execute("DROP TABLE IF EXISTS plugin.buy_assistant_supplier_logs;")
    op.execute("DROP TABLE IF EXISTS plugin.buy_assistant_suppliers;")
