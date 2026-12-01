"""plugin.alibaba_* 三张表：alibaba-collector 插件（1688 买家订单采集）数据

背景：

- alibaba-collector（Chrome 插件，仓库 plugins/alibaba-collector）从 1688
  mtop 网关采集账号自己的买家订单：列表分桶翻页、活跃订单详情补抓、退款单
- 数据经 /v2/alibaba-sync/dumps 上报，解析为结构化数据幂等落库
- 接口逆向分析见 miaoshou 仓库 docs/1688-order-api.md

设计：

- account_id 为买家账号（userId），同一账号可能多端采集，按
  (account_id, order_id)/(account_id, refund_id) 幂等 upsert
- 金额一律为「分」（上游口径），列名带 _cents 后缀明示单位
- 时间归一化：gmtCreate 北京时间字符串 → UTC；gmtPayment 毫秒 epoch → UTC
- raw_payload 保留原始报文（订单行/分阶段等长尾巴字段不展开，后续按需
  再标准化）

变更（prod-shape dbname 需 ``ALLOW_PROD_DESTRUCTIVE=1``；
由 ``alembic/env.py`` 中央 guard 拦截；agent 不自动跑 alembic upgrade）：

- CREATE TABLE IF NOT EXISTS plugin.alibaba_orders
- CREATE TABLE IF NOT EXISTS plugin.alibaba_order_details
- CREATE TABLE IF NOT EXISTS plugin.alibaba_refunds
- 索引 + updated_at 触发器挂 public.fn_touch_updated_at()

对应代码侧 commit（同一 lane 同时改）：
- tts_erp_v2/db/models/plugin.py: 加 AlibabaOrder/AlibabaOrderDetail/AlibabaRefund
- tts_erp_v2/plugin/alibaba/: 新增 parser/repository/intake
- tts_erp_v2/api/v2/alibaba_sync.py: 新增 /v2/alibaba-sync/* 端点
- tts_erp_v2/access/_policy.py: /v2/alibaba-sync 路由策略（readwrite）
- docs/schema/schema_tts_erp.sql: 同步加表
- tests/api/test_alibaba_sync_api.py + tests/plugin/alibaba/: 测试

downgrade DROP 三张表。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0084_alibaba_orders"
down_revision: str | None = "0083_daily_video_devices_page"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS plugin.alibaba_orders (
            id                          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_id                  TEXT NOT NULL,
            order_id                    TEXT NOT NULL,
            status                      TEXT,
            status_label                TEXT,
            trade_status                TEXT,
            gmt_create                  TIMESTAMP WITH TIME ZONE,
            gmt_payment                 TIMESTAMP WITH TIME ZONE,
            sum_payment_cents           BIGINT,
            sum_product_payment_cents   BIGINT,
            carriage_cents              BIGINT,
            seller_info                 JSONB,
            buyer_info                  JSONB,
            order_entries               JSONB,
            raw_payload                 JSONB,
            captured_at                 TIMESTAMP WITH TIME ZONE,
            created_at                  TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at                  TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_alibaba_orders_account_order UNIQUE (account_id, order_id)
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_alibaba_orders_account "
        "ON plugin.alibaba_orders (account_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_alibaba_orders_status "
        "ON plugin.alibaba_orders (status);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_alibaba_orders_created "
        "ON plugin.alibaba_orders (gmt_create);"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS plugin.alibaba_order_details (
            id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_id          TEXT NOT NULL,
            order_id            TEXT NOT NULL,
            gmt_create          TIMESTAMP WITH TIME ZONE,
            gmt_payment         TIMESTAMP WITH TIME ZONE,
            gmt_goods_send      TIMESTAMP WITH TIME ZONE,
            carriage_cents      BIGINT,
            to_area             TEXT,
            logistics_bill_no   TEXT,
            logistics_company   TEXT,
            out_trade_value     TEXT,
            buyer_login_id      TEXT,
            seller_info         JSONB,
            raw_payload         JSONB,
            captured_at         TIMESTAMP WITH TIME ZONE,
            created_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_alibaba_order_details_account_order
                UNIQUE (account_id, order_id)
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_alibaba_order_details_account "
        "ON plugin.alibaba_order_details (account_id);"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS plugin.alibaba_refunds (
            id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_id      TEXT NOT NULL,
            refund_id       TEXT NOT NULL,
            order_id        TEXT,
            dispute_type    TEXT,
            title_type      TEXT,
            detail_url      TEXT,
            raw_payload     JSONB,
            captured_at     TIMESTAMP WITH TIME ZONE,
            created_at      TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at      TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_alibaba_refunds_account_refund UNIQUE (account_id, refund_id)
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_alibaba_refunds_account "
        "ON plugin.alibaba_refunds (account_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_alibaba_refunds_order "
        "ON plugin.alibaba_refunds (account_id, order_id);"
    )
    for table in ("alibaba_orders", "alibaba_order_details", "alibaba_refunds"):
        op.execute(
            f"CREATE OR REPLACE TRIGGER trg_plugin_{table}_touch "
            f"BEFORE UPDATE ON plugin.{table} FOR EACH ROW "
            "EXECUTE FUNCTION public.fn_touch_updated_at()"
        )
    op.execute(
        "COMMENT ON TABLE plugin.alibaba_orders IS "
        "'alibaba-collector 插件采集的 1688 买家订单头（金额单位为分）'"
    )
    op.execute(
        "COMMENT ON TABLE plugin.alibaba_order_details IS "
        "'alibaba-collector 插件采集的 1688 买家订单详情（queryorder 响应）'"
    )
    op.execute(
        "COMMENT ON TABLE plugin.alibaba_refunds IS "
        "'alibaba-collector 插件采集的 1688 退款单（refundList cardBlocks）'"
    )


def downgrade() -> None:
    for table in ("alibaba_refunds", "alibaba_order_details", "alibaba_orders"):
        op.execute(
            f"DROP TRIGGER IF EXISTS trg_plugin_{table}_touch ON plugin.{table}"
        )
        op.execute(f"DROP TABLE IF EXISTS plugin.{table};")
