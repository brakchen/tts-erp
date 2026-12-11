"""定时任务亮灯阈值：播种运行配置键 ``sync.status_lights.v1``。

2026-12-11 用户要求：亮灯时长不再硬编码，经「运行配置」页维护。
播种为草稿（published_version=NULL），未发布前读取侧回退代码默认值
（与种子载荷相同），行为不变；运维在「运行配置」页发布后即生效。

消费方：``tts_erp_v2.sync_worker.status_lights`` → ``api.v2.sync_status``
（/v2/sync/status、/v2/sync/jobs、/v2/sync/freshness、/v2/sync/freshness-overview）。
"""

from __future__ import annotations

import json

from sqlalchemy import text

from alembic import op

revision: str = "0108_sync_status_lights"
down_revision: str | None = "0107_after_sales_reason_alert"
branch_labels = None
depends_on = None

_CONFIG_KEY = "sync.status_lights.v1"

_SEED_PAYLOAD = {
    "cycleWarnThreshold": 1,
    "cycleCritThreshold": 2,
    "defaultStaleHours": 48,
    "adStatusStaleHours": 2,
    "afterSalesStaleHours": 12,
}


def _config_schema() -> dict[str, object]:
    return {
        "title": "定时任务亮灯阈值",
        "description": (
            "同步健康判灯阈值。cycleWarnThreshold/cycleCritThreshold 为落后周期数："
            "距最近一次运行超过 cycleWarnThreshold 个调度周期亮黄灯、超过 "
            "cycleCritThreshold 个亮红灯（控制台数据同步状态表、驾驶舱订单/汇率）。"
            "defaultStaleHours 为通用 staleness 小时数（广告消耗、SPU ROI 页头四源）；"
            "adStatusStaleHours 为广告状态（plugin.ad_campaigns 快照）专用；"
            "afterSalesStaleHours 为售后（tiktok.after_sales）专用，"
            "距最近一次成功超过该小时数即滞后。"
        ),
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "cycleWarnThreshold": {"type": "integer", "minimum": 1, "maximum": 100},
            "cycleCritThreshold": {"type": "integer", "minimum": 1, "maximum": 100},
            "defaultStaleHours": {"type": "integer", "minimum": 1, "maximum": 720},
            "adStatusStaleHours": {"type": "integer", "minimum": 1, "maximum": 720},
            "afterSalesStaleHours": {"type": "integer", "minimum": 1, "maximum": 720},
        },
    }


def _seed_runtime_config(connection) -> None:
    # pi-lens-ignore: python-sql-injection
    connection.execute(
        text(
            """
            INSERT INTO config.runtime_config_items
                (config_key, display_name, json_schema, draft_payload,
                 draft_rollout, draft_version, published_version)
            VALUES
                (:config_key, :display_name,
                 CAST(:json_schema AS jsonb), CAST(:draft_payload AS jsonb),
                 '[]'::jsonb, 1, NULL)
            ON CONFLICT (config_key) DO NOTHING
            """
        ),
        {
            "config_key": _CONFIG_KEY,
            "display_name": "定时任务亮灯阈值",
            "json_schema": json.dumps(_config_schema(), ensure_ascii=False),
            "draft_payload": json.dumps(_SEED_PAYLOAD, ensure_ascii=False),
        },
    )


def upgrade() -> None:
    _seed_runtime_config(op.get_bind())


def downgrade() -> None:
    op.execute(
        text("DELETE FROM config.runtime_config_items WHERE config_key = :key"),
        {"key": _CONFIG_KEY},
    )
