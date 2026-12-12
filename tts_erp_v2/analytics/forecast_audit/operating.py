"""Current contribution by order, before the shop-day advertising deduction."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import batched

from sqlalchemy import BigInteger, and_, any_, bindparam, select, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.db.models.commerce import SalesOrder
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Prediction
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOutcome as Outcome
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

from .settlement import _MOVED, Bill, _Facts, _facts, load_ledger


def _valuations(shop_pk: int, keys: Collection[int], now: datetime):
    # Choose the batch BEFORE matching orders. An order which left the pool
    # must not pick up yesterday's prediction from a different snapshot.
    latest = (
        select(Run.run_id, Run.cutoff_at)
        .where(
            Run.as_of_date
            == now.astimezone(REPORTING_TIMEZONE).date() - timedelta(days=1),
            Run.model_version == "stage-eb-v15",
            Run.strategy == "age_half",
            Run.valuation_basis == "as_of",
            Run.manifest["data_flags"].op("?")("production_daily"),
            Run.cutoff_at <= now,
            Run.cost_as_of <= now,
            Run.created_at <= now,
        )
        .order_by(Run.created_at.desc(), Run.run_id.desc())
        .limit(1)
        .subquery()
    )
    # Only one revision per order. A subsequent reopening supersedes an
    # earlier confirmation, including a payment followed by a chargeback.
    outcome = (
        select(
            Outcome.observed_at,
            Outcome.status,
            Outcome.outcome,
            Outcome.net_vnd,
            Outcome.fx_vnd_per_cny,
            Outcome.cost_cny,
            Outcome.evidence["reason_codes"]
            .bool_op("?")("open_case")
            .label("open_case"),
        )
        .where(
            Outcome.shop_pk == shop_pk,
            Outcome.order_pk == SalesOrder.id,
            Outcome.observed_at <= now,
        )
        .order_by(Outcome.observed_at.desc())
        .limit(1)
        .correlate(SalesOrder)
        .lateral()
    )
    return (
        select(
            SalesOrder.id,
            SalesOrder.shipped_at,
            SalesOrder.delivered_at,
            SalesOrder.cancelled_at,
            Prediction.expected_cny,
            latest.c.cutoff_at,
            outcome,
        )
        .select_from(SalesOrder)
        .outerjoin(latest, true())
        .outerjoin(
            Prediction,
            and_(
                Prediction.run_id == latest.c.run_id,
                Prediction.order_pk == SalesOrder.id,
                Prediction.shop_pk == SalesOrder.shop_pk,
            ),
        )
        .outerjoin(outcome, true())
        .where(
            SalesOrder.shop_pk == shop_pk,
            SalesOrder.id
            == any_(bindparam("keys", list(keys), type_=ARRAY(BigInteger))),
        )
    )


def _recovered(row, evidence: _Facts, bill: Bill | None) -> bool:
    """Require a confirmed pre-dispatch cancellation or a domestic return."""
    if evidence.refunded or (bill is not None and bill.net_vnd != 0):
        return False
    if evidence.delivered or row.delivered_at or evidence.codes & _MOVED:
        return False
    if bill is not None and 110101 in evidence.codes:
        return True
    return (
        row.cancelled_at is not None
        and evidence.cancel_complete
        and not evidence.shipped
        and not row.shipped_at
    )


def _current_payment(row, bill: Bill) -> bool:
    # A recognized sale can remain provisional solely due to estimated cost.
    # An unresolved reopening requires payment evidence newer than the audit.
    return (
        row.observed_at is None
        or (row.status == "provisional" and row.outcome is not None)
        or any(s.first_seen_at > row.observed_at for s in bill.signals)
    )


def contributions(
    session: Session,
    *,
    shop_pk: int,
    now: datetime,
    costs: dict[int, Decimal | None],
    cancelled: set[int],
    losses: set[int],
    vnd_per_cny: Decimal,
) -> dict[int, Decimal | None]:
    """Return one contribution per order. None means missing settlement or model."""
    if not costs:
        return {}
    rows = {r.id: r for r in session.execute(_valuations(shop_pk, costs.keys(), now))}
    values = {key: row.expected_cny for key, row in rows.items()}
    confirmed = {
        key
        for key, row in rows.items()
        if row.status == "confirmed"
        and (row.expected_cny is None or row.observed_at >= row.cutoff_at)
    }
    # The ledger covers orders settled before the first archive and new
    # payments between a daily forecast and its reconciliation.
    bills = load_ledger(session, list(rows.keys() - confirmed), now)
    # Live cases can reopen a payment even for orders which have never had
    # an audit observation. Reuse the reconciler's case and movement rules.
    paid = {k for k, bill in bills.items() if bill.paid and bill.net_vnd is not None}
    for batch in batched(sorted(confirmed | paid | cancelled), 1000):
        for key, evidence in _facts(session, list(batch), now).items():
            row = rows[key]
            if row.open_case or evidence.open_case:
                continue
            if key in confirmed:
                cost = Decimal(0) if row.outcome == "recovered" else row.cost_cny
                values[key] = row.net_vnd / row.fx_vnd_per_cny - cost
                continue

            bill = bills.get(key)
            if bill is not None and key not in paid:
                continue
            cost = costs[key]
            if key in cancelled:
                # A PAID statement proves cash, not inventory recovery.
                # Keep the model (or a gap) for an unresolved cancellation.
                if bill is None and row.expected_cny is not None:
                    continue
                if key in losses:
                    # A strict terminal inventory loss is independently
                    # evidenced even when the auditor awaits a statement.
                    # Positive cash contradicts a full loss; never reuse it.
                    if bill is not None and bill.net_vnd > 0:
                        continue
                    net = bill.net_vnd if bill else Decimal(0)
                    values[key] = net / vnd_per_cny - cost if cost is not None else None
                elif _recovered(row, evidence, bill):
                    values[key] = Decimal(0)
                continue

            if bill is not None and _current_payment(row, bill):
                values[key] = (
                    bill.net_vnd / vnd_per_cny - cost if cost is not None else None
                )
    return values
