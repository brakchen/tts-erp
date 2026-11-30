"""plugin.ad_coverage_daily：广告覆盖查询用瘦表

背景：

- campaign-level 覆盖（尤其 campaign_opt_log_list）原先每次查询都对
  plugin.ad_raw_log.response_body 做 LATERAL/JSON 解析，慢查询常到数秒到数十秒
- 覆盖真正用到的只有：有没有 logs 键、有没有旧格式 table 数组、logs 里每个 id
- 本表按店铺、广告户、endpoint、计划、kind、天落一行；ad_raw_log 仍只做归档，
  不在其上加业务列，也不把加 ad_raw_log 索引当作修复

设计：

- 字段语义与现码 SQL_COVERAGE_DAILY_RAW 一致，见
  tts_erp_v2/plugin/ads/coverage.py
- campaign_id 在 raw 表可空。本表 campaign_id TEXT NOT NULL DEFAULT ''，
  唯一键 (seller_id, advertiser_id, endpoint, campaign_id, kind, day)
  用空字符串代替 NULL，避免 PostgreSQL UNIQUE 允许多个 NULL
- day、kind 非空（覆盖按天；无 day/kind 的归档不入本表）
- 写路径没有开关：合并后必须先 alembic upgrade 0081_ad_coverage_daily，
  再部署带写路径的 API。若先部署后迁移，dumps 会因瘦表不存在而失败。
  部署 API 时不要设 TTS_ERP_AD_COVERAGE_READ_SOURCE。
- 读路径默认仍走 ad_raw_log；回填完成并核对后再把
  TTS_ERP_AD_COVERAGE_READ_SOURCE=ad_coverage_daily 并重启 API，以免漏算覆盖
- 回填脚本：scripts/oneoff_backfill_ad_coverage_daily.py（不要在本迁移里跑回填）

变更（prod-shape dbname 需 ``ALLOW_PROD_DESTRUCTIVE=1``；
由 ``alembic/env.py`` 中央 guard 拦截；agent 不自动跑 alembic upgrade）：

- CREATE TABLE IF NOT EXISTS plugin.ad_coverage_daily
- UNIQUE uq_ad_coverage_daily
- INDEX idx_ad_coverage_daily_coverage（读路径过滤前缀，不含 campaign_id）
- updated_at 触发器挂 public.fn_touch_updated_at()

downgrade DROP 该表。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0081_ad_coverage_daily"
down_revision: str | None = "0080_buy_assistant_refunds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS plugin.ad_coverage_daily (
            id                       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            seller_id                TEXT NOT NULL,
            advertiser_id            TEXT NOT NULL,
            endpoint                 TEXT NOT NULL,
            campaign_id              TEXT NOT NULL DEFAULT '',
            kind                     TEXT NOT NULL,
            day                      DATE NOT NULL,
            payload_has_logs_key     BOOLEAN NOT NULL,
            payload_has_table        BOOLEAN NOT NULL,
            payload_logs_is_array    BOOLEAN NOT NULL,
            expected_log_ids         TEXT[] NOT NULL DEFAULT '{}'::text[],
            created_at               TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at               TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_ad_coverage_daily UNIQUE (
                seller_id, advertiser_id, endpoint, campaign_id, kind, day
            )
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_ad_coverage_daily_coverage "
        "ON plugin.ad_coverage_daily "
        "(seller_id, advertiser_id, endpoint, kind, day);"
    )
    op.execute(
        "CREATE OR REPLACE TRIGGER trg_plugin_ad_coverage_daily_touch "
        "BEFORE UPDATE ON plugin.ad_coverage_daily FOR EACH ROW "
        "EXECUTE FUNCTION public.fn_touch_updated_at()"
    )
    op.execute(
        "COMMENT ON TABLE plugin.ad_coverage_daily IS "
        "'广告覆盖查询瘦表：入库时固化 response_body 中的 logs/table/log id，"
        "读覆盖不再解析 ad_raw_log JSON。campaign_id 空值存空字符串。'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS plugin.ad_coverage_daily;")
