"""V14 and V15 scoring for one order. Inputs are the same for both candidates."""

from __future__ import annotations

import hashlib
import hmac
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from struct import pack, unpack
from typing import Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE

from .records import Candidate, Features, Prediction, Rate, Record

NUM = (
    "day_age",
    "sent_age",
    "signed_age",
    "overseas_age",
    "fail_age",
    "repeat_age",
    "return_age",
    "last_age",
    "stage_unknown",
    "arrived",
    "back",
    "cancel",
    "refund_ratio",
    "qty",
    "lines",
    "gmv",
    "weekday",
)
STAGES = (
    "PRE",
    "WAIT",
    "DOM",
    "OVER",
    "FAIL",
    "REPEAT",
    "RETURN",
    "CANCEL",
    "LOCAL",
    "SIGNED",
    "REFUND",
    "PARTIAL",
)
STATES = {"S1", "S2", "S3A", "S3B", "S3C", "S3D", *(f"D{i:02}" for i in range(16))}
ZERO = Decimal(0)


class Tree(Record):
    splits: tuple[tuple[int, float], ...] = Field(max_length=16)
    leaves: tuple[float, ...]


class Parameters(Record):
    support: int = Field(ge=0)
    n: int = Field(ge=0)
    pool: int = Field(ge=0)
    original: Rate
    keep: Rate
    reverse: Decimal = Field(le=0)
    cat_loss: Decimal
    rates: dict[str, tuple[Rate, Rate]]


class Risk(Record):
    app: Decimal = Field(ge=0)
    loss_app: Decimal = Field(ge=0)
    no_app: Decimal = Field(ge=0)
    loss_without_app: Decimal = Field(ge=0)
    p_if_open: Rate


class Bundle(Record):
    version: Literal["stage-eb-v15"]
    fit_day: date
    price_time: AwareDatetime
    strategy: Literal["age_half"]
    num: tuple[str, ...]
    stages: tuple[str, ...]
    shop_order: tuple[int, ...]
    shops: dict[int, Parameters]
    stress_rate: Rate
    risks: dict[int, Risk]
    trees: tuple[Tree, ...] = Field(min_length=1, max_length=5000)
    scale: float
    bias: float

    @property
    def fit_cutoff(self) -> datetime:
        return datetime.combine(
            self.fit_day + timedelta(days=1), time.min, REPORTING_TIMEZONE
        )

    @model_validator(mode="after")
    def check_layout(self) -> Self:
        if (
            self.num != NUM
            or self.stages != STAGES
            or not self.shops
            or set(self.shop_order) != set(self.shops)
            or len(self.shop_order) != len(self.shops)
        ):
            raise ValueError("incompatible feature layout")
        if set(self.risks) != set(range(16)) or any(
            r.loss_app > r.app or r.loss_without_app > r.no_app
            for r in self.risks.values()
        ):
            raise ValueError("invalid signed risk table")
        if any(
            set(p.rates) != STATES
            or any(a + b > Decimal("1.000000001") for a, b in p.rates.values())
            for p in self.shops.values()
        ):
            raise ValueError("invalid stage rates")
        dims = len(NUM) + 2 * len(STAGES) + len(self.shops) + 12
        for tree in self.trees:
            if len(tree.leaves) != 1 << len(tree.splits) or any(
                i < 0 or i >= dims for i, _ in tree.splits
            ):
                raise ValueError("invalid numerical tree layout")
        return self


def load_bundle(path: Path, expected_sha256: str) -> Bundle:
    raw = path.read_bytes()
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), expected_sha256):
        raise ValueError("forecast model checksum mismatch")
    return Bundle.model_validate_json(raw)


def _correction(
    bundle: Bundle, shop: int, stage: str, signed: int, f: Features, gmv: Decimal
) -> Decimal:
    # CatBoost JSON export, numerical symmetric regressor only. Column sequence is part
    # of the model contract. The training matrix and threshold comparisons use float32.
    codes = f.action_codes
    flags = [stage == s for s in STAGES]
    x = [
        f.day_age,
        f.sent_age,
        signed,
        f.overseas_age,
        f.fail_age,
        f.repeat_age,
        f.return_age,
        f.last_age,
        stage == "LOCAL" and 110101 not in codes,
        f.overseas_age >= 0,
        80101 in codes,
        "cancelled" in f.event_times,
        f.refund_ratio,
        f.qty,
        len(f.lines),
        gmv,
        f.weekday,
        *flags,
        *(shop == s for s in bundle.shop_order),
        *(max(0, a - k) for a in (f.day_age, signed) for k in (0, 3, 7, 10, 14, 21)),
        *(min(35, f.day_age) * flag for flag in flags),
    ]
    spec = f"<{len(x)}f"
    values = unpack(spec, pack(spec, *x))
    correction = 0.0
    for tree in bundle.trees:
        idx = sum(
            1 << j
            for j, (col, border) in enumerate(tree.splits)
            if values[col] > border
        )
        correction += tree.leaves[idx]
    return Decimal(str(bundle.scale * correction + bundle.bias))


def _state(f: Features, signed: int) -> str:
    if "cancelled" in f.event_times:
        if f.overseas_age >= 0:
            return "T3"
        if f.sent_age < 0 and not f.action_codes:
            return "T1"
        if f.action_codes:
            return "T2"
    if signed >= 0:
        return f"D{min(signed, 15):02}"
    if f.overseas_age < 0:
        return "S2" if f.sent_age >= 0 or f.action_codes else "S1"
    if f.return_age >= 0:
        return "S3D"
    if f.repeat_age >= 0:
        return "S3C"
    return "S3B" if f.fail_age >= 0 else "S3A"


