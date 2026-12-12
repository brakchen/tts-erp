"""售后原因告警店铺级兜底：reason_alert_sends.spu_pk 放行 NULL。

归不到 SPU 的售后案例按 (店铺, 原因) 分组监控，台账行以 ``spu_pk``
NULL 表示店铺级组。已有 sent/failed 行的 spu_pk 保持原值。
downgrade 前需确保表中没有 spu_pk 为 NULL 的行。
"""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision: str = "0111_reason_alert_shop_level"
down_revision: str | None = "0110_feishu_notify_channels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        text(
            "ALTER TABLE after_sales.reason_alert_sends "
            "ALTER COLUMN spu_pk DROP NOT NULL"
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            "ALTER TABLE after_sales.reason_alert_sends "
            "ALTER COLUMN spu_pk SET NOT NULL"
        )
    )
