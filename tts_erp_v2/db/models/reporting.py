"""Active reporting models: measured shop fees and durable focused-SPU scope.

Retired cost/profit snapshot physical tables remain historical storage only;
they have no ORM mappings, scheduled writers, or reporting read endpoints.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base
from tts_erp_v2.db.constants import SHOP_FEE_RATE_CALCULATION_VERSION


class ShopFeeRateEstimate(Base):
    """Per-(shop, day) measured platform commission rate for spu-roi estimation.

    口径：``fee_rate = Σ|FEE| / Σ line_gmv``，作用域**只限未退款(kept)订单**。
    ``line_gmv`` = 订单行 ``quantity × unit_price`` = **客户实付（折扣后）**；
    **不是** ``GROSS_SALES``（那是折扣前挂牌价，实测是 line_gmv 的 169%）。
    ``FEE`` 是交易级平台总扣除（``fee_amount``：已含抽佣 + 联盟 + 运费类），
    **不是** ``PLATFORM_COMMISSION``（仅为抽佣分项）。

    ⚠️ **为何必须排除退款订单**（2026-09-29 生产实测反证）：页面公式
    ``unsettled_net = line_gmv × (1−r̂) × (1−退款率)`` 里 ``(1−退款率)``
    已单独扣过一次退款；若 r̂ 的样本里再混入全额退款订单（其 FEE 仅 ~3%），
    退款效应被算两遍。生产反证：kept 口径预测误差 ±1%，混合物口径高估 ~16%。

    生产库逐单验证（中位残差 0.000%）::

        SETTLEMENT ≈ line_gmv + FEE + CUSTOMER_REFUND

    即 FEE 已覆盖运费类，**不可再加运费分项**（会重复扣）。

    ``kept_share`` = ``kept_line_gmv / window_line_gmv``，余量 = 退款订单 +
    缺 FEE 分项的订单；**仅供观测**（前端费率卡会显示），不作门槛 ——
    用户拍板：窗口内只要有一单已结算就算。当前口径版本是 ``fee-v2``；
    ``fee-v1``/``fee-v1-legacy`` 均不可被读取侧用于盈利计算。
    """

    __tablename__ = "shop_fee_rate_estimates"
    __table_args__ = (
        UniqueConstraint(
            "shop_pk",
            "calculated_on",
            name="uq_shop_fee_rate_est_shop_day",
        ),
        CheckConstraint(
            "fee_rate >= 0 AND fee_rate <= 1",
            name="ck_shop_fee_rate_est_rate",
        ),
        CheckConstraint(
            "kept_share >= 0 AND kept_share <= 1",
            name="ck_shop_fee_rate_est_kept_share",
        ),
        Index("ix_shop_fee_rate_est_shop_calc_at", "shop_pk", "calculated_at"),
        {"schema": "reporting"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        server_default=text("generate_always_as_identity()"),
    )
    shop_pk: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("commerce.shops.id", ondelete="CASCADE"),
        nullable=False,
    )
    calculated_on: Mapped[date] = mapped_column(Date, nullable=False)
    lookback_days: Mapped[int] = mapped_column(Integer, nullable=False)
    fee_rate: Mapped[Decimal] = mapped_column(Numeric(8, 6), nullable=False)
    kept_order_count: Mapped[int] = mapped_column(Integer, nullable=False)
    kept_line_gmv: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    window_line_gmv: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    kept_share: Mapped[Decimal] = mapped_column(Numeric(8, 6), nullable=False)
    total_fee: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    currency: Mapped[str] = mapped_column(Text, nullable=False)
    calculation_version: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=SHOP_FEE_RATE_CALCULATION_VERSION
    )
    calculated_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=text("now()")
    )

    created_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False,
        server_default=text("now()"),
        onupdate=text("now()"),
    )


class FocusedSpu(Base):
    """Current shop-scoped focused-SPU membership.

    ``active=False`` is a soft removal. The row keeps only current state and
    latest-operation metadata; it is not an append-only audit log.
    """

    __tablename__ = "focused_spus"
    __table_args__ = (
        ForeignKeyConstraint(
            ["shop_pk"],
            ["commerce.shops.id"],
            name="fk_focused_spus_shop",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["shop_pk", "spu_id"],
            ["commerce.products_spu.shop_pk", "commerce.products_spu.spu_id"],
            name="fk_focused_spus_product",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "length(spu_id) BETWEEN 1 AND 128",
            name="ck_focused_spus_spu_id_length",
        ),
        Index(
            "ix_focused_spus_active_membership",
            "shop_pk",
            "spu_id",
            postgresql_where=text("active IS TRUE"),
        ),
        Index(
            "ix_focused_spus_active_updated",
            "shop_pk",
            text("updated_at DESC"),
            "spu_id",
            postgresql_where=text("active IS TRUE"),
        ),
        {"schema": "reporting"},
    )

    shop_pk: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    spu_id: Mapped[str] = mapped_column(Text, primary_key=True)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    added_by: Mapped[str | None] = mapped_column(Text)
    removed_by: Mapped[str | None] = mapped_column(Text)
    removed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False,
        server_default=text("now()"),
        onupdate=text("now()"),
    )



class NextShopFeeRateEstimate(Base):
    """Separate daily rates preserve historical legacy forecast inputs."""

    __table__ = ShopFeeRateEstimate.__table__.to_metadata(Base.metadata, schema="finance_next")
