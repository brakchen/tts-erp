"""buy-assistant 支揽率供应商台账表。"""


from __future__ import annotations


from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


# ── buy_assistant_suppliers ─────────────────────────────────────────
# buy-assistant 插件「支揽率」供应商台账：插件在 1688 图搜结果页
# 点「支揽率」按钮后上报详情页 shopcard 数据，全站共享一份；
# seller_identity 是稳定身份键（有数字 userId 用 user:<userId>，否则
# member:<店铺登录名>），seller_member_id 是上报原始串（b2b 后缀可能变化）。
# 支揽率数据 7 天有效：updated_at 超过 7 天未刷新的行由定时任务软删
# （deleted_at 非空），插件重新上报同一身份时自动复活。
class BuyAssistantSupplier(Base):
    __tablename__ = "buy_assistant_suppliers"
    __table_args__ = (
        Index(
            "uq_buy_assistant_suppliers_identity",
            "seller_identity",
            unique=True,
        ),
        CheckConstraint(
            "seller_user_id ~ '^[0-9]+$'",
            name="ck_buy_assistant_suppliers_user_digits",
        ),
        CheckConstraint(
            "length(shop_name) BETWEEN 1 AND 128",
            name="ck_buy_assistant_suppliers_shop_name_length",
        ),
        Index(
            "ix_buy_assistant_suppliers_shop_name",
            "shop_name",
        ),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    seller_user_id: Mapped[str | None] = mapped_column(Text)
    seller_member_id: Mapped[str] = mapped_column(Text, nullable=False)
    seller_identity: Mapped[str] = mapped_column(
        Text,
        Computed(
            "CASE WHEN seller_user_id IS NOT NULL THEN 'user:' || seller_user_id "
            "ELSE 'member:' || seller_member_id END",
            persisted=True,
        ),
    )
    shop_name: Mapped[str] = mapped_column(Text, nullable=False)
    last_offer_id: Mapped[str | None] = mapped_column(Text)
    zhil_rate: Mapped[str] = mapped_column(Text, nullable=False)
    shop_data: Mapped[list | None] = mapped_column(JSONB)
    created_by: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("''")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ── buy_assistant_supplier_logs ─────────────────────────────────────
# 供应商数据刷新日志：zhil_rate / shop_name / shop_data 任一变化时
# 记录变更前后快照（创建不写日志）。
class BuyAssistantSupplierLog(Base):
    __tablename__ = "buy_assistant_supplier_logs"
    __table_args__ = (
        Index(
            "ix_buy_assistant_supplier_logs_supplier",
            "supplier_id",
        ),
        Index(
            "ix_buy_assistant_supplier_logs_created",
            text("created_at DESC"),
        ),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    supplier_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("plugin.buy_assistant_suppliers.id", ondelete="CASCADE"),
        nullable=False,
    )
    before_data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    after_data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    changed_by: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("''")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
