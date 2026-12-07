"""bi_shop_daily：经营驾驶舱店铺日级预聚合指标（独立 timer 作业写入）。

Revision ID: 0101_bi_shop_daily
Revises: 0100_daily_device_presence

只建表与索引，不写数据。写入方是 tts_erp_v2.analytics.bi_preagg
（systemd timer tts-erp-bi-preagg.timer，不进 sync_worker 调度器）。

行语义：作业对窗口内**每一天**都写一行（没有业务数据的日期写零值），
所以「某店某天没有行」只可能表示这一段还没被作业覆盖，读侧据此判断
是否回退现算；`has_activity` 记录这一天是否真的有订单 / 广告 / 净利，
读侧用它推导「不传日期 = 全部历史」的有效起止日。

shop_pk 不加外键：指标行是派生快照，读侧按 shop_pk 关联店铺；加外键只会让
店铺清理被历史指标行阻塞。金额列与 analytics.spu_deterioration_alerts 同为
NUMERIC(24, 6)。
"""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0101_bi_shop_daily"
down_revision = "0100_daily_device_presence"
branch_labels = None
depends_on = None

_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS analytics.bi_shop_daily (
    shop_pk BIGINT NOT NULL,
    report_day DATE NOT NULL,
    gmv_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    order_count INTEGER NOT NULL DEFAULT 0,
    ad_spend_usd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    net_profit_cny NUMERIC(24, 6) NOT NULL DEFAULT 0,
    usd_cny NUMERIC(24, 12) NOT NULL,
    vnd_per_cny NUMERIC(24, 12) NOT NULL,
    has_activity BOOLEAN NOT NULL DEFAULT false,
    calculation_version TEXT NOT NULL,
    calculated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT pk_bi_shop_daily PRIMARY KEY (shop_pk, report_day)
)
"""

_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS ix_bi_shop_daily_report_day
    ON analytics.bi_shop_daily (report_day)
"""

_DROP = "DROP TABLE IF EXISTS analytics.bi_shop_daily"


def upgrade() -> None:
    op.execute(text('CREATE SCHEMA IF NOT EXISTS "analytics"'))
    op.execute(text(_TABLE_DDL))
    op.execute(text(_INDEX_DDL))


def downgrade() -> None:
    op.execute(text(_DROP))
