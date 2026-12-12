"""飞书通知渠道共享配置键 + 售后告警键去掉 webhook 字段。

- 播种运行配置键 ``notification.feishu.v1``（默认空草稿、未发布）：飞书通知
  专用 KV，键是通知类型（如 ``afterSalesReasonAlert``），值是
  ``{"url": 机器人 webhook, "signKey": 签名密钥(可选)}``，明文保存
  （运行配置读写均要求 readwrite 角色）。
- ``after_sales.reason_alert.v1`` 的 schema/草稿去掉 ``webhookUrlRef`` /
  ``signingSecretRef``：渠道改由 ``notification.feishu.v1`` 按类型提供。
  该键若仍有旧形状的已发布 revision，新版读取会因未知字段记
  config_invalid 跳过，重新发布一次新形状草稿即恢复。
"""

from __future__ import annotations

import json

from sqlalchemy import text

from alembic import op

revision: str = "0109_feishu_notify_channels"
down_revision: str | None = "0108_sync_status_lights"
branch_labels = None
depends_on = None

_CHANNELS_KEY = "notification.feishu.v1"
_ALERT_KEY = "after_sales.reason_alert.v1"


def _channels_schema() -> dict[str, object]:
    return {
        "title": "飞书通知渠道",
        "description": (
            "飞书自定义机器人 webhook 按通知类型维护的 KV：键是通知类型"
            "（如 afterSalesReasonAlert），值是 {url, signKey?}。"
            "url/signKey 明文保存，仅 readwrite 角色可见可改。"
        ),
        "type": "object",
        "additionalProperties": True,
    }


def _alert_schema() -> dict[str, object]:
    return {
        "title": "售后原因飞书通知",
        "description": (
            "SPU 售后原因命中飞书通知。reasonCodes 命中 cases.reason_code "
            "（不区分大小写精确匹配）；hitThreshold 为 (SPU,原因) 累计命中几次"
            "发送一条；maxSendsPerDay 为 (SPU,原因) 每日（UTC+7）最多发送条数。"
            "飞书渠道由 notification.feishu.v1 的 afterSalesReasonAlert "
            "类型提供。"
        ),
        "type": "object",
        "additionalProperties": False,
        "required": ["enabled", "reasonCodes", "hitThreshold", "maxSendsPerDay"],
        "properties": {
            "enabled": {"type": "boolean"},
            "reasonCodes": {
                "type": "array",
                "minItems": 1,
                "maxItems": 50,
                "items": {"type": "string", "minLength": 1, "maxLength": 128},
            },
            "hitThreshold": {"type": "integer", "minimum": 1, "maximum": 1000},
            "maxSendsPerDay": {"type": "integer", "minimum": 1, "maximum": 100},
        },
    }


def _alert_schema_v107() -> dict[str, object]:
    """0107 播种的旧 schema，仅用于 downgrade 还原。"""
    schema = _alert_schema()
    schema["description"] = (
        "SPU 售后原因命中飞书通知。reasonCodes 命中 cases.reason_code "
        "（不区分大小写精确匹配）；hitThreshold 为 (SPU,原因) 累计命中几次"
        "发送一条；maxSendsPerDay 为 (SPU,原因) 每日（UTC+7）最多发送条数。"
        "webhookUrlRef/signingSecretRef 为 secret:// 引用。"
    )
    schema["properties"]["webhookUrlRef"] = {  # type: ignore[index]
        "type": "string",
        "format": "secret-reference",
    }
    schema["properties"]["signingSecretRef"] = {  # type: ignore[index]
        "type": "string",
        "format": "secret-reference",
    }
    return schema


def upgrade() -> None:
    # pi-lens-ignore: python-sql-injection
    op.execute(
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
        ).bindparams(
            config_key=_CHANNELS_KEY,
            display_name="飞书通知渠道",
            json_schema=json.dumps(_channels_schema(), ensure_ascii=False),
            draft_payload="{}",
        )
    )
    # pi-lens-ignore: python-sql-injection
    op.execute(
        text(
            """
            UPDATE config.runtime_config_items
            SET json_schema = CAST(:json_schema AS jsonb),
                draft_payload = draft_payload - 'webhookUrlRef'
                                          - 'signingSecretRef'
            WHERE config_key = :config_key
            """
        ).bindparams(
            config_key=_ALERT_KEY,
            json_schema=json.dumps(_alert_schema(), ensure_ascii=False),
        )
    )


def downgrade() -> None:
    # pi-lens-ignore: python-sql-injection
    op.execute(
        text("DELETE FROM config.runtime_config_items WHERE config_key = :key")
        .bindparams(key=_CHANNELS_KEY)
    )
    # 还原旧 schema；草稿中已删除的 webhook 字段无法恢复，需要时重新编辑草稿。
    # pi-lens-ignore: python-sql-injection
    op.execute(
        text(
            """
            UPDATE config.runtime_config_items
            SET json_schema = CAST(:json_schema AS jsonb)
            WHERE config_key = :config_key
            """
        ).bindparams(
            config_key=_ALERT_KEY,
            json_schema=json.dumps(_alert_schema_v107(), ensure_ascii=False),
        )
    )
