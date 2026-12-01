"""publishing.daily_device_bindings：店铺与店机设备的权威绑定表

背景：

- serial→店铺绑定此前只在执行节点侧声明（node_setup planner 配置 /
  tk-auto-post-video store_routes），后端只冻结调用方提交的
  accountsSnapshot，节点配置写错会被后端接受并冻结进当天批次
- 本表把绑定收归服务端：device_serial（硬件 ro.serialno，不是设备恰好
  应答的网络地址）→ commerce.shops；一店多机，一台设备同一时刻只绑定
  一个店铺

强制点（随本表部署的代码路径）：

- POST /v2/daily-video/plans/preview 与 /batches 在建批前校验
  accountsSnapshot 中每个 deviceSerial 必须已绑定、enabled 且属于本
  shopPk，否则 DEVICE_NOT_BOUND_TO_SHOP（422）；绑定表查不到即拒绝
- POST /v2/daily-video/executor-grants 校验 resources 中每个
  device:<serial> 的绑定店铺 ∈ shopPks，否则 GRANT_SCOPE_INCONSISTENT
- 已冻结批次的 snapshot 不受换绑影响；设备退役走 enabled=false，
  不物理删除，保留审计

变更（prod-shape dbname 需 ``ALLOW_PROD_DESTRUCTIVE=1``；
由 ``alembic/env.py`` 中央 guard 拦截；agent 不自动跑 alembic upgrade）：

- CREATE TABLE IF NOT EXISTS publishing.daily_device_bindings
- UNIQUE uq_daily_device_binding_machine (shop_pk, machine_index)
- CHECK serial 格式 ^[A-Za-z0-9]{4,64}$（排除 host:port 网络地址形式）
- CHECK machine_index >= 1
- updated_at 触发器挂 public.fn_touch_updated_at()

downgrade DROP 该表。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0082_daily_device_bindings"
down_revision: str | None = "0081_ad_coverage_daily"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS publishing.daily_device_bindings (
            device_serial  TEXT PRIMARY KEY,
            shop_pk        BIGINT NOT NULL REFERENCES commerce.shops(id) ON DELETE RESTRICT,
            machine_label  TEXT NOT NULL,
            machine_index  INTEGER NOT NULL,
            enabled        BOOLEAN NOT NULL DEFAULT TRUE,
            version        INTEGER NOT NULL DEFAULT 1,
            created_by     TEXT NOT NULL,
            updated_by     TEXT NOT NULL,
            created_at     TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at     TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_daily_device_binding_machine UNIQUE (shop_pk, machine_index),
            CONSTRAINT daily_device_binding_serial_check
                CHECK (device_serial ~ '^[A-Za-z0-9]{4,64}$'),
            CONSTRAINT daily_device_binding_index_check
                CHECK (machine_index >= 1)
        );
        """
    )
    op.execute(
        "CREATE OR REPLACE TRIGGER trg_publishing_daily_device_bindings_touch "
        "BEFORE UPDATE ON publishing.daily_device_bindings FOR EACH ROW "
        "EXECUTE FUNCTION public.fn_touch_updated_at()"
    )
    op.execute(
        "COMMENT ON TABLE publishing.daily_device_bindings IS "
        "'店铺与店机设备的权威绑定：device_serial 为硬件 ro.serialno（非网络地址），"
        "一店多机；建批与执行授权按本表校验，换绑/退役不删行。'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS publishing.daily_device_bindings;")
