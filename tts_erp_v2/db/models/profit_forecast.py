"""Immutable profit forecasts with time-versioned settlement observations."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from tts_erp_v2.db.base import Base


class _Timestamps:
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class ProfitForecastPurchaseVersion(_Timestamps, Base):
    """First observation of each distinct quote, including loss of eligibility."""

    __tablename__ = "profit_forecast_purchase_versions"
    __table_args__ = (
        Index(
            "ix_pf_purchase_latest",
            "purchase_pk",
            text("observed_at DESC"),
            text("id DESC"),
        ),
        {"schema": "reporting"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    purchase_pk: Mapped[int] = mapped_column(BigInteger)
    observed_at: Mapped[datetime]
    shop_pk: Mapped[int | None] = mapped_column(BigInteger)
    spu_id: Mapped[str] = mapped_column(Text)
    source_purchase_at: Mapped[datetime | None]
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(20, 4))
    currency: Mapped[str] = mapped_column(Text)
    resolution_status: Mapped[str] = mapped_column(Text)


class ProfitForecastRun(_Timestamps, Base):
    """One frozen order pool at Vietnam close or an intraday observation, including the valuation basis."""

    __tablename__ = "profit_forecast_runs"
    __table_args__ = (
        CheckConstraint("order_count >= 0", name="ck_pf_run_count"),
        CheckConstraint("input_hash ~ '^[0-9a-fA-F]{64}$'", name="ck_pf_run_hash"),
        CheckConstraint("jsonb_typeof(manifest) = 'object'", name="ck_pf_run_manifest"),
        CheckConstraint(
            """CASE WHEN (manifest->'data_flags') ? 'production_intraday' THEN
            valuation_basis = 'as_of' AND model_version = 'stage-eb-v15'
            AND strategy = 'age_half' AND NOT ((manifest->'data_flags') ? 'production_daily')
            AND cutoff_at > (CAST(as_of_date AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh')
            AND cutoff_at < (CAST(as_of_date + 1 AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh')
            ELSE cutoff_at = (CAST(as_of_date + 1 AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh') END""",
            name="ck_pf_run_cutoff",
        ),
        CheckConstraint(
            "valuation_basis IN ('as_of', 'restated') "
            "AND (valuation_basis = 'restated' OR cost_as_of <= cutoff_at)",
            name="ck_pf_run_basis",
        ),
        Index("ix_pf_runs_date_created", "as_of_date", "created_at"),
        {"schema": "reporting"},
    )

    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    as_of_date: Mapped[date]
    cutoff_at: Mapped[datetime]
    model_version: Mapped[str] = mapped_column(Text)
    strategy: Mapped[str] = mapped_column(Text)
    valuation_basis: Mapped[str] = mapped_column(Text)
    cost_as_of: Mapped[datetime]
    input_hash: Mapped[str] = mapped_column(Text)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB)
    order_count: Mapped[int] = mapped_column(Integer)


class ProfitForecastOrder(_Timestamps, Base):
    """One prediction per order and run. Processing cash has no forecast risk."""

    __tablename__ = "profit_forecast_orders"
    __table_args__ = (
        CheckConstraint("signed_age >= -1", name="ck_pf_order_age"),
        CheckConstraint(
            "gmv_cny >= 0 AND gmv_cny < 'Infinity' "
            "AND cost_cny >= 0 AND cost_cny < 'Infinity' "
            "AND fx_vnd_per_cny > 0 AND fx_vnd_per_cny < 'Infinity' "
            "AND stress_cny > '-Infinity' AND stress_cny <= expected_cny "
            "AND expected_cny < 'Infinity'",
            name="ck_pf_order_values",
        ),
        CheckConstraint(
            "(bucket = 'unbilled' AND loss_probability IS NOT NULL "
            "AND loss_probability BETWEEN 0 AND 1) "
            "OR (bucket = 'processing' AND loss_probability IS NULL)",
            name="ck_pf_order_risk",
        ),
        CheckConstraint(
            "jsonb_typeof(features) = 'object' AND jsonb_typeof(candidates) = 'object'",
            name="ck_pf_order_trace",
        ),
        Index("ix_pf_orders_shop_run", "shop_pk", "run_id"),
        Index("ix_pf_orders_order_run", "order_pk", "run_id"),
        {"schema": "reporting"},
    )

    run_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("reporting.profit_forecast_runs.run_id", ondelete="RESTRICT"),
        primary_key=True,
    )
    order_pk: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("commerce.sales_orders.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    shop_pk: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("commerce.shops.id", ondelete="RESTRICT")
    )
    stage: Mapped[str] = mapped_column(Text)
    bucket: Mapped[str] = mapped_column(Text)
    signed_age: Mapped[int] = mapped_column(Integer)
    gmv_cny: Mapped[Decimal] = mapped_column(Numeric())
    cost_cny: Mapped[Decimal] = mapped_column(Numeric())
    fx_vnd_per_cny: Mapped[Decimal] = mapped_column(Numeric())
    expected_cny: Mapped[Decimal] = mapped_column(Numeric())
    stress_cny: Mapped[Decimal] = mapped_column(Numeric())
    loss_probability: Mapped[Decimal | None] = mapped_column(Numeric())
    selected_model: Mapped[str] = mapped_column(Text)
    features: Mapped[dict[str, Any]] = mapped_column(JSONB)
    candidates: Mapped[dict[str, Any]] = mapped_column(JSONB)


class ProfitForecastOutcome(_Timestamps, Base):
    """Each observation can reconcile every earlier run containing the order."""

    __tablename__ = "profit_forecast_outcomes"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'provisional', 'confirmed')",
            name="ck_pf_outcome_status",
        ),
        CheckConstraint(
            "outcome IN ('sale', 'partial', 'full_loss', 'recovered')",
            name="ck_pf_outcome_label",
        ),
        CheckConstraint(
            "status <> 'confirmed' OR (outcome IS NOT NULL AND net_vnd IS NOT NULL "
            "AND cost_cny IS NOT NULL AND fx_vnd_per_cny IS NOT NULL)",
            name="ck_pf_outcome_confirmed",
        ),
        CheckConstraint(
            "(net_vnd IS NULL OR (net_vnd > '-Infinity' AND net_vnd < 'Infinity')) "
            "AND (cost_cny IS NULL OR (cost_cny >= 0 AND cost_cny < 'Infinity')) "
            "AND (fx_vnd_per_cny IS NULL OR (fx_vnd_per_cny > 0 AND fx_vnd_per_cny < 'Infinity'))",
            name="ck_pf_outcome_values",
        ),
        CheckConstraint(
            "jsonb_typeof(evidence) = 'object'", name="ck_pf_outcome_evidence"
        ),
        Index("ix_pf_outcomes_shop_seen", "shop_pk", "observed_at"),
        {"schema": "reporting"},
    )

    order_pk: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("commerce.sales_orders.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    observed_at: Mapped[datetime] = mapped_column(primary_key=True)
    shop_pk: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("commerce.shops.id", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str | None] = mapped_column(Text)
    net_vnd: Mapped[Decimal | None] = mapped_column(Numeric())
    cost_cny: Mapped[Decimal | None] = mapped_column(Numeric())
    fx_vnd_per_cny: Mapped[Decimal | None] = mapped_column(Numeric())
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)


class ProfitParallelDay(_Timestamps, Base):
    """One sealed daily observation shared by the variants in an experiment plan."""

    __tablename__ = "profit_parallel_days"
    __table_args__ = (
        CheckConstraint(
            "jsonb_typeof(seal) = 'object'", name="ck_profit_parallel_days_seal"
        ),
        {"schema": "reporting"},
    )

    plan_id: Mapped[str] = mapped_column(Text, primary_key=True)
    snapshot_date: Mapped[date] = mapped_column(primary_key=True)
    seal: Mapped[dict[str, Any]] = mapped_column(JSONB)


class ProfitParallelReport(_Timestamps, Base):
    """Latest aggregate report for a plan and observation date."""

    __tablename__ = "profit_parallel_reports"
    __table_args__ = (
        CheckConstraint(
            "jsonb_typeof(report) = 'object'", name="ck_profit_parallel_reports_report"
        ),
        {"schema": "reporting"},
    )

    plan_id: Mapped[str] = mapped_column(Text, primary_key=True)
    observed_on: Mapped[date] = mapped_column(primary_key=True)
    observed_at: Mapped[datetime]
    report: Mapped[dict[str, Any]] = mapped_column(JSONB)
