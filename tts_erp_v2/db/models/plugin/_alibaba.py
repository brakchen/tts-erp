"""1688 采购订单、订单明细与退款表。"""


from __future__ import annotations


from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


# ── alibaba_orders ────────────────────────────────────────────────────
# 1688 买家订单头，来自 alibaba-collector 插件上报的 buyerOrderList 响应。
# 金额一律为「分」（上游口径），时间已归一化为 UTC。
class AlibabaOrder(Base):
    __tablename__ = "alibaba_orders"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "order_id", name="uq_alibaba_orders_account_order"
        ),
        Index("ix_alibaba_orders_account", "account_id"),
        Index("ix_alibaba_orders_status", "status"),
        Index("ix_alibaba_orders_created", "gmt_create"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    account_id: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str | None] = mapped_column(Text)
    status_label: Mapped[str | None] = mapped_column(Text)
    trade_status: Mapped[str | None] = mapped_column(Text)
    gmt_create: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gmt_payment: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sum_payment_cents: Mapped[int | None] = mapped_column(BigInteger)
    sum_product_payment_cents: Mapped[int | None] = mapped_column(BigInteger)
    carriage_cents: Mapped[int | None] = mapped_column(BigInteger)
    seller_info: Mapped[dict | None] = mapped_column(JSONB)
    buyer_info: Mapped[dict | None] = mapped_column(JSONB)
    order_entries: Mapped[list | None] = mapped_column(JSONB)
    raw_payload: Mapped[dict | None] = mapped_column(JSONB)
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── alibaba_order_details ─────────────────────────────────────────────
# 1688 买家订单详情，来自 mtoporderservice.queryorder 响应（data.model）。
class AlibabaOrderDetail(Base):
    __tablename__ = "alibaba_order_details"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "order_id", name="uq_alibaba_order_details_account_order"
        ),
        Index("ix_alibaba_order_details_account", "account_id"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    account_id: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[str] = mapped_column(Text, nullable=False)
    gmt_create: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gmt_payment: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gmt_goods_send: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    carriage_cents: Mapped[int | None] = mapped_column(BigInteger)
    to_area: Mapped[str | None] = mapped_column(Text)
    logistics_bill_no: Mapped[str | None] = mapped_column(Text)
    logistics_company: Mapped[str | None] = mapped_column(Text)
    out_trade_value: Mapped[str | None] = mapped_column(Text)
    buyer_login_id: Mapped[str | None] = mapped_column(Text)
    seller_info: Mapped[dict | None] = mapped_column(JSONB)
    raw_payload: Mapped[dict | None] = mapped_column(JSONB)
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── alibaba_refunds ───────────────────────────────────────────────────
# 1688 退款单，来自 RefundHallDataLineService.refundList 响应（cardBlocks）。
class AlibabaRefund(Base):
    __tablename__ = "alibaba_refunds"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "refund_id", name="uq_alibaba_refunds_account_refund"
        ),
        Index("ix_alibaba_refunds_account", "account_id"),
        Index("ix_alibaba_refunds_order", "account_id", "order_id"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    account_id: Mapped[str] = mapped_column(Text, nullable=False)
    refund_id: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[str | None] = mapped_column(Text)
    dispute_type: Mapped[str | None] = mapped_column(Text)
    title_type: Mapped[str | None] = mapped_column(Text)
    detail_url: Mapped[str | None] = mapped_column(Text)
    raw_payload: Mapped[dict | None] = mapped_column(JSONB)
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
