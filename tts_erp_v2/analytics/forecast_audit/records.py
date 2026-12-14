"""Allowlisted process data only. Do not persist tickets, buyer details or raw payloads."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    model_validator,
)

from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE

Code = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:+/-]{1,120}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Rate = Annotated[Decimal, Field(ge=0, le=1)]
Amount = Annotated[Decimal, Field(ge=0)]
Fx = Annotated[Decimal, Field(gt=0)]
Age = Annotated[int, Field(ge=-1)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


class Manifest(Record):
    # Stable IDs for the source snapshot and the complete model bundle (not just its name).
    source_sha256: Digest
    model_sha256: Digest
    code_version: Code
    cost_version: Code
    fx_version: Code
    fit_cutoff_at: AwareDatetime
    source_watermarks: dict[Code, AwareDatetime] = Field(min_length=1)
    stress_rate: Rate
    data_flags: tuple[Code, ...] = ()
    shop_pks: tuple[PositiveInt, ...] = ()


class LineCost(Record):
    line_pk: PositiveInt
    spu_pk: PositiveInt | None = None
    qty: PositiveInt
    unit_cost_cny: Amount
    source: Code
    version: Code | None = None


class Signal(Record):
    """The business event and the first time the ERP could have seen it."""

    code: Code
    happened_at: AwareDatetime
    first_seen_at: AwareDatetime

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.first_seen_at < self.happened_at:
            raise ValueError("first sighting before event")
        return self


class Features(Record):
    day_age: Age
    sent_age: Age = -1
    overseas_age: Age = -1
    fail_age: Age = -1
    repeat_age: Age = -1
    return_age: Age = -1
    last_age: Age = -1
    weekday: int | None = Field(default=None, ge=0, le=6)
    action_codes: tuple[int, ...] = ()
    review: bool
    connected: bool
    claim_live: bool
    claim_seen_at: AwareDatetime | None = None
    refund_ratio: Amount = Decimal(0)
    fee_rate: Rate | None = None
    qty: PositiveInt | None = None
    lines: tuple[LineCost, ...] = ()
    cost_source: Code
    mature_orders: int = Field(ge=0)
    routing_reason: Code
    # Parameters are numeric only, e.g. keep, original, reverse, loss_app.
    parameters: dict[Code, Decimal]
    event_times: dict[Code, AwareDatetime] = Field(default_factory=dict)
    signals: tuple[Signal, ...] = ()
    quality_flags: tuple[Code, ...] = ()
    transaction_pks: tuple[PositiveInt, ...] = ()
    statement_sha256: Digest | None = None


class Candidate(Record):
    expected_cny: Decimal
    loss_probability: Rate | None = None
    weight: Rate | None = None


class Prediction(Record):
    order_pk: PositiveInt
    shop_pk: PositiveInt
    stage: Code
    bucket: Literal["unbilled", "processing"]
    signed_age: Age
    gmv_cny: Amount
    cost_cny: Amount
    fx_vnd_per_cny: Fx
    selected_model: Code
    features: Features
    candidates: dict[Code, Candidate] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_prediction(self) -> Self:
        if self.selected_model not in self.candidates:
            raise ValueError("missing selected prediction")
        p = self.candidates[self.selected_model].loss_probability
        if (p is None) != (self.bucket == "processing"):
            raise ValueError(
                "only unbilled predictions must carry full-loss probability"
            )
        if self.features.day_age < 0 or self.signed_age > self.features.day_age:
            raise ValueError("invalid order or delivery age")
        if self.stage == "SIGNED" and self.signed_age < 0:
            raise ValueError("SIGNED orders need a delivery age")
        if self.features.lines:
            items = self.features.lines
            if (
                self.features.qty is not None
                and sum(line.qty for line in items) != self.features.qty
            ):
                raise ValueError("quantity breakdown does not reconcile")
            if len({line.line_pk for line in items}) != len(items):
                raise ValueError("duplicate cost line")
            if sum(line.qty * line.unit_cost_cny for line in items) != self.cost_cny:
                raise ValueError("cost breakdown does not reconcile")
        return self


class Forecast(Record):
    run_id: UUID
    as_of_date: date
    cutoff_at: AwareDatetime
    model_version: Code
    strategy: Code
    valuation_basis: Literal["as_of", "restated"]
    cost_as_of: AwareDatetime
    manifest: Manifest
    orders: tuple[Prediction, ...]

    @model_validator(mode="after")
    def validate_cutoff(self) -> Self:
        boundary = datetime.combine(
            self.as_of_date + timedelta(days=1), time.min, REPORTING_TIMEZONE
        )
        flags = self.manifest.data_flags
        if "production_intraday" in flags:
            if (
                "production_daily" in flags
                or self.valuation_basis != "as_of"
                or self.model_version != "stage-eb-v15"
                or self.strategy != "age_half"
                or not boundary - timedelta(days=1) < self.cutoff_at < boundary
            ):
                raise ValueError("invalid Vietnam intraday cutoff")
            boundary = self.cutoff_at
        if self.cutoff_at != boundary:
            raise ValueError("cutoff must be the exclusive Vietnam day boundary")
        if self.valuation_basis == "as_of" and self.cost_as_of > boundary:
            raise ValueError("later costs require a restated run")
        if self.manifest.fit_cutoff_at > boundary or any(
            stamp > boundary for stamp in self.manifest.source_watermarks.values()
        ):
            raise ValueError("model or source watermark after cutoff")
        scope = set(self.manifest.shop_pks)
        if not scope and not self.orders:
            raise ValueError("empty runs need explicit shop coverage")
        if scope and (
            len(scope) != len(self.manifest.shop_pks)
            or any(o.shop_pk not in scope for o in self.orders)
        ):
            raise ValueError("invalid forecast shop coverage")
        if len({o.order_pk for o in self.orders}) != len(self.orders):
            raise ValueError("duplicate forecast order")
        for order in self.orders:
            f = order.features
            if any(signal.first_seen_at >= boundary for signal in f.signals):
                raise ValueError("order signal first seen after forecast")
            if (f.claim_seen_at and f.claim_seen_at >= boundary) or any(
                stamp >= boundary for stamp in f.event_times.values()
            ):
                raise ValueError("future order evidence")
        return self


class Evidence(Record):
    source: Code
    source_sha256: Digest
    transaction_pks: tuple[PositiveInt, ...] = ()
    reason_codes: tuple[Code, ...] = ()
    cost_version: Code | None = None
    fx_version: Code | None = None
    available_at: AwareDatetime
    signals: tuple[Signal, ...] = ()


class Observation(Record):
    order_pk: PositiveInt
    shop_pk: PositiveInt
    observed_at: AwareDatetime
    status: Literal["pending", "provisional", "confirmed"]
    outcome: Literal["sale", "partial", "full_loss", "recovered"] | None = None
    net_vnd: Decimal | None = None
    cost_cny: Amount | None = None
    fx_vnd_per_cny: Fx | None = None
    evidence: Evidence

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        keys = self.evidence.transaction_pks
        if self.evidence.source == "erp_settlement" and not keys:
            raise ValueError("ERP settlement requires transaction IDs")
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate settlement transaction")
        if any(s.first_seen_at > self.observed_at for s in self.evidence.signals):
            raise ValueError("future settlement evidence")
        if self.evidence.available_at > self.observed_at:
            raise ValueError("cannot observe a future settlement")
        if self.status == "confirmed":
            if None in (self.net_vnd, self.cost_cny, self.fx_vnd_per_cny, self.outcome):
                raise ValueError("confirmed outcome requires a complete settlement")
            if self.net_vnd is not None and (
                (self.outcome in ("sale", "partial") and self.net_vnd <= 0)
                or (self.outcome == "full_loss" and self.net_vnd > 0)
                or (self.outcome == "recovered" and self.net_vnd != 0)
            ):
                raise ValueError("conflicting settlement and outcome")
        return self
