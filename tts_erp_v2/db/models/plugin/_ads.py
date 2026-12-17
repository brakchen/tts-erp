"""广告消耗与分析表：日聚合、推广计划、原始请求日志、覆盖与操作日志。"""


from __future__ import annotations


from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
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
