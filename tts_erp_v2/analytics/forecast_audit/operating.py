"""Current contribution by order, before the shop-day advertising deduction."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import BigInteger, and_, any_, bindparam, select, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.db.models.commerce import SalesOrder
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Prediction
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOutcome as Outcome
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

from .settlement import load_ledger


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
    values: dict[int, Decimal | None] = {}
    unresolved = {}
    for row in session.execute(_valuations(shop_pk, costs.keys(), now)):
        if row.status == "confirmed" and (
            row.expected_cny is None or row.observed_at >= row.cutoff_at
        ):
            cost = Decimal(0) if row.outcome == "recovered" else row.cost_cny
            values[row.id] = row.net_vnd / row.fx_vnd_per_cny - cost
        else:
            unresolved[row.id] = row

    # Orders settled before the first archive, and new payments between a
    # daily forecast and its reconciliation, have no confirmed valuation.
    bills = load_ledger(session, list(unresolved), now)
    for key, row in unresolved.items():
        bill = bills.get(key)
        cost = costs[key]
        values[key] = row.expected_cny
        if row.open_case:
            continue
        if bill is not None and bill.paid and bill.net_vnd is not None:
            # A paid bill which already existed at a later reopening cannot
            # undo it. Zero-net cancellations follow the cockpit loss rule.
            if (
                row.observed_at is None
                or any(s.first_seen_at > row.observed_at for s in bill.signals)
                or (key in cancelled and bill.net_vnd == 0)
            ):
                values[key] = (
                    bill.net_vnd / vnd_per_cny - cost if cost is not None else None
                )
        elif (
            bill is None
            and key in cancelled
            and row.expected_cny is None
            and not row.status
        ):
            # Only use the legacy cancellation classifier before the audit
            # started. A dispatched cancellation can still be in the model.
            if key in losses:
                values[key] = -cost if cost is not None else None
            elif not row.shipped_at and not row.delivered_at:
                values[key] = Decimal(0)
    return values
