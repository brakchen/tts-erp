"""售后原因飞书通知：案例人工处理标注 + 发送台账 + 运行配置播种。

- ``after_sales.cases`` 增加 ``handled_at`` / ``handled_by`` 人工标注列
  （售后管理页"已处理"标记；纯标注，不触碰任何同步写入的源事实字段）。
- 新表 ``after_sales.reason_alert_sends``：每次飞书通知的台账
  （sent/failed），驱动"命中几次发送"与"每日上限"的去重计数。
- 新表 ``after_sales.reason_alert_send_cases``：台账与案例的多对多关联，
  已通知案例不再重复计入命中。
- 播种运行配置键 ``after_sales.reason_alert.v1``（默认 enabled=false，
  webhook 以 secret:// 引用，经"运行配置"页维护）。
"""

from __future__ import annotations

import json

from sqlalchemy import text

from alembic import op

revision: str = "0107_after_sales_reason_alert"
down_revision: str | None = "0106_after_sales_page"
branch_labels = None
depends_on = None

_CONFIG_KEY = "after_sales.reason_alert.v1"

# 注意：本仓库运行配置的 JSON Schema 子集不支持 string|null 联合类型，
# 可选字段（signingSecretRef）只能缺省不能为 null，seed 草稿不携带该键。
_SEED_PAYLOAD = {
    "enabled": False,
    "webhookUrlRef": "secret://after-sales-feishu-webhook",
    "reasonCodes": [
        "ecom_reason_not_as_described",
        "ecom_reason_size_issue",
    ],
    "hitThreshold": 3,
    "maxSendsPerDay": 1,
}


def _config_schema() -> dict[str, object]:
    return {
        "title": "售后原因飞书通知",
        "description": (
            "SPU 售后原因命中飞书通知。reasonCodes 命中 cases.reason_code "
            "（不区分大小写精确匹配）；hitThreshold 为 (SPU,原因) 累计命中几次"
            "发送一条；maxSendsPerDay 为 (SPU,原因) 每日（UTC+7）最多发送条数。"
            "webhookUrlRef/signingSecretRef 为 secret:// 引用。"
        ),
        "type": "object",
        "additionalProperties": False,
        "required": ["enabled", "reasonCodes", "hitThreshold", "maxSendsPerDay"],
        "properties": {
            "enabled": {"type": "boolean"},
            "webhookUrlRef": {
                "type": "string",
                "format": "secret-reference",
            },
            "signingSecretRef": {
                "type": "string",
                "format": "secret-reference",
            },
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
            "display_name": "售后原因飞书通知",
            "json_schema": json.dumps(_config_schema(), ensure_ascii=False),
            "draft_payload": json.dumps(_SEED_PAYLOAD, ensure_ascii=False),
        },
    )


def upgrade() -> None:
    op.execute(
        text(
            """
            ALTER TABLE after_sales.cases
                ADD COLUMN IF NOT EXISTS handled_at TIMESTAMPTZ,
                ADD COLUMN IF NOT EXISTS handled_by TEXT
            """
        )
    )
    op.execute(
        text(
            """
            CREATE TABLE after_sales.reason_alert_sends (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                shop_pk BIGINT NOT NULL
                    REFERENCES commerce.shops (id) ON DELETE RESTRICT,
                spu_pk BIGINT NOT NULL
                    REFERENCES commerce.products_spu (id) ON DELETE RESTRICT,
                reason_code TEXT NOT NULL,
                hit_count INTEGER NOT NULL,
                status TEXT NOT NULL
                    CHECK (status IN ('sent', 'failed')),
                error TEXT,
                config_version INTEGER,
                sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    )
    op.execute(
        text(
            """
            CREATE TABLE after_sales.reason_alert_send_cases (
                send_id BIGINT NOT NULL
                    REFERENCES after_sales.reason_alert_sends (id)
                    ON DELETE CASCADE,
                case_id BIGINT NOT NULL
                    REFERENCES after_sales.cases (id) ON DELETE RESTRICT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (send_id, case_id)
            )
            """
        )
    )
    op.execute(
        text(
            """
            CREATE INDEX ix_reason_alert_sends_key_day
            ON after_sales.reason_alert_sends (spu_pk, reason_code, sent_at)
            """
        )
    )
    # updated_at 触发器 —— 全库 v2 表统一约定（trg_<schema>_<table>_touch）。
    op.execute(
        "CREATE OR REPLACE TRIGGER trg_after_sales_reason_alert_sends_touch "
        "BEFORE UPDATE ON after_sales.reason_alert_sends FOR EACH ROW "
        "EXECUTE FUNCTION public.fn_touch_updated_at()"
    )
    op.execute(
        "CREATE OR REPLACE TRIGGER trg_after_sales_reason_alert_send_cases_touch "
        "BEFORE UPDATE ON after_sales.reason_alert_send_cases FOR EACH ROW "
        "EXECUTE FUNCTION public.fn_touch_updated_at()"
    )
    _seed_runtime_config(op.get_bind())


def downgrade() -> None:
    op.execute(text("DROP TABLE IF EXISTS after_sales.reason_alert_send_cases"))
    op.execute(text("DROP TABLE IF EXISTS after_sales.reason_alert_sends"))
    op.execute(
        text(
            """
            ALTER TABLE after_sales.cases
                DROP COLUMN IF EXISTS handled_at,
                DROP COLUMN IF EXISTS handled_by
            """
        )
    )
    op.execute(
        text("DELETE FROM config.runtime_config_items WHERE config_key = :key"),
        {"key": _CONFIG_KEY},
    )
