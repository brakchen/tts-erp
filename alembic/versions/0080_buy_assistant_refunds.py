"""plugin.buy_assistant_refunds 表：buy-assistant 插件「退款管理」台账

背景：

- buy-assistant（妙手 ERP 采购助手）插件的「退款管理」tab 目前把退款订单
  记录写在 chrome.storage.local，换电脑/重装即丢失，也无法多端共享
- 本表做后台留存：插件通过 /v2/buy-assistant/refunds 增删改查
- 记录是**运营手工维护的台账**（点「取消出货信息」或手工录入订单号），
  不是 TikTok 抓取的售后事实（那部分在 plugin.after_sales）

设计：

- 归属维度为调用方 API key 的 sha256（owner_key_hash）：同一团队共用一把
  key 即共享同一份列表，天然多 key 隔离，插件端无需配置 shop 上下文
- (owner_key_hash, order_no) 唯一；重复上报走幂等 upsert
- source 区分来源：hook = 「取消出货信息」点击自动记录；manual = 手工添加

变更（prod-shape dbname 需 ``ALLOW_PROD_DESTRUCTIVE=1``；
由 ``alembic/env.py`` 中央 guard 拦截；agent 不自动跑 alembic upgrade）：

- CREATE TABLE IF NOT EXISTS plugin.buy_assistant_refunds
- CREATE INDEX ix_buy_assistant_refunds_owner_created
- updated_at 触发器挂 public.fn_touch_updated_at()

对应代码侧 commit（同一 lane 同时改）：
- tts_erp_v2/db/models/plugin.py: 加 BuyAssistantRefund
- tts_erp_v2/plugin/buy_assistant/: 新增 repository
- tts_erp_v2/api/v2/buy_assistant.py: 新增 /v2/buy-assistant/refunds 端点
- tts_erp_v2/access/_policy.py: /v2/buy-assistant/ 路由策略
- docs/schema/schema_tts_erp.sql: 同步加表
- tests/api/test_buy_assistant_refunds.py: 端点测试

downgrade DROP 该表。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0080_buy_assistant_refunds"
down_revision: str | None = "0079_daily_ads_merge"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS plugin.buy_assistant_refunds (
            id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            owner_key_hash  TEXT NOT NULL,
            order_no        TEXT NOT NULL,
            returned        BOOLEAN NOT NULL DEFAULT false,
            source          TEXT NOT NULL DEFAULT 'manual',
            created_at      TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at      TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_buy_assistant_refunds_owner_order
                UNIQUE (owner_key_hash, order_no),
            CONSTRAINT ck_buy_assistant_refunds_source
                CHECK (source IN ('hook', 'manual')),
            CONSTRAINT ck_buy_assistant_refunds_order_no_length
                CHECK (length(order_no) BETWEEN 1 AND 64)
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_buy_assistant_refunds_owner_created "
        "ON plugin.buy_assistant_refunds (owner_key_hash, created_at DESC);"
    )
    op.execute(
        "CREATE OR REPLACE TRIGGER trg_plugin_buy_assistant_refunds_touch "
        "BEFORE UPDATE ON plugin.buy_assistant_refunds FOR EACH ROW "
        "EXECUTE FUNCTION public.fn_touch_updated_at()"
    )
    op.execute(
        "COMMENT ON TABLE plugin.buy_assistant_refunds IS "
        "'buy-assistant 插件退款管理台账（运营手工维护，按 API key 归属隔离）'"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_plugin_buy_assistant_refunds_touch "
        "ON plugin.buy_assistant_refunds"
    )
    op.execute("DROP TABLE IF EXISTS plugin.buy_assistant_refunds;")
