"""publishing.daily_device_bindings：软删除列 + 机号部分唯一索引。

背景：

- 设备绑定页需要批量删除，但本表是店铺↔店机的服务端权威绑定，行同时是
  换绑与退役的审计事实，不物理删除（0082 的设计约束不变）。
- 软删除用 ``deleted_at`` 表达：行保留，但退出管理页列表、执行授权校验、
  领取建活和远程操控准入。
- 原 ``UNIQUE(shop_pk, machine_index)`` 是整表约束，退役行会永久占用机号，
  删掉旧设备后新设备无法接同一机号。改为 ``WHERE deleted_at IS NULL`` 的
  部分唯一索引后，软删除立即释放机号。

强制点（随本迁移部署的代码路径）：

- GET ``/v2/daily-video/device-bindings`` 只返回 ``deleted_at IS NULL`` 的行
- POST ``/v2/daily-video/device-bindings/batch-delete`` 写 ``deleted_at``、
  ``enabled=false``、``version+1``，并逐行写 ``device.binding_deleted`` 审计事件
- PUT ``/device-bindings/{serial}`` 对已删除序列号按"新建"语义复活
  （``expectedVersion=0``），版本继续递增；机号占用查询排除已删除行
- ``repository.device_binding_map``（执行授权与领取准入）和
  ``device_control._binding``（``DEVICE_NOT_BOUND``）都排除已删除行

软删除可逆、行与审计保留，不执行 DELETE/TRUNCATE/DROP，因此不调用
``api.deps.require_destructive_guard``（与同模块 ``void_batch`` 的软删除一致）；
加该 guard 会让生产库的日常删除直接 403。

变更（agent 不手动跑 alembic upgrade；由部署流水线在重启前执行）：

- ADD COLUMN ``deleted_at TIMESTAMP WITH TIME ZONE``
- DROP CONSTRAINT ``uq_daily_device_binding_machine``
- CREATE UNIQUE INDEX ``uq_daily_device_binding_machine (shop_pk, machine_index)
  WHERE deleted_at IS NULL``

downgrade 先删索引与列，再重建整表唯一约束；若软删除已造成同一
``(shop_pk, machine_index)`` 的重复，重建会显式失败，需人工决定保留哪一行，
不静默丢弃审计行。
"""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "0099_daily_device_soft_delete"
down_revision = "0098_bi_cockpit_page"
branch_labels = None
depends_on = None

UPGRADE = (
    (
        "ALTER TABLE publishing.daily_device_bindings "
        "ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP WITH TIME ZONE"
    ),
    (
        "ALTER TABLE publishing.daily_device_bindings "
        "DROP CONSTRAINT IF EXISTS uq_daily_device_binding_machine"
    ),
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_daily_device_binding_machine "
        "ON publishing.daily_device_bindings (shop_pk, machine_index) "
        "WHERE deleted_at IS NULL"
    ),
    (
        "COMMENT ON COLUMN publishing.daily_device_bindings.deleted_at IS "
        "'软删除时间；非空表示绑定退出列表、准入与机号占用，行保留审计'"
    ),
)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(text(statement))


def downgrade() -> None:
    op.execute(text("DROP INDEX IF EXISTS publishing.uq_daily_device_binding_machine"))
    op.execute(text(
        "ALTER TABLE publishing.daily_device_bindings DROP COLUMN IF EXISTS deleted_at"
    ))
    op.execute(text(
        "ALTER TABLE publishing.daily_device_bindings "
        "ADD CONSTRAINT uq_daily_device_binding_machine UNIQUE (shop_pk, machine_index)"
    ))
