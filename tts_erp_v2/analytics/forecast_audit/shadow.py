"""Apply the daily V16 receipt estimate to an immutable official V15 population."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid5

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Order
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

from .receipt import Receipt, fit_receipts
from .records import Candidate, Features, Forecast, Manifest, Prediction
from .repository import save_forecast

VERSION = "stage-eb-v16"
STRATEGY = "fresh_guard"
SHADOW = "shadow_v16"


@dataclass(frozen=True)
class ShadowResult:
    run_id: UUID
    order_count: int
    inserted: bool


def _eligible(row: Order | Prediction) -> bool:
    return (
        row.bucket == "unbilled" and row.stage == "SIGNED" and 0 <= row.signed_age < 15
    )


def predict(row: Prediction, receipt: Receipt | None) -> Prediction:
    """Replace only expected proceeds in the no-loss branch. Retain both prices."""
    original = row.candidates[row.selected_model]
    params = dict(row.features.parameters)
    times = dict(row.features.event_times)
    candidates = {**row.candidates, "v15": original}
    chosen = original
    if not _eligible(row):
        reason = (
            "v15_signed_tail"
            if row.bucket == "unbilled" and row.stage == "SIGNED"
            else "v15_unchanged"
        )
    else:
        if (
            receipt is None
            or original.loss_probability is None
            or row.selected_model != "status_mid"
        ):
            raise ValueError("invalid signed baseline")
        p = original.loss_probability
        params.update(
            v16_recent_paid=Decimal(int(receipt.fresh)),
            v16_shop_n=Decimal(receipt.shop_n),
            v16_spu_n=Decimal(receipt.spu_n),
        )
        if receipt.last_paid_at is not None:
            times["v16_last_paid"] = receipt.last_paid_at
        if receipt.fee_available_at is not None:
            times["v16_fee_available"] = receipt.fee_available_at
        if receipt.fee_on is not None:
            params["v16_fee_day"] = Decimal(receipt.fee_on.strftime("%Y%m%d"))
        a_ok = receipt.fee_rate is not None
        lines = row.features.lines
        b_ok = (
            receipt.rate is not None
            and receipt.shop_n >= 30
            and receipt.merchant_vnd is not None
            and receipt.merchant_vnd > 0
            and receipt.sale_vnd == params.get("gmv_vnd")
            and receipt.spu_pk is not None
            and len(lines) == 1
            and lines[0].qty == 1
            and lines[0].spu_pk == receipt.spu_pk
        )
        before = row.gmv_cny * ((params["original"] + params["keep"]) / 2)
        a = row.gmv_cny * (1 - receipt.fee_rate) if a_ok else before
        b = receipt.merchant_vnd / row.fx_vnd_per_cny * receipt.rate if b_ok else before
        params.update(
            v16_fee_available=Decimal(int(a_ok)),
            v16_product_available=Decimal(int(b_ok)),
            v16_base_receipt_cny=before,
            v16_fee_receipt_cny=a,
            v16_product_receipt_cny=b,
        )
        for key, value in (
            ("v16_fee_rate", receipt.fee_rate),
            ("v16_product_rate", receipt.rate),
            ("v16_shop_rate", receipt.shop_rate),
            ("v16_merchant_vnd", receipt.merchant_vnd),
            ("v16_sale_vnd", receipt.sale_vnd),
        ):
            if value is not None:
                params[key] = value

        def adjusted(normal: Decimal) -> Candidate:
            return Candidate(
                expected_cny=original.expected_cny + (1 - p) * (normal - before),
                loss_probability=p,
            )

        candidates.update(
            v16_fee=adjusted(a),
            v16_product=adjusted(b),
            v16_blend=adjusted((a + b) / 2),
        )
        if not receipt.fresh:
            reason = "v15_no_recent_payment"
        elif not (a_ok or b_ok):
            reason = "v15_missing_receipts"
        else:
            chosen = candidates["v16_blend"]
            reason = (
                "v16_both"
                if a_ok and b_ok
                else ("v16_fee_half" if a_ok else "v16_product_half")
            )
    details = Features.model_validate(
        {
            **row.features.model_dump(),
            "routing_reason": reason,
            "parameters": params,
            "event_times": times,
        }
    )
    return Prediction.model_validate(
        {
            **row.model_dump(exclude={"features", "candidates"}),
            "selected_model": STRATEGY,
            "features": details,
            "candidates": {**candidates, STRATEGY: chosen},
        }
    )


def _frozen(order: Order) -> Prediction:
    row = Prediction.model_validate(order, from_attributes=True)
    original = row.candidates[row.selected_model]
    if (
        original.expected_cny != order.expected_cny
        or original.loss_probability != order.loss_probability
    ):
        raise ValueError("archived V15 amounts do not reconcile")
    return row


def _build(session: Session, parent: Run, key: UUID, *, backfill: bool) -> Forecast:
    base = Manifest.model_validate(parent.manifest)
    orders = session.scalars(
        select(Order).where(Order.run_id == parent.run_id).order_by(Order.order_pk)
    ).all()
    if len(orders) != parent.order_count or not base.shop_pks:
        raise ValueError("incomplete V15 snapshot")
    # Never reconstruct the pool from today's sales order or settlement status.
    fit = fit_receipts(
        session,
        list(base.shop_pks),
        parent.cutoff_at,
        [o.order_pk for o in orders if _eligible(o)],
    )
    predictions = tuple(
        predict(_frozen(o), fit.lookup(o.shop_pk, o.order_pk) if _eligible(o) else None)
        for o in orders
    )
    code = sha256()
    for name in ("shadow", "receipt", "records", "repository", "settlement"):
        code.update(
            Path(__file__).with_name(name + ".py").read_bytes().replace(b"\r\n", b"\n")
        )
    flags = (set(base.data_flags) - {"production_daily"}) | {
        SHADOW,
        f"baseline:{parent.run_id}",
    }
    if backfill:
        flags.add("shadow_backfill")
    manifest = Manifest.model_validate(
        {
            **base.model_dump(),
            "data_flags": tuple(sorted(flags)),
            "source_sha256": sha256(
                (parent.input_hash + fit.digest).encode()
            ).hexdigest(),
            "model_sha256": sha256(
                (base.model_sha256 + fit.digest + code.hexdigest()).encode()
            ).hexdigest(),
            "code_version": "sha256:" + code.hexdigest(),
            "fit_cutoff_at": parent.cutoff_at,
        }
    )
    return Forecast(
        run_id=key,
        as_of_date=parent.as_of_date,
        cutoff_at=parent.cutoff_at,
        model_version=VERSION,
        strategy=STRATEGY,
        valuation_basis="as_of",
        cost_as_of=parent.cost_as_of,
        manifest=manifest,
        orders=predictions,
    )


def run_shadow(
    session: Session, baseline_id: UUID, *, backfill: bool = True
) -> ShadowResult:
    """One append per official run, including a V15 published before this deployment."""
    parent = session.get(Run, baseline_id)
    if (
        parent is None
        or parent.model_version != "stage-eb-v15"
        or parent.strategy != "age_half"
        or parent.valuation_basis != "as_of"
        or "production_daily" not in parent.manifest["data_flags"]
    ):
        raise ValueError("V16 requires an official V15 forecast")
    key = uuid5(baseline_id, f"{VERSION}/{STRATEGY}")
    session.execute(
        select(func.pg_advisory_xact_lock(140161, parent.as_of_date.toordinal()))
    )
    saved = session.get(Run, key)
    if saved is not None:
        if (
            saved.strategy != STRATEGY
            or saved.model_version != VERSION
            or saved.cutoff_at != parent.cutoff_at
            or saved.order_count != parent.order_count
            or not {SHADOW, f"baseline:{baseline_id}"}.issubset(
                saved.manifest["data_flags"]
            )
            or "production_daily" in saved.manifest["data_flags"]
        ):
            raise ValueError("conflicting shadow batch")
        return ShadowResult(key, saved.order_count, False)
    batch = _build(session, parent, key, backfill=backfill)
    return ShadowResult(key, len(batch.orders), save_forecast(session, batch))
