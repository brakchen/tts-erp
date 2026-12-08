"""bi_spu_daily / bi_scope_daily：驾驶舱 totals 与 top_spus 的日级预聚合。

Revision ID: 0104_bi_spu_daily
Revises: 0103_perf_query_indexes

背景：驾驶舱的 totals 与 top_spus 原先由利润引擎现算（read_overview），全店全历史
口径下占端到端耗时的大头。本迁移加两张日级表，把这段搬成预聚合：

* analytics.bi_spu_daily：每 (店铺, SPU, 归属日) 一行的**可加事实**。金额保持原
  生币种（VND 销售与退款、USD 广告消耗），计数保持整数；没有 CNY 换算、没有公式
  输出。**只存有事实的行**，不做零填充——「某 SPU 某天没有行」表示那天没有事实，
  不是那天是零。
* analytics.bi_scope_daily：每 (店铺, 归属日) 一行的 scope 级全局去重计数与 GMV。
  **窗口内每天一行（零填充）**，它同时是两张新表的覆盖度标记：窗口内某个
  (店, 天) 没有行，只可能表示这一段还没被作业覆盖过。

集合语义：bi_spu_daily 按**宽集合（大盘）**落库——同店铺、同授权范围、不带任何
目录过滤（状态 / spu_ids / focused / 搜索词）。窗口 totals 也是宽集合求和，若按
在售集合落库，totals 会漏掉仍有订单的非在售 SPU。
top_spus 则是**明细集合（在售）**的净利前 10，读侧用目录过滤得到，不落库。

shop_pk / spu_pk 不加外键：指标行是派生快照，读侧按 id 关联；加外键只会让店铺与
商品清理被历史指标行阻塞。金额列与 analytics.bi_shop_daily 同为 NUMERIC(24, 6)。
"""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0104_bi_spu_daily"
down_revision = "0103_perf_query_indexes"
branch_labels = None
depends_on = None

_SPU_TABLE_DDL = """CREATE TABLE IF NOT EXISTS analytics.bi_spu_daily (
    shop_pk BIGINT NOT NULL,
    spu_pk BIGINT NOT NULL,
    report_day DATE NOT NULL,
    spend_usd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    ad_gmv_usd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    ad_orders BIGINT NOT NULL DEFAULT 0,
    order_count BIGINT NOT NULL DEFAULT 0,
    settled_order_count BIGINT NOT NULL DEFAULT 0,
    cancelled_orders BIGINT NOT NULL DEFAULT 0,
    domestic_cancelled_orders BIGINT NOT NULL DEFAULT 0,
    overseas_cancelled_orders BIGINT NOT NULL DEFAULT 0,
    units_sold BIGINT NOT NULL DEFAULT 0,
    strict_full_loss_cancelled_qty BIGINT NOT NULL DEFAULT 0,
    strict_full_loss_qty BIGINT NOT NULL DEFAULT 0,
    strict_full_loss_order_count BIGINT NOT NULL DEFAULT 0,
    refund_order_count BIGINT NOT NULL DEFAULT 0,
    refund_only_qty BIGINT NOT NULL DEFAULT 0,
    refund_return_qty BIGINT NOT NULL DEFAULT 0,
    refund_cancelled_qty BIGINT NOT NULL DEFAULT 0,
    refund_cancelled_missing_lines BIGINT NOT NULL DEFAULT 0,
    sales_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    settled_net_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    settled_sales_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    unsettled_sales_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    confirmed_unsettled_refund_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    refund_only_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    refund_return_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    refund_cancelled_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    cancelled_sales_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    has_ad_facts BOOLEAN NOT NULL DEFAULT false,
    has_sales_facts BOOLEAN NOT NULL DEFAULT false,
    has_row_status_facts BOOLEAN NOT NULL DEFAULT false,
    has_refund_facts BOOLEAN NOT NULL DEFAULT false,
    calculation_version TEXT NOT NULL,
    calculated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT pk_bi_spu_daily PRIMARY KEY (shop_pk, spu_pk, report_day)
)"""

_SCOPE_TABLE_DDL = """CREATE TABLE IF NOT EXISTS analytics.bi_scope_daily (
    shop_pk BIGINT NOT NULL,
    report_day DATE NOT NULL,
    order_count BIGINT NOT NULL DEFAULT 0,
    cancelled_order_count BIGINT NOT NULL DEFAULT 0,
    domestic_cancelled_order_count BIGINT NOT NULL DEFAULT 0,
    overseas_cancelled_order_count BIGINT NOT NULL DEFAULT 0,
    refund_order_count BIGINT NOT NULL DEFAULT 0,
    current_strict_full_loss_order_count BIGINT NOT NULL DEFAULT 0,
    gmv_vnd NUMERIC(24, 6) NOT NULL DEFAULT 0,
    has_activity BOOLEAN NOT NULL DEFAULT false,
    calculation_version TEXT NOT NULL,
    calculated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT pk_bi_scope_daily PRIMARY KEY (shop_pk, report_day)
)"""

_INDEX_DDL = """CREATE INDEX IF NOT EXISTS ix_bi_spu_daily_shop_report_day
    ON analytics.bi_spu_daily (shop_pk, report_day)"""

_SCOPE_INDEX_DDL = """CREATE INDEX IF NOT EXISTS ix_bi_scope_daily_report_day
    ON analytics.bi_scope_daily (report_day)"""

_DROP = (
    "DROP TABLE IF EXISTS analytics.bi_spu_daily",
    "DROP TABLE IF EXISTS analytics.bi_scope_daily",
)


def upgrade() -> None:
    op.execute(text('CREATE SCHEMA IF NOT EXISTS "analytics"'))
    op.execute(text(_SPU_TABLE_DDL))
    op.execute(text(_SCOPE_TABLE_DDL))
    op.execute(text(_INDEX_DDL))
    op.execute(text(_SCOPE_INDEX_DDL))


def downgrade() -> None:
    for statement in _DROP:
        op.execute(text(statement))
