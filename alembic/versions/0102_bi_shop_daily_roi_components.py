"""bi_shop_daily：追加按天四个 ROI 的分子分母分量（消除日界错位）。

Revision ID: 0102_bi_shop_daily_roi_components
Revises: 0101_bi_shop_daily

背景：

- 驾驶舱 ``series`` 的四个按天 ROI 原本只能从利润引擎读，而引擎在全店口径下
  用 UTC 日界；指标表按各店本地日界落库。于是同一行的 ``net_profit`` 与
  四个 ROI 用了两套日历，每天 24 小时里错配 14 小时。
- 比值不能跨店相加，所以表里存**分子分母分量**，读侧跨店先求和再相除。
  分量口径与利润引擎 ``_formula_v10`` / 按天聚合一致。

变更（agent 不手动跑 alembic upgrade；由部署流水线在重启前执行）：

- ADD COLUMN 五个 NUMERIC(24, 6) 分量列，默认 0

读侧后果：口径版本升到 ``bi-preagg-v2``，读侧任一行版本不符即整窗回退
引擎。生产表当前 0 行且 timer 未安装，本次升版没有存量行失效、不需要回填。
"""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0102_bi_shop_daily_roi_components"
down_revision = "0101_bi_shop_daily"
branch_labels = None
depends_on = None

_TABLE = "analytics.bi_shop_daily"

# 列名 -> 含义（口径与利润引擎按天聚合一致，全部可跨店相加）：
#   roi_nc_prime_cny     净收入 − 严格全损成本（roi_real / roi_breakeven 分子）
#   roi_spend_cny        广告消耗 CNY（roi_real / ad_system_actual_roi 分母）
#   roi_cogs_kept_cny    保留货本 CNY（逐 SPU 天截断后求和，roi_breakeven 分母项）
#   roi_ad_gmv_cny       广告归因 GMV CNY（ad_system_* 分子）
#   roi_ad_max_spend_cny 广告保本可用消耗 CNY（净收入 − 全部货本，ad_system_breakeven 分母）
_COLUMNS = (
    ("roi_nc_prime_cny", "净收入减严格全损成本；roi_real / roi_breakeven 分子"),
    ("roi_spend_cny", "广告消耗 CNY；roi_real / ad_system_actual_roi 分母"),
    ("roi_cogs_kept_cny", "保留货本 CNY；逐 SPU 天截断后求和，roi_breakeven 分母项"),
    ("roi_ad_gmv_cny", "广告归因 GMV CNY；ad_system_* 分子"),
    ("roi_ad_max_spend_cny", "广告保本可用消耗 CNY；净收入减全部货本，ad_system_breakeven 分母"),
)


def upgrade() -> None:
    for column, comment in _COLUMNS:
        op.execute(
            text(
                f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS {column} "
                "NUMERIC(24, 6) NOT NULL DEFAULT 0"
            )
        )
        op.execute(
            text(
                f"COMMENT ON COLUMN {_TABLE}.{column} IS '{comment}'"
            )
        )


def downgrade() -> None:
    for column, _comment in reversed(_COLUMNS):
        op.execute(
            text(
                f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS {column}"
            )
        )
