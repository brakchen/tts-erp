"""Reconcile the frozen population, including orders absent from today's outstanding list."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Order
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOutcome as Outcome
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

Row = dict[str, Any]


def _metadata(run: Run) -> Row:
    return {
        "run_id": run.run_id,
        "as_of_date": run.as_of_date,
        "cutoff_at": run.cutoff_at,
        "created_at": run.created_at,
        "model_version": run.model_version,
        "strategy": run.strategy,
        "valuation_basis": run.valuation_basis,
        "cost_as_of": run.cost_as_of,
        "input_hash": run.input_hash,
        "order_count": run.order_count,
    }


def list_runs(
    session: Session,
    *,
    as_of_date: date | None = None,
    shop_pk: int | None = None,
    order_pk: int | None = None,
) -> list[Row]:
    """Find original and restated runs. Counts refer to the entire batch."""
    stmt = select(Run)
    if as_of_date is not None:
        stmt = stmt.where(Run.as_of_date == as_of_date)
    if shop_pk is not None or order_pk is not None:
        matches = select(Order.order_pk).where(Order.run_id == Run.run_id)
        if shop_pk is not None:
            matches = matches.where(Order.shop_pk == shop_pk)
        if order_pk is not None:
            matches = matches.where(Order.order_pk == order_pk)
        covered = matches.exists()
        if shop_pk is not None and order_pk is None:
            # A declared shop with an empty pool has no order row.
            covered = covered | Run.manifest["shop_pks"].contains([shop_pk])
        stmt = stmt.where(covered)
    return [
        _metadata(r)
        for r in session.scalars(
            stmt.order_by(Run.as_of_date.desc(), Run.created_at.desc(), Run.run_id)
        )
    ]


def _settlement(observation: Outcome) -> Row:
    return {
        "outcome": observation.outcome,
        "observed_at": observation.observed_at,
        "status": observation.status,
        "net_vnd": observation.net_vnd,
        "fx_vnd_per_cny": observation.fx_vnd_per_cny,
        "cost_cny": observation.cost_cny,
        "evidence": observation.evidence,
    }


def _explain(order: Order, observation: Outcome | None, cutoff_at: datetime) -> Row:
    row: Row = {
        "order_pk": order.order_pk,
        "shop_pk": order.shop_pk,
        "bucket": order.bucket,
        "stage": order.stage,
        "signed_age": order.signed_age,
        "gmv_cny": order.gmv_cny,
        "cost_cny": order.cost_cny,
        "fx_vnd_per_cny": order.fx_vnd_per_cny,
        "selected_model": order.selected_model,
        "expected_cny": order.expected_cny,
        "stress_cny": order.stress_cny,
        "loss_probability": order.loss_probability,
        "features": order.features,
        "candidates": order.candidates,
        "status": "missing",
        "settlement": None,
        "late_signals": [],
        "actual_cny": None,
        "expected_minus_actual_cny": None,
        "stress_minus_actual_cny": None,
        "error_components_cny": None,
        "brier": None,
    }
    # An unchanged pending/provisional state carries forward. A confirmation
    # already known at the open-day boundary cannot validate a later forecast.
    # Apply this after finding the latest revision to avoid reviving a stale one.
    if observation is None or (
        observation.status == "confirmed" and observation.observed_at < cutoff_at
    ):
        return row
    row.update(
        status=observation.status,
        settlement=_settlement(observation),
        late_signals=[
            event
            for event in observation.evidence.get("signals", [])
            if datetime.fromisoformat(event["happened_at"])
            < cutoff_at
            <= datetime.fromisoformat(event["first_seen_at"])
        ],
    )
    if observation.status != "confirmed":
        return row
    net, fx, cost = (
        observation.net_vnd,
        observation.fx_vnd_per_cny,
        observation.cost_cny,
    )
    if net is None or fx is None or cost is None:
        raise ValueError("incomplete confirmed settlement")
    recovered = observation.outcome == "recovered"
    original_net = net / order.fx_vnd_per_cny
    actual_net = net / fx
    actual = actual_net - (Decimal(0) if recovered else cost)
    original_basis = original_net - (Decimal(0) if recovered else order.cost_cny)
    row.update(
        actual_cny=actual,
        expected_minus_actual_cny=order.expected_cny - actual,
        stress_minus_actual_cny=order.stress_cny - actual,
        error_components_cny={
            "original_basis": order.expected_cny - original_basis,
            "fx": original_net - actual_net,
            "cost": Decimal(0) if recovered else cost - order.cost_cny,
        },
    )
    if order.loss_probability is not None:
        row["brier"] = (
            order.loss_probability - int(observation.outcome == "full_loss")
        ) ** 2
    return row


def summarize_orders(rows: list[Row]) -> Row:
    matched = [r for r in rows if r["actual_cny"] is not None]
    complete = len(matched) == len(rows)
    risks = [r for r in matched if r["brier"] is not None]
    unbilled = [r for r in rows if r["bucket"] == "unbilled"]
    predicted_loss = sum((r["loss_probability"] for r in unbilled), Decimal(0))
    expected = sum((r["expected_cny"] for r in rows), Decimal(0))
    stress = sum((r["stress_cny"] for r in rows), Decimal(0))
    actual = sum((r["actual_cny"] for r in matched), Decimal(0))
    matched_expected = sum(r["expected_cny"] for r in matched)
    matched_stress = sum(r["stress_cny"] for r in matched)
    # A candidate must cover the identical matched population for a fair comparison.
    candidates = set(matched[0]["candidates"]) if matched else set()
    for r in matched:
        candidates.intersection_update(r["candidates"])
    gaps = {
        name: sum(Decimal(r["candidates"][name]["expected_cny"]) for r in matched)
        - actual
        for name in sorted(candidates)
    }
    return {
        "order_count": len(rows),
        "unbilled_count": len(unbilled),
        "processing_count": len(rows) - len(unbilled),
        "expected_full_loss_count": predicted_loss,
        "unbilled_full_loss_rate": predicted_loss / len(unbilled) if unbilled else None,
        "confirmed_count": len(matched),
        "status_counts": dict(Counter(r["status"] for r in rows)),
        "complete": complete,
        "expected_cny": expected,
        "stress_cny": stress,
        "actual_cny": actual if complete else None,
        "expected_minus_actual_cny": expected - actual if complete else None,
        "stress_minus_actual_cny": stress - actual if complete else None,
        "matched_expected_cny": matched_expected if matched else None,
        "matched_stress_cny": matched_stress if matched else None,
        "matched_actual_cny": actual if matched else None,
        "matched_expected_minus_actual_cny": matched_expected - actual
        if matched
        else None,
        "matched_stress_minus_actual_cny": matched_stress - actual if matched else None,
        "matched_candidate_gaps_cny": gaps,
        "matched_error_components_cny": {
            k: sum(r["error_components_cny"][k] for r in matched)
            for k in ("original_basis", "fx", "cost")
        }
        if matched
        else None,
        "matched_late_signal_orders": sum(bool(r["late_signals"]) for r in matched),
        "matched_order_mae_cny": sum(
            abs(r["expected_minus_actual_cny"]) for r in matched
        )
        / len(matched)
        if matched
        else None,
        "risk_sample_count": len(risks),
        "matched_loss_probability": sum(r["loss_probability"] for r in risks)
        / len(risks)
        if risks
        else None,
        "matched_loss_rate": Decimal(
            sum(r["settlement"]["outcome"] == "full_loss" for r in risks)
        )
        / len(risks)
        if risks
        else None,
        "brier": sum(r["brier"] for r in risks) / len(risks) if risks else None,
    }


def _with_signed(rows: list[Row]) -> Row:
    # A delivered order can subsequently enter PARTIAL or REFUND.
    signed = [r for r in rows if r["signed_age"] >= 0]
    open_signed = [r for r in signed if r["bucket"] == "unbilled"]
    return {
        **summarize_orders(rows),
        "signed": summarize_orders(signed) if signed else None,
        "signed_unbilled": summarize_orders(open_signed) if open_signed else None,
    }


def order_history(session: Session, order_pk: int, *, known_at: datetime) -> Row:
    """List valuation versions alongside the full sequence of observed financial revisions."""
    if known_at.utcoffset() is None:
        raise ValueError("history requires an aware time")
    forecasts = session.execute(
        select(Run, Order)
        .join(Order, Order.run_id == Run.run_id)
        .where(
            Order.order_pk == order_pk,
            Run.cutoff_at <= known_at,
            Run.cost_as_of <= known_at,
        )
        .order_by(Run.as_of_date, Run.cost_as_of, Run.created_at, Run.run_id)
    ).all()
    if not forecasts:
        raise LookupError("no forecasts for order at this time")
    observations = session.scalars(
        select(Outcome)
        .where(Outcome.order_pk == order_pk, Outcome.observed_at <= known_at)
        .order_by(Outcome.observed_at)
    ).all()
    history = []
    for run, order in forecasts:
        current = next(
            (s for s in reversed(observations) if s.shop_pk == order.shop_pk),
            None,
        )
        history.append(
            {"run": _metadata(run), **_explain(order, current, run.cutoff_at)}
        )
    return {
        "order_pk": order_pk,
        "known_at": known_at,
        "forecasts": history,
        "observations": [_settlement(s) for s in observations],
    }


def review_order_rows(
    session: Session,
    run: Run,
    *,
    known_at: datetime,
    shop_pks: Collection[int] | None = None,
    order_pk: int | None = None,
) -> list[Row]:
    """Reconcile only the requested shops. A reopened bill supersedes a confirmation."""
    if known_at.utcoffset() is None or known_at < max(run.cutoff_at, run.cost_as_of):
        raise ValueError(
            "review requires an aware time at or after cutoff and valuation"
        )
    latest = (
        select(Outcome.observed_at)
        .where(
            Outcome.order_pk == Order.order_pk,
            Outcome.shop_pk == Order.shop_pk,
            Outcome.observed_at <= known_at,
        )
        .order_by(Outcome.observed_at.desc())
        .limit(1)
        .correlate(Order)
        .scalar_subquery()
    )
    stmt = (
        select(Order, Outcome)
        .outerjoin(
            Outcome,
            and_(
                Outcome.order_pk == Order.order_pk,
                Outcome.shop_pk == Order.shop_pk,
                Outcome.observed_at == latest,
            ),
        )
        .where(Order.run_id == run.run_id)
        .order_by(Order.order_pk)
    )
    if shop_pks is not None:
        stmt = stmt.where(Order.shop_pk.in_(shop_pks))
    if order_pk is not None:
        stmt = stmt.where(Order.order_pk == order_pk)
    rows = [_explain(o, s, run.cutoff_at) for o, s in session.execute(stmt)]
    if shop_pks is None and order_pk is None and len(rows) != run.order_count:
        raise ValueError("forecast population does not match manifest")
    return rows


def review_run(
    session: Session,
    run_id: UUID,
    *,
    known_at: datetime,
    shop_pk: int | None = None,
    order_pk: int | None = None,
) -> Row:
    """Positive errors mean overestimation. Only declared shops can have zero orders."""
    run = session.get(Run, run_id)
    if run is None:
        raise LookupError("unknown forecast run")
    rows = review_order_rows(
        session,
        run,
        known_at=known_at,
        shop_pks=[shop_pk] if shop_pk is not None else None,
        order_pk=order_pk,
    )
    declared = run.manifest.get("shop_pks", [])
    if not rows and (
        order_pk is not None
        or not declared
        or (shop_pk is not None and shop_pk not in declared)
    ):
        raise LookupError("no orders in this scope")
    shops = defaultdict(list)
    if order_pk is None:
        for key in declared:
            if shop_pk is None or shop_pk == key:
                shops[key] = []
    stages = defaultdict(list)
    signed_groups = defaultdict(list)
    for r in rows:
        shops[r["shop_pk"]].append(r)
        stages[(r["shop_pk"], r["bucket"], r["stage"])].append(r)
        if r["bucket"] == "unbilled" and r["signed_age"] >= 0:
            f = r["features"]
            signed_groups[
                (r["shop_pk"], r["signed_age"], f["connected"], f["claim_live"])
            ].append(r)
    rows.sort(
        key=lambda r: (
            r["actual_cny"] is None,
            -abs(r["expected_minus_actual_cny"] or 0),
        )
    )
    return {
        "run": {**_metadata(run), "manifest": run.manifest},
        "known_at": known_at,
        "totals": _with_signed(rows),
        "shops": [dict(shop_pk=k, **_with_signed(shops[k])) for k in sorted(shops)],
        "stages": [
            dict(shop_pk=k[0], bucket=k[1], stage=k[2], **summarize_orders(stages[k]))
            for k in sorted(stages)
        ],
        "signed_unbilled_groups": [
            {
                "shop_pk": k[0],
                "signed_age": k[1],
                "connected": k[2],
                "claim_live": k[3],
                **summarize_orders(signed_groups[k]),
            }
            for k in sorted(signed_groups)
        ],
        "orders": rows,
    }
