"""buy_assistant_suppliers：身份键改为稳定卖家身份（数字 userId 或店铺登录名）

背景：

- 1688 图搜结果页的自然结果卡，``data-renderkey`` 形如
  ``1_3_normal_aijockjock_1046755512150``，只有店铺登录名，解析不出
  数字 seller_user_id；buy-assistant 1.14.2 起这类卡片同样上报支揽率，
  原表 seller_user_id NOT NULL + 唯一键会拒绝入库
- 广告位卡的 ``seller_member_id`` 形如 ``b2b-{userId}{5位后缀}``，后缀只作
  参考（0089 已按“原始串”处理，不保证稳定）；登录名则稳定
- 因此身份键取「有数字 userId 用 userId，否则用 memberId」：
  ``seller_identity = 'user:<userId>' | 'member:<login>'``（生成列 + 唯一索引），
  既保持广告位记录仍是一 sellerUserId 一行，也让登录名记录可入库
- 同一店铺可能出现登录名 / ``b2b-...`` 两行，查询侧按店铺名取最新一行
  （repository.list_suppliers_by_names），存储层不强行合并

变更（prod-shape dbname 需 ``ALLOW_PROD_DESTRUCTIVE=1``；由
``alembic/env.py`` 中央 guard 拦截；agent 不自动跑 alembic upgrade）：

- 删除唯一约束 uq_buy_assistant_suppliers_user
- seller_user_id 改为可空（现有 CHECK 对 NULL 自动放行，保持不变）
- seller_member_id 用 seller_user_id 回填后置为 NOT NULL
- 新增生成列 seller_identity 与唯一索引 uq_buy_assistant_suppliers_identity

对应代码侧 commit（同一 lane 同时改）：

- tts_erp_v2/db/models/plugin.py: BuyAssistantSupplier 身份列
- tts_erp_v2/plugin/buy_assistant/repository.py: 按身份列 upsert、
  查询按店铺名去重、memberId 后缀漂移静默跟随
- tts_erp_v2/api/v2/buy_assistant.py: sellerUserId 可空、memberId 必填
- docs/schema/schema_tts_erp.sql / docs/api/external-api.md 同步
- tests/api/test_buy_assistant_suppliers.py: 登录名身份与后缀漂移用例

downgrade 会删除 seller_user_id 为空的登录名记录并去掉生成列（降级部署不跑
迁移，见 docs/guides/agent-safety.md §3），随后恢复原唯一键与非空约束。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0092_buy_assistant_supplier_identity"
down_revision: str | None = "0091_ad_observation_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IDENTITY_EXPR = (
    "CASE WHEN seller_user_id IS NOT NULL THEN 'user:' || seller_user_id "
    "ELSE 'member:' || seller_member_id END"
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE plugin.buy_assistant_suppliers "
        "DROP CONSTRAINT IF EXISTS uq_buy_assistant_suppliers_user;"
    )
    op.execute(
        """
        UPDATE plugin.buy_assistant_suppliers
           SET seller_member_id = seller_user_id
         WHERE seller_member_id IS NULL;
        """
    )
    op.execute(
        "ALTER TABLE plugin.buy_assistant_suppliers "
        "ALTER COLUMN seller_user_id DROP NOT NULL;"
    )
    op.execute(
        "ALTER TABLE plugin.buy_assistant_suppliers "
        "ALTER COLUMN seller_member_id SET NOT NULL;"
    )
    op.execute(
        f"ALTER TABLE plugin.buy_assistant_suppliers "
        f"ADD COLUMN seller_identity TEXT GENERATED ALWAYS AS ({_IDENTITY_EXPR}) STORED NOT NULL;"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_buy_assistant_suppliers_identity "
        "ON plugin.buy_assistant_suppliers (seller_identity);"
    )
    op.execute(
        "COMMENT ON COLUMN plugin.buy_assistant_suppliers.seller_user_id IS "
        "'1688 卖家数字 userId；仅广告位卡（b2b-...）可解析，自然结果卡为空'"
    )
    op.execute(
        "COMMENT ON COLUMN plugin.buy_assistant_suppliers.seller_member_id IS "
        "'1688 卖家上报的原始 memberId：b2b-{userId}{5位后缀} 或店铺登录名；后缀可能变化，仅作参考'"
    )
    op.execute(
        "COMMENT ON COLUMN plugin.buy_assistant_suppliers.seller_identity IS "
        "'稳定身份键：有数字 userId 用 user:<userId>，否则 member:<登录名>'"
    )


def downgrade() -> None:
    # 登录名记录没有数字 userId，无法满足旧的非空约束，只能丢弃。
    op.execute(
        "DELETE FROM plugin.buy_assistant_suppliers WHERE seller_user_id IS NULL;"
    )
    op.execute(
        "DROP INDEX IF EXISTS plugin.uq_buy_assistant_suppliers_identity;"
    )
    op.execute(
        "ALTER TABLE plugin.buy_assistant_suppliers DROP COLUMN IF EXISTS seller_identity;"
    )
    # 换键后同一 seller_user_id 可能对应多个 memberId（b2b 后缀不同），
    # 旧唯一键要求一个 userId 一行，保留最近更新的一行。
    op.execute(
        """
        DELETE FROM plugin.buy_assistant_suppliers a
         USING plugin.buy_assistant_suppliers b
         WHERE a.seller_user_id = b.seller_user_id
           AND (a.updated_at < b.updated_at
                OR (a.updated_at = b.updated_at AND a.id < b.id));
        """
    )
    op.execute(
        "ALTER TABLE plugin.buy_assistant_suppliers "
        "ALTER COLUMN seller_user_id SET NOT NULL;"
    )
    op.execute(
        "ALTER TABLE plugin.buy_assistant_suppliers "
        "ADD CONSTRAINT uq_buy_assistant_suppliers_user UNIQUE (seller_user_id);"
    )
    op.execute(
        "ALTER TABLE plugin.buy_assistant_suppliers "
        "ALTER COLUMN seller_member_id DROP NOT NULL;"
    )
    op.execute(
        "COMMENT ON COLUMN plugin.buy_assistant_suppliers.seller_user_id IS NULL"
    )
    op.execute(
        "COMMENT ON COLUMN plugin.buy_assistant_suppliers.seller_member_id IS NULL"
    )
