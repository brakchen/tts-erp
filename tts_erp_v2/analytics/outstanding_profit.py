"""Shop-level V15 snapshots. No source events or individual orders cross the API."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.forecast_audit.review import (
    Row,
    review_order_rows,
    summarize_orders,
)
from tts_erp_v2.analytics.spu_profitability import REPORTING_TIMEZONE
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Order
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

_CENT = Decimal("0.01")
_RATE = Decimal("0.00000001")


class RunNotFound(LookupError):
    """The requested run is outside the date, model or shop scope."""


def _number(value: Decimal | None, quantum: Decimal = _CENT) -> str | None:
    if value is None:
        return None
    rounded = value.quantize(quantum, rounding=ROUND_HALF_UP)
    return format(rounded if rounded else abs(rounded), "f")


def _contribution(rows: list[Row]) -> Decimal:
    return sum((r["expected_cny"] for r in rows), Decimal(0))


def _metrics(rows: list[Row]) -> Row:
    summary = summarize_orders(rows)
    opened = [r for r in rows if r["bucket"] == "unbilled"]
    signed = [r for r in rows if r["signed_age"] >= 0]
    signed_open = [r for r in opened if r["signed_age"] >= 0]
    unbilled = _contribution(opened)
    delivered = _contribution(signed)
    delivered_open = _contribution(signed_open)
    signed_risk = (
        sum(r["loss_probability"] for r in signed_open) / len(signed_open)
        if signed_open
        else None
    )
    v14 = (
        sum((Decimal(r["candidates"]["v14"]["expected_cny"]) for r in rows), Decimal(0))
        if all("v14" in r["candidates"] for r in rows)
        else None
    )
    actual = summary["actual_cny"]
    confirmed = summary["confirmed_count"]
    statuses = summary["status_counts"]
    return {
        "outstandingOrderCount": len(rows),
        "unbilledOrderCount": len(opened),
        "processingOrderCount": len(rows) - len(opened),
        "expectedContributionCny": _number(summary["expected_cny"]),
        "stressContributionCny": _number(summary["stress_cny"]),
        "v14ContributionCny": _number(v14),
        "unbilledContributionCny": _number(unbilled),
        "processingContributionCny": _number(summary["expected_cny"] - unbilled),
        "expectedFullLossOrderCount": _number(
            summary["expected_full_loss_count"], Decimal("0.0001")
        ),
        "unbilledFullLossRate": _number(summary["unbilled_full_loss_rate"], _RATE),
        "signedOutstandingOrderCount": len(signed),
        "signedUnbilledOrderCount": len(signed_open),
        "signedProcessingOrderCount": len(signed) - len(signed_open),
        "signedOutstandingContributionCny": _number(delivered),
        "signedUnbilledContributionCny": _number(delivered_open),
        "signedProcessingContributionCny": _number(delivered - delivered_open),
        "signedUnbilledFullLossRate": _number(signed_risk, _RATE),
        "signedApplicationRiskOrderCount": sum(
            r["stage"] == "SIGNED" and r["features"]["claim_live"] for r in signed_open
        ),
        "ageOver21OrderCount": sum(r["features"]["day_age"] > 21 for r in rows),
        "fallbackCostLineCount": sum(
            line["source"] in ("shop_median", "default")
            for r in rows
            for line in r["features"].get("lines", [])
        ),
        "confirmedOrderCount": confirmed,
        "pendingOrderCount": statuses.get("pending", 0),
        "provisionalOrderCount": statuses.get("provisional", 0),
        "missingObservationCount": statuses.get("missing", 0),
        "confirmationRate": _number(Decimal(confirmed) / len(rows), _RATE)
        if rows
        else None,
        "actualContributionCny": _number(actual),
        "expectedMinusActualCny": _number(summary["expected_minus_actual_cny"]),
        "stressMinusActualCny": _number(summary["stress_minus_actual_cny"]),
        "v14MinusActualCny": _number(
            v14 - actual if v14 is not None and actual is not None else None
        ),
        "matchedExpectedCny": _number(summary["matched_expected_cny"]),
        "matchedActualCny": _number(summary["matched_actual_cny"]),
        "matchedExpectedMinusActualCny": _number(
            summary["matched_expected_minus_actual_cny"]
        ),
        "matchedStressMinusActualCny": _number(
            summary["matched_stress_minus_actual_cny"]
        ),
        "matchedV14MinusActualCny": _number(
            summary["matched_candidate_gaps_cny"].get("v14")
        ),
    }


def _official(run: Run) -> bool:
    return run.valuation_basis == "as_of" and "production_daily" in run.manifest.get(
        "data_flags", []
    )


def _run_info(run: Run) -> Row:
    return {
        "runId": str(run.run_id),
        "modelVersion": run.model_version,
        "strategy": run.strategy,
        "valuationBasis": run.valuation_basis,
        "isOfficial": _official(run),
        **({"isIntraday": True} if "production_intraday" in run.manifest.get("data_flags", []) else {}),
        "cutoffExclusive": run.cutoff_at.astimezone(REPORTING_TIMEZONE).isoformat(),
        "costAsOf": run.cost_as_of.astimezone(REPORTING_TIMEZONE).isoformat(),
        "createdAt": run.created_at.isoformat(),
    }


def _visible_runs(
    session: Session, day: date, allowed: set[int], known_at: datetime
) -> list[tuple[Run, set[int]]]:
    if not allowed:
        return []
    runs = session.scalars(
        select(Run)
        .where(
            Run.as_of_date == day,
            Run.cutoff_at <= known_at,
            Run.cost_as_of <= known_at,
            Run.model_version == "stage-eb-v15",
            Run.strategy == "age_half",
        )
        .order_by(Run.cutoff_at.desc(), Run.created_at.desc(), Run.run_id.desc())
    ).all()
    # Only explicit coverage can establish a genuine zero. Legacy snapshots
    # can prove coverage for shops with at least one order only.
    scopes = {
        r.run_id: allowed.intersection(r.manifest.get("shop_pks", [])) for r in runs
    }
    legacy = [r.run_id for r in runs if not r.manifest.get("shop_pks")]
    if legacy:
        pairs = (
            select(Order.run_id, Order.shop_pk)
            .where(Order.run_id.in_(legacy), Order.shop_pk.in_(allowed))
            .distinct()
        )
        for run_id, shop_pk in session.execute(pairs):
            scopes[run_id].add(shop_pk)
    return [(r, scopes[r.run_id]) for r in runs if scopes[r.run_id]]


def read_snapshot(
    session: Session,
    shops: list[Row],
    *,
    as_of_date: date | None,
    run_id: UUID | None,
    known_at: datetime,
) -> Row:
    day = as_of_date or (
        known_at.astimezone(REPORTING_TIMEZONE).date() - timedelta(days=1)
    )
    names = {
        s["shop_pk"]: s["shop_alias"] or s["account_name"] or str(s["shop_pk"])
        for s in shops
    }
    visible = _visible_runs(session, day, set(names), known_at)
    result: Row = {
        "asOfDate": day.isoformat(),
        "timeZone": REPORTING_TIMEZONE.key,
        "knownAt": known_at.isoformat(),
        "currency": "CNY",
        "runs": [_run_info(run) for run, _ in visible],
        "run": None,
        "totals": None,
        "rows": [],
    }
    for run, scope in visible:
        default = (
            "production_intraday" in run.manifest.get("data_flags", [])
            if day == known_at.astimezone(REPORTING_TIMEZONE).date()
            else _official(run)
        )
        if (run_id is None and default) or run_id == run.run_id:
            break
    else:
        if run_id is not None:
            raise RunNotFound
        return result

    orders = review_order_rows(session, run, known_at=known_at, shop_pks=scope)
    by_shop: dict[int, list[Row]] = defaultdict(list)
    for row in orders:
        by_shop[row["shop_pk"]].append(row)
    result.update(
        run=_run_info(run),
        totals=_metrics(orders),
        rows=[
            {"shopPk": pk, "shopName": names[pk], **_metrics(by_shop[pk])}
            for pk in sorted(scope)
        ],
    )
    return result
