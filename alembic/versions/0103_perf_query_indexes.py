"""perf_query_indexes：后端读路径补性能索引（只加索引，不改数据/结构）。

Revision ID: 0103_perf_query_indexes
Revises: 0102_bi_shop_daily_roi

背景：5 条并行性能分析各自给了读路径的索引建议。这里逐条按
`tts_erp_v2/db/models/*.py`、`docs/schema/schema_tts_erp.sql` 与既有迁移核对
表名/列名/现有索引后，只保留仍然缺索引的那些；已被现有索引完全覆盖的建议丢弃
（见下方"已丢弃"段）。

全部索引走 `CREATE INDEX CONCURRENTLY IF NOT EXISTS` + `autocommit_block()`
（沿用 0051 / 0091 的仓库既有做法）：不锁写、不阻塞线上读写；downgrade 用
`DROP INDEX CONCURRENTLY IF EXISTS`。

INVALID 索引自愈（沿用 0091 的做法）：并发构建失败会留下 INVALID 索引，而
`IF NOT EXISTS` 在部署重试时会静默保留它——迁移会被记为已应用，但 planner 永远
不会选中该索引。所以每条 CREATE 之前先查 `pg_index.indisvalid`，命中 False 就先
`DROP INDEX CONCURRENTLY` 再重建。

红线（AGENTS.md §3）：

- **不含任何 UNIQUE 索引 / 唯一约束**。生产上可能存在同一 SPU 的多条有效人工
  成本，唯一索引会建失败并让部署流水线中止。
- **不含 CREATE EXTENSION**。`pg_trgm` 需要 superuser，云库未必允许，所以不给
  `commerce.products_spu` 建 trigram GIN。
- 不改数据、不改列、不删列、不重命名。

每条索引的依据（读路径）：

1. `plugin.ad_daily (seller_id, endpoint, day)`
   —— 驾驶舱 `analytics/cockpit.py::_AD_SQL` 与日级预聚合
   `analytics/bi_preagg.py::_AD_SQL` 都按 seller_id + endpoint 常量 + day 区间过滤。
   既有 `0051` 的 `ix_ad_daily_roi_seller_product_day` 第 2 列是 product_id，
   用不上；`idx_ad_daily_coverage` 第 2 列是 advertiser_id，也用不上。
2. `plugin.ad_daily (seller_id, endpoint, campaign_id, advertiser_id, product_id)`
   —— `analytics/spu_profitability/_implementation.py::_SQL_ROI_AD_STATUS` 的
   `SELECT DISTINCT seller_id, advertiser_id, campaign_id, product_id`（无 day
   过滤）。既有唯一索引 `uq_ad_daily` 末列是 day，未固定 day 时用不上；本索引
   让 DISTINCT 具备走 index-only scan 的列集合。
3. `commerce.sales_orders ((coalesce(order_time, paid_at)))`
   —— 窗口归属统一用 `coalesce(so.order_time, so.paid_at)`：驾驶舱
   `_ORDERS_SQL`、预聚合 `bi_preagg._ORDERS_SQL`、SPU ROI 的
   `_SQL_ROI_REFUND_SCOPE_DAILY` / `_SQL_ROI_ORDER_SCOPE_DAILY` / `_SQL_ROI_WINDOW`。
   `coalesce` 阻断了既有 `ix_sales_orders_paid_at(paid_at)`。
   两列在库里都是 `timestamp with time zone`，`coalesce(timestamptz,timestamptz)`
   是 IMMUTABLE 表达式，可以进索引表达式。
4. `commerce.sales_orders (shop_pk, status)`
   —— `bi_preagg._ORDERS_SQL`（`so.shop_pk = :shop_pk AND so.status = ANY(...)`）
   与 `_SQL_ROI_ORDER_SCOPE_DAILY`。既有索引只有 `(status)` 与
   `(shop_pk, order_id)`。
5. `after_sales.cases (shop_pk, status)`
   —— `_SQL_ROI_WINDOW` 与 `_SQL_ROI_UNATTRIBUTED`（`c.status IN (...) AND
   c.shop_pk = :shop_pk`）。既有索引只有 `(case_type, status)`、`(order_pk)`
   与 `(shop_pk, external_case_id)`。
6. `commerce.products_spu (shop_pk, id)`
   —— 授权目录扫描：`analytics/spu_deterioration_alert/comparison.py` 与
   `.../read.py` 按 shop_pk 过滤并 `ORDER BY ChannelProduct.id`；
   `jobs/tiktok/spu_link.py::spu_map_for_shop` 按 shop_pk 取 (id, spu_id)。
   既有唯一索引 `(shop_pk, spu_id)` 能定位但给不出 id 序。
7. `integration.raw_records (endpoint, external_id, payload_hash)`
   —— `jobs/tiktok/finance.py::_store_raw` 的去重查是这三列等值
   （`jobs/tiktok/orders.py::_store_raw` 同约定）。既有索引是
   `(endpoint, credential_id)`、`(external_id)`，覆盖不到。
8. `integration.sync_issues (job_name, issue_type, external_id) WHERE resolved_at IS NULL`
   —— `jobs/runner.py::record_sync_issue` 的去重查（未解决态）。
   既有 `ix_sync_issues_job_resolved(job_name, resolved_at)` 覆盖不到。
9. `integration.tiktok_app_credentials (shop_pk, service_id, revision)`
   —— `commerce/shop_access.py::authorized_shop_clause()` 的三层 EXISTS 里，内层
   要按 (shop_pk, service_id) 命中并取 `revision`；既有唯一索引
   `(shop_pk, service_id)` 不含 revision，仍要回表。
10. `miaoshou.purchase_prices (shop_pk, spu_id, source_purchase_at DESC) WHERE
    resolution_status = 'matched_shop' AND currency = 'CNY' AND unit_cost > 0 AND
    source_purchase_at IS NOT NULL`
   —— `reporting/purchase_cost.py::_SQL_EFFECTIVE_PURCHASE_PRICES` 的
   `dense_rank() OVER (PARTITION BY cp.id ORDER BY pp.source_purchase_at DESC)`
   需要按店+SPU 取最近一条。既有索引只有单列 (shop_pk)/(resolution_status)/
   (source_purchase_at)。
11. `integration.sync_jobs ((extra->>'shop_id'))`
   —— `api/v2/sync_status.py::_latest_attributed_job` 按
   `extra->>'shop_id' = :shop_id` 过滤；没有表达式索引时 JSONB 提取会整表扫。
   `jsonb ->> text` 是 IMMUTABLE，可作索引表达式。
12. `analytics.spu_deterioration_alerts (shop_pk, anchor_date, spu_pk)`
   —— `analytics/spu_deterioration_alert/read.py` 按 (shop_pk, anchor_date) 过滤并
   `ORDER BY spu_pk`。既有 `ix_spu_deterioration_alert_shop(shop_pk, anchor_date)`
   能定位但给不出 spu_pk 序。
13. `media.digital_human_assets (digital_human_id, created_at, id)`
   —— `media/repository.py::asset_ids_for_digital_human` 按 digital_human_id 过滤
   并 `ORDER BY created_at, id`。既有唯一索引 (digital_human_id, asset_id) 只能定位。

已丢弃（核对后不需要）：

- `integration.credentials (provider, external_account_id, service_id)`——既有唯一
  约束 `uq_credentials_provider_account(provider, external_account_id)` 已覆盖
  `load_credentials` 的查法；而 `authorized_shop_clause()` 是按主键 id 命中
  credentials，这张复合索引根本用不上。
- `runninghub.attempts (job_id, number)`——既有唯一约束
  `(job_id, number)` 完全相同，纯重复。
- `runninghub.jobs (batch_id, created_at)`——`batch_id` 过滤已被既有唯一约束
  `(batch_id, identity)` 覆盖；现有查询（`/batches/{id}/jobs`）按 JSONB 字段排序，
  不按 created_at 排序，没有查询需要这个顺序。
- `reporting.focused_spus (shop_pk, spu_id)`——主键就是 (shop_pk, spu_id)，
  另有部分索引 `ix_focused_spus_active_membership`，完全覆盖。
- `procurement.manual_product_costs (spu_pk) WHERE valid_to IS NULL`——迁移 0003
  已经建了唯一索引 `uq_manual_costs_one_open(spu_pk) WHERE valid_to IS NULL`，
  同列同谓词，再建普通索引是纯重复。coverage join 已由该索引加速。
- `commerce.products_spu` 的 trigram GIN——需要 `CREATE EXTENSION pg_trgm`，
  按红线放弃。

部署注意：

- 索引由部署流水线在重启前自动执行 `alembic upgrade head`，agent 不手动跑迁移。
- 迁移失败会让部署流水线中止（不重启服务）；修掉原因后重跑即可，已建好的索引
  会被 `IF NOT EXISTS` 跳过，INVALID 的那些由上面的自愈逻辑先删后建。
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import text

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0103_perf_query_indexes"
down_revision: str | None = "0102_bi_shop_daily_roi"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: (全限定索引名, CREATE 语句)。名字同时用于 downgrade 的 DROP 与 INVALID 自愈。
_INDEXES: tuple[tuple[str, str], ...] = (
    (
        "plugin.ix_ad_daily_seller_endpoint_day",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ad_daily_seller_endpoint_day
        ON plugin.ad_daily (seller_id, endpoint, day)
        """,
    ),
    (
        "plugin.ix_ad_daily_seller_endpoint_campaign_advertiser_product",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS
            ix_ad_daily_seller_endpoint_campaign_advertiser_product
        ON plugin.ad_daily (seller_id, endpoint, campaign_id, advertiser_id, product_id)
        """,
    ),
    (
        "commerce.ix_sales_orders_coalesce_order_time_paid_at",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_sales_orders_coalesce_order_time_paid_at
        ON commerce.sales_orders ((coalesce(order_time, paid_at)))
        """,
    ),
    (
        "commerce.ix_sales_orders_shop_status",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_sales_orders_shop_status
        ON commerce.sales_orders (shop_pk, status)
        """,
    ),
    (
        "after_sales.ix_cases_shop_status",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_cases_shop_status
        ON after_sales.cases (shop_pk, status)
        """,
    ),
    (
        "commerce.ix_channel_products_shop_id",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_channel_products_shop_id
        ON commerce.products_spu (shop_pk, id)
        """,
    ),
    (
        "integration.ix_raw_records_endpoint_external_hash",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_raw_records_endpoint_external_hash
        ON integration.raw_records (endpoint, external_id, payload_hash)
        """,
    ),
    (
        "integration.ix_sync_issues_unresolved_job_type_external",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS
            ix_sync_issues_unresolved_job_type_external
        ON integration.sync_issues (job_name, issue_type, external_id)
        WHERE resolved_at IS NULL
        """,
    ),
    (
        "integration.ix_tiktok_app_credentials_shop_service_revision",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS
            ix_tiktok_app_credentials_shop_service_revision
        ON integration.tiktok_app_credentials (shop_pk, service_id, revision)
        """,
    ),
    (
        "miaoshou.ix_miaoshou_purchase_price_shop_spu_source_at",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS
            ix_miaoshou_purchase_price_shop_spu_source_at
        ON miaoshou.purchase_prices (shop_pk, spu_id, source_purchase_at DESC)
        WHERE resolution_status = 'matched_shop'
          AND currency = 'CNY'
          AND unit_cost > 0
          AND source_purchase_at IS NOT NULL
        """,
    ),
    (
        "integration.ix_sync_jobs_extra_shop_id",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_sync_jobs_extra_shop_id
        ON integration.sync_jobs ((extra->>'shop_id'))
        """,
    ),
    (
        "analytics.ix_spu_deterioration_alert_shop_date_spu",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_spu_deterioration_alert_shop_date_spu
        ON analytics.spu_deterioration_alerts (shop_pk, anchor_date, spu_pk)
        """,
    ),
    (
        "media.ix_digital_human_assets_human_created_id",
        """
        CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_digital_human_assets_human_created_id
        ON media.digital_human_assets (digital_human_id, created_at, id)
        """,
    ),
)

_VALIDITY_SQL = (
    "SELECT indisvalid FROM pg_index "
    "WHERE indexrelid = to_regclass(:index_name)"
)


def upgrade() -> None:
    ctx = op.get_context()
    with ctx.autocommit_block():
        for index_name, create_sql in _INDEXES:
            if not ctx.as_sql:
                valid = (
                    op.get_bind()
                    .execute(text(_VALIDITY_SQL), {"index_name": index_name})
                    .scalar_one_or_none()
                )
                # 一次失败的并发构建会留下 INVALID 索引；只靠 IF NOT EXISTS
                # 部署重试时会静默保留它，planner 永远不会选中。
                if valid is False:
                    op.execute(
                        text(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}")
                    )
            op.execute(text(create_sql))


def downgrade() -> None:
    ctx = op.get_context()
    with ctx.autocommit_block():
        for index_name, _create_sql in _INDEXES:
            op.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}"))
