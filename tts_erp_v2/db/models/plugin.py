"""plugin.* — Chrome 插件 dump 解析后的结构化业务表（10 张）。

订单/物流/结算（7 张）：
  orders + order_lines + shipments + tracking_events
  + settlements + settlement_details

售后（2 张，2026-09-13 feat/after-sales-table 建）：
  after_sales + after_sale_items

广告消耗 + 插件日志（2026-09-11 由 analytics schema 并入；
ad_today 于 2026-12-12 chore/retire-ad-today 退役 DROP）：
  ad_daily + ad_raw_log + plugin_logs

buy-assistant 退款管理台账（1 张，2026-11-30 feat/buy-assistant-refunds 建）：
  buy_assistant_refunds

buy-assistant 支揽率供应商台账（2 张，2026-12-03 feat/buy-assistant-suppliers 建）：
  buy_assistant_suppliers + buy_assistant_supplier_logs

数据来源：Chrome 扩展从 TikTok Seller Center 抓取的 HTTP 响应，
通过 /v2/order-sync/dumps 端点写入并直接解析为结构化数据落库
（不再写原始 dump body，2026-09-17 chore/deprecate-plugin-raw-log
Phase 3 移除 plugin.raw_log 表）。

详见 docs/archive/chrome-ext-order-sync-design.md。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


# ── orders ─
# 订单头，来自 order/list 响应。
class ChromeOrder(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("shop_id", "order_id", name="uq_orders_shop_order"),
        Index("ix_orders_shop", "shop_id"),
        Index("ix_orders_status", "main_order_status"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_id: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[str] = mapped_column(Text, nullable=False)
    main_order_status: Mapped[int | None] = mapped_column(Integer)
    sku_display_status: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str | None] = mapped_column(Text)
    payment_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    total_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    fulfillment_type: Mapped[int | None] = mapped_column(Integer)
    pay_method: Mapped[str | None] = mapped_column(Text)
    sale_region: Mapped[str | None] = mapped_column(Text)
    order_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    update_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latest_rts_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latest_tts_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    buyer_nickname: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── order_lines ─────────────────────────────────────────────────────
# 订单行（SKU 级），来自 order/list 的 sku_module/fulfill_line_module。
class ChromeOrderLine(Base):
    __tablename__ = "order_lines"
    __table_args__ = (
        UniqueConstraint(
            "shop_id", "order_id", "sku_id", name="uq_order_lines_order_sku"
        ),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_id: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[str] = mapped_column(Text, nullable=False)
    sku_id: Mapped[str] = mapped_column(Text, nullable=False)
    product_id: Mapped[str | None] = mapped_column(Text)
    product_name: Mapped[str | None] = mapped_column(Text)
    variant_name: Mapped[str | None] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    total_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    currency: Mapped[str | None] = mapped_column(Text)
    main_order_status: Mapped[int | None] = mapped_column(Integer)
    sku_display_status: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── shipments ───────────────────────────────────────────────────────
# 物流包裹，来自 logistic_detail/list 的 package_list[]。
class ChromeShipment(Base):
    __tablename__ = "shipments"
    __table_args__ = (
        UniqueConstraint("shop_id", "package_id", name="uq_shipments_shop_pkg"),
        Index("ix_shipments_order", "shop_id", "order_id"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_id: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[str] = mapped_column(Text, nullable=False)
    package_id: Mapped[str] = mapped_column(Text, nullable=False)
    tracking_number: Mapped[str | None] = mapped_column(Text)
    carrier_name: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str | None] = mapped_column(Text)
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── tracking_events ─────────────────────────────────────────────────
# 物流轨迹事件，来自 logistic_detail/list 的 track_list[]。
class ChromeTrackingEvent(Base):
    __tablename__ = "tracking_events"
    __table_args__ = (
        UniqueConstraint(
            "shop_id",
            "package_id",
            "event_key",
            name="uq_tracking_events_pkg_key",
        ),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_id: Mapped[str] = mapped_column(Text, nullable=False)
    package_id: Mapped[str] = mapped_column(Text, nullable=False)
    event_key: Mapped[str] = mapped_column(Text, nullable=False)
    action_code: Mapped[int | None] = mapped_column(Integer)
    event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    description: Mapped[str | None] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── settlements ─────────────────────────────────────────────────────
# 结算单头，来自 statement/list/detail。
class ChromeSettlement(Base):
    __tablename__ = "settlements"
    __table_args__ = (
        UniqueConstraint(
            "shop_id",
            "statement_id",
            "statement_version",
            name="uq_settlements_shop_stmt",
        ),
        Index("ix_settlements_shop", "shop_id"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_id: Mapped[str] = mapped_column(Text, nullable=False)
    statement_id: Mapped[str] = mapped_column(Text, nullable=False)
    statement_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    bill_period: Mapped[str | None] = mapped_column(Text)
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)
    settlement_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settlement_id: Mapped[str | None] = mapped_column(Text)
    payment_id: Mapped[str | None] = mapped_column(Text)
    payment_status: Mapped[str | None] = mapped_column(Text)
    statement_type: Mapped[int | None] = mapped_column(Integer)
    payment_pending_reason: Mapped[int | None] = mapped_column(Integer)
    settle_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    earning_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    fee_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    adjust_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    payable_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    shipping_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    total_reserve_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    currency: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── settlement_details ──────────────────────────────────────────────
# SKU 级结算明细 + 费用拆分，来自 statement/transaction/detail。
class ChromeSettlementDetail(Base):
    __tablename__ = "settlement_details"
    __table_args__ = (
        UniqueConstraint(
            "shop_id", "sku_detail_id", name="uq_settlement_details_shop_sku"
        ),
        Index("ix_settlement_details_stmt", "shop_id", "statement_id"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_id: Mapped[str] = mapped_column(Text, nullable=False)
    statement_id: Mapped[str] = mapped_column(Text, nullable=False)
    statement_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    sku_detail_id: Mapped[str] = mapped_column(Text, nullable=False)
    trade_order_id: Mapped[str | None] = mapped_column(Text)
    sku_id: Mapped[str | None] = mapped_column(Text)
    product_name: Mapped[str | None] = mapped_column(Text)
    sku_name: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    settlement_status: Mapped[str | None] = mapped_column(Text)
    placed_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settlement_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    earning_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    fees_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    currency: Mapped[str | None] = mapped_column(Text)
    fee_components: Mapped[dict | None] = mapped_column(JSONB)
    seller_web_cut_flow: Mapped[bool | None] = mapped_column(Boolean)
    seller_app_cut_flow: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── after_sales ─────────────────────────────────────────────────────
# 售后/退款结构化数据，来自 /return_refund/202309/cancellations/search。
# docs/business/order-domain-business-rules.md §3 + docs/api/dumps-data-contract.md §1 / §3
class ChromeAfterSale(Base):
    __tablename__ = "after_sales"
    __table_args__ = (
        UniqueConstraint("shop_id", "cancel_id", name="uq_after_sales_shop_cancel"),
        Index("ix_after_sales_shop_order", "shop_id", "main_order_id"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_id: Mapped[str] = mapped_column(Text, nullable=False)
    cancel_id: Mapped[str] = mapped_column(Text, nullable=False)
    cancel_type: Mapped[str] = mapped_column(Text, nullable=False)
    cancel_status: Mapped[str] = mapped_column(Text, nullable=False)
    main_order_id: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    request_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    complete_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw_payload: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── after_sale_items ───────────────────────────────────────────────
# 售后/退款行项目（cancel_line_items[]），SKU 级粒度，支持部分取消。
class ChromeAfterSaleItem(Base):
    __tablename__ = "after_sale_items"
    __table_args__ = (
        UniqueConstraint(
            "shop_id", "line_item_id", name="uq_after_sale_items_shop_line"
        ),
        Index("ix_after_sale_items_shop_cancel", "shop_id", "cancel_id"),
        Index(
            "ix_after_sale_items_shop_order_line",
            "shop_id",
            "order_line_item_id",
        ),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_id: Mapped[str] = mapped_column(Text, nullable=False)
    cancel_id: Mapped[str] = mapped_column(Text, nullable=False)
    line_item_id: Mapped[str] = mapped_column(Text, nullable=False)
    order_line_item_id: Mapped[str | None] = mapped_column(Text)
    sku_id: Mapped[str | None] = mapped_column(Text)
    product_id: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    refund_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    currency: Mapped[str | None] = mapped_column(Text)
    raw_payload: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── order_details ──────────────────────────────────────────────────────
# 订单全量详情，来自 order/get 响应（独立于 plugin.orders，不复用）。
class ChromeOrderDetail(Base):
    __tablename__ = "order_details"
    __table_args__ = (
        UniqueConstraint("shop_id", "order_id", name="uq_order_details_shop_order"),
        Index("ix_order_details_shop", "shop_id"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_id: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[str] = mapped_column(Text, nullable=False)
    # trade_order_module
    create_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payment_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pay_method: Mapped[str | None] = mapped_column(Text)
    sale_region: Mapped[str | None] = mapped_column(Text)
    fulfillment_type: Mapped[int | None] = mapped_column(Integer)
    latest_rts_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latest_tts_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_sla_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # price_module
    sub_total: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    grand_total: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    shipping_fee: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    platform_discount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    seller_discount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    origin_sale_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    shipping_origin_fee: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    shipping_fee_discount_seller: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    shipping_fee_discount_platform: Mapped[Decimal | None] = mapped_column(
        Numeric(20, 4)
    )
    currency: Mapped[str | None] = mapped_column(Text)
    promotion_infos: Mapped[dict | None] = mapped_column(JSONB)
    # buyer_info_module
    buyer_nickname: Mapped[str | None] = mapped_column(Text)
    buyer_address: Mapped[dict | None] = mapped_column(JSONB)
    # reverse_module（退货摘要，取第一条）
    reverse_status: Mapped[int | None] = mapped_column(Integer)
    reverse_type: Mapped[int | None] = mapped_column(Integer)
    reverse_reason: Mapped[str | None] = mapped_column(Text)
    reverse_order_id: Mapped[str | None] = mapped_column(Text)
    cancelled_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # delivery_module（物流摘要）
    tracking_number: Mapped[str | None] = mapped_column(Text)
    warehouse_id: Mapped[str | None] = mapped_column(Text)
    warehouse_name: Mapped[str | None] = mapped_column(Text)
    warehouse_region: Mapped[str | None] = mapped_column(Text)
    buyer_region: Mapped[str | None] = mapped_column(Text)
    logistics_service_name: Mapped[str | None] = mapped_column(Text)
    logistics_service_level: Mapped[str | None] = mapped_column(Text)
    carrier_name: Mapped[str | None] = mapped_column(Text)
    carrier_id: Mapped[str | None] = mapped_column(Text)
    # pkg_attr
    weight_value: Mapped[str | None] = mapped_column(Text)
    weight_unit: Mapped[int | None] = mapped_column(Integer)
    dimension_length: Mapped[str | None] = mapped_column(Text)
    dimension_width: Mapped[str | None] = mapped_column(Text)
    dimension_height: Mapped[str | None] = mapped_column(Text)
    dimension_unit: Mapped[int | None] = mapped_column(Integer)
    # order_status_module
    main_order_status: Mapped[int | None] = mapped_column(Integer)
    main_sub_order_status: Mapped[int | None] = mapped_column(Integer)
    sku_display_status: Mapped[int | None] = mapped_column(Integer)
    # raw
    raw_payload: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── order_timeline ─────────────────────────────────────────────────────
# 订单状态变更时间线，来自 order/history 响应。
class ChromeOrderTimeline(Base):
    __tablename__ = "order_timeline"
    __table_args__ = (
        UniqueConstraint(
            "shop_id",
            "order_id",
            "event_index",
            name="uq_order_timeline_shop_order_idx",
        ),
        Index("ix_order_timeline_shop_order", "shop_id", "order_id"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_id: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[str] = mapped_column(Text, nullable=False)
    event_index: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    detail: Mapped[str | None] = mapped_column(Text)
    raw_payload: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ── 广告消耗 dump（原 tts_erp_v2/db/models/analytics.py，2026-09-11 并入）───
# 表已在 plugin schema：ad_daily / ad_raw_log / plugin_logs
# ad_today 已退役（2026-12-12 chore/retire-ad-today）：表已 DROP，不再保留模型。


# ad_daily ────────────────────────────────────────────────────────────
# 天级结构化表（历史数据按自然键 upsert，允许 TikTok 延迟归因后的校准）。
# docs/design/daily-sync-with-coverage.md §1.2
class AdDaily(Base):
    __tablename__ = "ad_daily"
    __table_args__ = (
        CheckConstraint(
            "source_kind IN ('daily', 'today')", name="ck_ad_daily_source_kind"
        ),
        Index(
            "uq_ad_daily",
            "seller_id",
            "advertiser_id",
            "endpoint",
            "campaign_id",
            "product_id",
            "day",
            unique=True,
        ),
        Index(
            "idx_ad_daily_coverage",
            "seller_id",
            "advertiser_id",
            "endpoint",
            "campaign_id",
            "day",
        ),
        Index("idx_ad_daily_product_day", "product_id", "day"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    seller_id: Mapped[str] = mapped_column(Text, nullable=False)
    advertiser_id: Mapped[str] = mapped_column(Text, nullable=False)
    campaign_id: Mapped[str] = mapped_column(Text, nullable=False)
    product_id: Mapped[str] = mapped_column(Text, nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    mixed_real_cost: Mapped[float | None] = mapped_column(Numeric(20, 4))
    onsite_roi2_shopping_sku: Mapped[int | None] = mapped_column(BigInteger)
    onsite_roi2_shopping_value: Mapped[float | None] = mapped_column(Numeric(20, 4))
    onsite_mixed_real_roi2_shopping: Mapped[float | None] = mapped_column(
        Numeric(20, 4)
    )
    metrics_extra: Mapped[dict | None] = mapped_column(JSONB)
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_kind: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'daily'")
    )
    snapshot_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class AdSyncSnapshot(Base):
    __tablename__ = "ad_sync_snapshots"
    __table_args__ = (
        CheckConstraint("last_kind IN ('daily', 'today')", name="ck_ad_sync_snapshots_kind"),
        CheckConstraint("row_count >= 0", name="ck_ad_sync_snapshots_row_count"),
        CheckConstraint(
            "payload_hash ~ '^[0-9a-f]{64}$'", name="ck_ad_sync_snapshots_hash"
        ),
        Index(
            "ix_ad_sync_snapshots_seller_received",
            "seller_id",
            text("received_at DESC"),
        ),
        {"schema": "plugin"},
    )

    seller_id: Mapped[str] = mapped_column(Text, primary_key=True)
    advertiser_id: Mapped[str] = mapped_column(Text, primary_key=True)
    endpoint: Mapped[str] = mapped_column(Text, primary_key=True)
    campaign_id: Mapped[str] = mapped_column(Text, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    last_kind: Mapped[str] = mapped_column(Text, nullable=False)
    last_snapshot_id: Mapped[str] = mapped_column(Text, nullable=False)
    last_request_id: Mapped[str | None] = mapped_column(Text)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    last_replay_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)


class AdCollectionLease(Base):
    __tablename__ = "ad_collection_leases"
    __table_args__ = ({"schema": "plugin"},)

    seller_id: Mapped[str] = mapped_column(Text, primary_key=True)
    advertiser_id: Mapped[str] = mapped_column(Text, primary_key=True)
    instance_id: Mapped[UUID | None]
    plugin_version: Mapped[str | None] = mapped_column(Text)
    lease_generation: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    acquired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enforced: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    task_success_at: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))


class AdSyncRun(Base):
    __tablename__ = "ad_sync_runs"
    __table_args__ = (
        CheckConstraint(
            "listed_campaign_count >= 0", name="ck_ad_sync_runs_listed_count"
        ),
        CheckConstraint(
            "jsonb_typeof(selected_campaign_ids) = 'array'",
            name="ck_ad_sync_runs_selected_type",
        ),
        Index(
            "ix_ad_sync_runs_scope_day_observed",
            "seller_id",
            "advertiser_id",
            "endpoint",
            "day",
            text("observed_at DESC"),
            postgresql_where=text("completed_at IS NOT NULL"),
        ),
        {"schema": "plugin"},
    )

    snapshot_id: Mapped[str] = mapped_column(Text, primary_key=True)
    seller_id: Mapped[str] = mapped_column(Text, nullable=False)
    advertiser_id: Mapped[str] = mapped_column(Text, nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    instance_id: Mapped[UUID | None]
    lease_generation: Mapped[int | None] = mapped_column(BigInteger)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    listed_campaign_count: Mapped[int] = mapped_column(Integer, nullable=False)
    selected_campaign_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class AdSyncSnapshotPart(Base):
    __tablename__ = "ad_sync_snapshot_parts"
    __table_args__ = (
        CheckConstraint(
            "chunk_index >= 1 AND chunk_count >= 1 AND chunk_index <= chunk_count",
            name="ck_ad_sync_snapshot_parts_chunk",
        ),
        CheckConstraint(
            "payload_hash ~ '^[0-9a-f]{64}$'",
            name="ck_ad_sync_snapshot_parts_hash",
        ),
        CheckConstraint(
            "jsonb_typeof(rows) = 'array'", name="ck_ad_sync_snapshot_parts_rows"
        ),
        CheckConstraint(
            "total_count >= 0", name="ck_ad_sync_snapshot_parts_total_count"
        ),
        {"schema": "plugin"},
    )

    snapshot_id: Mapped[str] = mapped_column(Text, primary_key=True)
    seller_id: Mapped[str] = mapped_column(Text, primary_key=True)
    advertiser_id: Mapped[str] = mapped_column(Text, primary_key=True)
    endpoint: Mapped[str] = mapped_column(Text, primary_key=True)
    campaign_id: Mapped[str] = mapped_column(Text, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    chunk_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    request_id: Mapped[str | None] = mapped_column(Text)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)
    rows: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    total_count: Mapped[int | None] = mapped_column(Integer)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# Current campaign state, with the original observation timestamp.
class AdCampaign(Base):
    """Latest observed campaign state; independent from reporting day/cost facts."""

    __tablename__ = "ad_campaigns"
    __table_args__ = ({"schema": "plugin"},)

    seller_id: Mapped[str] = mapped_column(Text, primary_key=True)
    advertiser_id: Mapped[str] = mapped_column(Text, primary_key=True)
    campaign_id: Mapped[str] = mapped_column(Text, primary_key=True)
    campaign_name: Mapped[str | None] = mapped_column(Text)
    raw_primary_status: Mapped[str | None] = mapped_column(Text)
    raw_status: Mapped[str | None] = mapped_column(Text)
    raw_opt_status: Mapped[str | None] = mapped_column(Text)
    raw_data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot_id: Mapped[str] = mapped_column(Text, nullable=False)


# 原始请求日志保留 daily/today/campaignSnapshot 的 HTTP 交换。
class AdRawLog(Base):
    __tablename__ = "ad_raw_log"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('daily', 'today', 'campaignSnapshot')",
            name="ck_ad_raw_log_kind",
        ),
        Index("idx_ad_raw_log_day", "day"),
        Index("idx_ad_raw_log_request_id", "request_id"),
        Index(
            "ix_ad_raw_log_empty_observation",
            "seller_id",
            "endpoint",
            "kind",
            "day",
            postgresql_include=["advertiser_id", "campaign_id"],
            postgresql_where=text(
                "empty_table_success IS TRUE AND campaign_id IS NOT NULL"
            ),
        ),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    seller_id: Mapped[str] = mapped_column(Text, nullable=False)
    advertiser_id: Mapped[str] = mapped_column(Text, nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    campaign_id: Mapped[str | None] = mapped_column(Text)
    product_id: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    day: Mapped[date | None] = mapped_column(Date)
    request_url: Mapped[str] = mapped_column(Text, nullable=False)
    request_method: Mapped[str] = mapped_column(Text, nullable=False)
    request_body: Mapped[dict | None] = mapped_column(JSONB)
    response_status: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    request_id: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(Text)
    empty_table_success: Mapped[bool | None] = mapped_column(Boolean)
    cold_object_key: Mapped[str | None] = mapped_column(Text)
    cold_etag: Mapped[str | None] = mapped_column(Text)
    cold_bytes: Mapped[int | None] = mapped_column(BigInteger)
    cold_uploaded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )



# 广告覆盖查询瘦表：入库时固化 logs/table/log id，读覆盖不再解析 ad_raw_log JSON。
# campaign_id 在 ad_raw_log 可空；本表用空字符串代替 NULL，保证唯一键安全。
class AdCoverageDaily(Base):
    __tablename__ = "ad_coverage_daily"
    __table_args__ = (
        UniqueConstraint(
            "seller_id",
            "advertiser_id",
            "endpoint",
            "campaign_id",
            "kind",
            "day",
            name="uq_ad_coverage_daily",
        ),
        Index(
            "idx_ad_coverage_daily_coverage",
            "seller_id",
            "advertiser_id",
            "endpoint",
            "kind",
            "day",
        ),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    seller_id: Mapped[str] = mapped_column(Text, nullable=False)
    advertiser_id: Mapped[str] = mapped_column(Text, nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    campaign_id: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("''")
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    payload_has_logs_key: Mapped[bool] = mapped_column(Boolean, nullable=False)
    payload_has_table: Mapped[bool] = mapped_column(Boolean, nullable=False)
    payload_logs_is_array: Mapped[bool] = mapped_column(Boolean, nullable=False)
    expected_log_ids: Mapped[list[str | None]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# plugin_logs ────────────────────────────────────────────────────────
# 插件端日志上传表（Chrome 扩展运行时日志）。
# migration 0019；所有读写走 tts_erp_v2/plugin/ads/repository.py（raw SQL）。
class PluginLog(Base):
    __tablename__ = "plugin_logs"
    __table_args__ = (
        CheckConstraint(
            "level IN ('info', 'warn', 'error')",
            name="ck_plugin_logs_level",
        ),
        Index("idx_plugin_logs_seller_time", "seller_id", "occurred_at"),
        Index("idx_plugin_logs_level", "level", "occurred_at"),
        Index("idx_plugin_logs_plugin_name", "plugin_name"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    seller_id: Mapped[str] = mapped_column(Text, nullable=False)
    advertiser_id: Mapped[str] = mapped_column(Text, nullable=False)
    plugin_version: Mapped[str] = mapped_column(Text, nullable=False)
    plugin_name: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("''")
    )
    level: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[dict | None] = mapped_column(JSONB)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=text("now()"),
    )


# ── buy_assistant_refunds ───────────────────────────────────────────
# buy-assistant 插件「退款管理」台账：运营手工维护的退款订单记录，
# 全站共享一份列表（ERP 查看页与插件读写同一份），非 TikTok 抓取的售后事实。
class BuyAssistantRefund(Base):
    __tablename__ = "buy_assistant_refunds"
    __table_args__ = (
        UniqueConstraint("order_no", name="uq_buy_assistant_refunds_order_no"),
        CheckConstraint(
            "source IN ('hook', 'manual')",
            name="ck_buy_assistant_refunds_source",
        ),
        CheckConstraint(
            "length(order_no) BETWEEN 1 AND 64",
            name="ck_buy_assistant_refunds_order_no_length",
        ),
        Index(
            "ix_buy_assistant_refunds_created",
            text("created_at DESC"),
        ),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    order_no: Mapped[str] = mapped_column(Text, nullable=False)
    returned: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    source: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'manual'")
    )
    created_by: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("''")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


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


class CampaignOptLog(Base):
    """广告操作日志表（campaign_opt_log_list）。

    记录推广计划的操作变更历史（谁在什么时间改了什么）。
    数据来源：Chrome 扩展同步 TikTok /oec_ads/shopping/v1/oec/stat/campaign_opt_log_list。
    """

    __tablename__ = "campaign_opt_logs"
    __table_args__ = (
        Index("idx_campaign_opt_logs_seller_time", "seller_id", "opt_time"),
        Index("idx_campaign_opt_logs_campaign", "campaign_id"),
        {"schema": "plugin"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    seller_id: Mapped[str] = mapped_column(Text, nullable=False)
    advertiser_id: Mapped[str] = mapped_column(Text, nullable=False)
    log_id: Mapped[str] = mapped_column(
        Text, nullable=False, unique=True
    )  # TikTok 操作日志 ID
    campaign_id: Mapped[str] = mapped_column(Text, nullable=False)  # object_id
    user: Mapped[str | None] = mapped_column(Text)  # 操作人
    opt_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    object_type: Mapped[str | None] = mapped_column(Text)  # 如 "推广系列"
    object_raw_type: Mapped[str | None] = mapped_column(Text)  # 如 "4"
    activity_details: Mapped[dict | None] = mapped_column(JSONB)  # 变更详情数组
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=text("now()"),
    )


__all__ = [
    "AdCampaign",
    "AdCoverageDaily",
    "AdDaily",
    "AdRawLog",
    "AlibabaOrder",
    "AlibabaOrderDetail",
    "AlibabaRefund",
    "BuyAssistantRefund",
    "BuyAssistantSupplier",
    "BuyAssistantSupplierLog",
    "CampaignOptLog",
    "ChromeOrder",
    "ChromeOrderLine",
    "ChromeSettlement",
    "ChromeSettlementDetail",
    "ChromeShipment",
    "ChromeTrackingEvent",
    "PluginLog",
]
