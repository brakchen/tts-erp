"""退役 plugin.ad_today —— DROP TABLE

Revision ID: 0109_retire_ad_today
Revises: 0108_sync_status_lights
Create Date: 2026-12-12

背景（2026-12-12 chore/retire-ad-today）：

- ``plugin.ad_today`` 是 v4 协议的「今天实时表」，设计上由插件 30s 刷新、
  跨天固化进 ``plugin.ad_daily``。插件端早已停止上报 kind=today：
  生产最后写入 2026-09-19，表内仅 09-13 ~ 09-19 共 2798 行历史残留。
- 读侧已全部摘除（同一 PR）：驾驶舱广告花费只读 ``plugin.ad_daily``
  （``analytics/shop_comparison.py`` ``_AD_DAYS``）、同步进度只看
  ``AdDaily``（``api/v2/sync_status.py``）、管理清库清单移除该表
  （``api/v2/admin.py``）；``AdToday`` ORM 模型删除。
- 写侧：``upsert_today_rows`` 改为只归档 ``plugin.ad_raw_log``（kind=today
  原始报文仍留档），不再写结构化表，返回 0 —— 与 campaign-level endpoint
  既有行为一致。
- ``pg_depend`` 语义上无下游依赖：表无 FK、无视图/触发器消费者。

备份（回滚材料，本迁移不重建数据）：
- 生产机 ``/root/backups/plugin_ad_today_20261211_1758.csv.gz``
  （2798 行数据，CSV；结构定义见 git 历史中的 ``alembic/base_schema.sql``
  与模型 ``AdToday``）
- 原始报文仍在 ``plugin.ad_raw_log``（kind='today'），数据可从归档重建。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0109_retire_ad_today"
down_revision: str | None = "0108_sync_status_lights"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # pi-lens-ignore: sql-injection — 字面量 DDL，无插值、无外部输入
    op.execute("DROP TABLE IF EXISTS plugin.ad_today")


def downgrade() -> None:
    """本迁移删除的是真实数据，DDL 无法逆 —— 回滚走备份。

    回滚步骤：
      1. 从 git 历史（本迁移之前）取 ``alembic/base_schema.sql`` 中
         ``plugin.ad_today`` 的 CREATE TABLE 定义重建空表；
      2. ``zcat /root/backups/plugin_ad_today_20261211_1758.csv.gz | \\
         psql -c "\\copy plugin.ad_today FROM STDIN WITH (FORMAT csv, HEADER true)"``
      3. ``alembic stamp 0108_sync_status_lights``
    """
    raise RuntimeError(
        "本迁移刻意不提供 DDL 级回滚：plugin.ad_today 的数据已删除。"
        "请从 git 历史重建表结构后，用生产机 "
        "/root/backups/plugin_ad_today_20261211_1758.csv.gz 恢复数据，"
        "再执行 alembic stamp 0108_sync_status_lights。"
    )