def score(
    bundle: Bundle,
    *,
    day: date,
    shop_pk: int,
    order_pk: int,
    stage: str,
    signed_age: int,
    features: Features,
    gmv_cny: Decimal,
    cost_cny: Decimal,
    fx: Decimal,
    statement_vnd: Decimal | None = None,
    pending_full_refund: bool = False,
) -> Prediction:
    if day < bundle.fit_day:
        raise ValueError("model fitted after scoring date")
    f = features
    if (
        f.fee_rate is None
        or f.qty is None
        or f.weekday is None
        or not f.lines
        or stage not in STAGES
    ):
        raise ValueError("incomplete inference input")
    m = bundle.shops[shop_pk]
    p0 = ZERO
    rec = ZERO
    reverse = m.reverse / fx
    params = {
        **f.parameters,
        "maturity_threshold": 30,
        "keep": m.keep,
        "original": m.original,
        "reverse": m.reverse,
        "n": m.n,
        "pool": m.pool,
    }
    base = gmv_cny * (1 - f.fee_rate) - cost_cny
    params["base_cny"] = base
    candidates = {}
    booked = statement_vnd is not None
    if statement_vnd is not None:
        recover = (
            "cancelled" in f.event_times and f.overseas_age < 0 and statement_vnd == 0
        )
        selected, reason = "processing", "visible_statement_net"
        params["statement_net_vnd"] = statement_vnd
        net = statement_vnd
        if pending_full_refund:
            # Preserve the original receipt and any net fees. The forthcoming
            # refund removes proceeds, it is not a second charge against net.
            reason = "full_refund_pending"
            net = min(ZERO, statement_vnd)
            params["estimated_net_vnd"] = net
        expected = net / fx - (ZERO if recover else cost_cny)
        candidates = {
            k: Candidate(expected_cny=expected)
            for k in ("processing", "v14", "cat", "age_half")
        }
    else:
        state = _state(f, signed_age)
        if signed_age >= 0 and "cancelled" not in f.event_times:
            if stage == "REFUND" or params.get("all_returned", 0):
                state = "T5A"
            elif f.refund_ratio > 0:
                state = "T5B"
        if state in m.rates:
            p0, rec = m.rates[state]
            v14 = (
                (1 - rec - p0) * m.original * gmv_cny
                + p0 * reverse
                - (1 - rec) * cost_cny
            )
        elif state in {"T3", "T5A"}:
            v14, p0 = reverse - cost_cny, Decimal(1)
        elif state == "T5B":
            v14 = gmv_cny * max(ZERO, 1 - f.refund_ratio) * (1 - f.fee_rate) - cost_cny
        else:
            v14, rec = ZERO, Decimal(1)
        params.update(loss_prior=p0, recovery_probability=rec)
        if stage == "REFUND" or (stage == "CANCEL" and 80101 in f.action_codes):
            cat = m.cat_loss - cost_cny
        else:
            cat = base + _correction(bundle, shop_pk, stage, signed_age, f, gmv_cny)
            if stage == "PARTIAL":
                cat = min(cat, gmv_cny * max(ZERO, 1 - f.refund_ratio) - cost_cny)
        candidates["v14"] = Candidate(expected_cny=v14, loss_probability=p0)
        candidates["cat"] = Candidate(expected_cny=cat, loss_probability=p0)
        if stage == "SIGNED":
            risk = bundle.risks[min(15, signed_age)]
            params.update(risk.model_dump())
            p = p0
            if f.connected and signed_age <= 15:
                p = (
                    (risk.loss_app + 10 * risk.p_if_open) / (risk.app + 10)
                    if f.claim_live
                    else (risk.loss_without_app + 30 * p0) / (risk.no_app + 30)
                )
            for key, rate in (
                ("status_old", m.original),
                ("status", m.keep),
                ("status_mid", (m.original + m.keep) / 2),
            ):
                candidates[key] = Candidate(
                    expected_cny=(1 - p) * gmv_cny * rate + p * reverse - cost_cny,
                    loss_probability=p,
                    weight=Decimal("0.5")
                    if key != "status_mid" and signed_age < 15
                    else None,
                )
            selected = "status_mid" if signed_age < 15 else "status"
            reason = (
                "signed_with_claim" if f.claim_live else "signed_without_active_claim"
            )
            if not f.connected or signed_age > 15:
                reason = "signed_prior_fallback"
        elif signed_age < 0 and not f.review and m.support >= 30:
            selected, reason = "cat", "pre_sign_mature_support"
        else:
            selected, reason = (
                "v14",
                "review_baseline" if f.review else "sparse_baseline",
            )
        candidates["age_half"] = candidates[selected]
        params["baseline_state_" + state] = 1
    details = Features.model_validate(
        {
            **f.model_dump(),
            "mature_orders": m.support,
            "routing_reason": reason,
            "parameters": params,
        }
    )
    return Prediction(
        shop_pk=shop_pk,
        order_pk=order_pk,
        stage=stage,
        signed_age=signed_age,
        bucket="processing" if booked else "unbilled",
        selected_model=selected,
        candidates=candidates,
        features=details,
        cost_cny=cost_cny,
        gmv_cny=gmv_cny,
        fx_vnd_per_cny=fx,
    )
