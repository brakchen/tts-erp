"""Current contribution by order, before the shop-day advertising deduction."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import batched

from sqlalchemy import BigInteger, and_, any_, bindparam, select, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.finance.source import added_charge
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.db.models.commerce import SalesOrder
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Prediction
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOutcome as Outcome
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

from .quality import CurrentProfit, Valuation
from .settlement import (
    _MOVED,
    PACKAGE_LOST,
    Bill,
    _Facts,
    _facts,
    _processing,
    _refund_pending,
    load_ledger,
)


def _eligible(now: datetime):
    return and_(
        Run.model_version == "stage-eb-v15",
        Run.strategy == "age_half",
        Run.valuation_basis == "as_of",
        Run.cutoff_at <= now,
        Run.cost_as_of <= now,
        Run.created_at <= now,
    )


def latest_batch(now: datetime):
    """One complete pool, never resurrect individual orders from older snapshots."""
    today = now.astimezone(REPORTING_TIMEZONE).date()
    return (
        select(Run.run_id, Run.cutoff_at, Run.as_of_date)
        .where(
            _eligible(now),
            (
                # The previous day's last pool bridges midnight until close.
                # Both the official close and today's runs have later cutoffs.
                (Run.as_of_date.in_((today, today - timedelta(days=1))))
                & Run.manifest["data_flags"].bool_op("?")("production_intraday")
            )
            | (
                (Run.as_of_date == today - timedelta(days=1))
                & Run.manifest["data_flags"].bool_op("?")("production_daily")
            ),
        )
        .order_by(Run.cutoff_at.desc(), Run.created_at.desc(), Run.run_id.desc())
        .limit(1)
    )


def _valuations(shop_pk: int, keys: Collection[int], now: datetime):
    latest = latest_batch(now).subquery()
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
            Outcome.evidence["reason_codes"]
            .bool_op("?")("estimated_cost")
            .label("estimated_cost"),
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
    # A paid adjustment can reduce a sale's cumulative net to zero or below.
    # That cannot carry the audit label "sale". Retrieve only the inventory
    # basis and transaction IDs of the last confirmation, never its payout.
    prior = (
        select(
            Outcome.outcome.label("prior_outcome"),
            Outcome.cost_cny.label("prior_cost"),
            Outcome.evidence["transaction_pks"].label("prior_transactions"),
        )
        .where(
            outcome.c.status == "provisional",
            outcome.c.outcome.is_(None),
            outcome.c.net_vnd <= 0,
            Outcome.shop_pk == shop_pk,
            Outcome.order_pk == SalesOrder.id,
            Outcome.status == "confirmed",
            Outcome.observed_at < outcome.c.observed_at,
        )
        .order_by(Outcome.observed_at.desc())
        .limit(1)
        .correlate(SalesOrder, outcome)
        .lateral()
    )
    return (
        select(
            SalesOrder.id,
            SalesOrder.status.label("order_status"),
            SalesOrder.shipped_at,
            SalesOrder.delivered_at,
            SalesOrder.cancelled_at,
            Prediction.expected_cny,
            Prediction.cost_cny.label("model_cost"),
            Prediction.selected_model,
            Prediction.features["parameters"]["recovery_probability"].astext.label(
                "recovery_probability"
            ),
            Prediction.features["event_times"]
            .bool_op("?")("cancelled")
            .label("model_cancelled"),
            Prediction.features["overseas_age"].astext.label("model_overseas_age"),
            Prediction.features["parameters"]["statement_net_vnd"].astext.label(
                "statement_net_vnd"
            ),
            latest.c.cutoff_at,
            outcome,
            prior,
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
        .outerjoin(prior, true())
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


def _verified_costs(
    session: Session, shop_pk: int, now: datetime, orders: dict[int, _Facts]
) -> dict[int, Decimal]:
    """Keep verified costs after a paid order leaves the daily forecast pool.

    Deliberately exclude expected profit from this query. A prior receipt can
    substantiate the same inventory, never the current expected payout.
    """
    if not orders:
        return {}
    snapshots = (
        select(Prediction.order_pk, Prediction.cost_cny, Prediction.features["lines"])
        .join(Run, Run.run_id == Prediction.run_id)
        .where(
            Prediction.shop_pk == shop_pk,
            Prediction.order_pk.in_(orders.keys()),
            Run.as_of_date < now.astimezone(REPORTING_TIMEZONE).date(),
            _eligible(now),
            Run.manifest["data_flags"].bool_op("?")("production_daily"),
        )
        .order_by(Run.as_of_date.desc(), Run.created_at.desc(), Run.run_id.desc())
    )
    result: dict[int, Decimal] = {}
    for key, cost, priced in session.execute(snapshots):
        if key in result or not priced:
            continue
        lines = {l.id: (l.spu_pk, l.quantity) for l in orders[key].lines}
        if len(lines) == len(priced) and lines == {
            item.get("line_pk"): (item.get("spu_pk"), item.get("qty"))
            for item in priced
            if item.get("source") in {"manual", "purchase"}
        }:
            result[key] = cost
    return result


def _model_cost(row) -> Decimal | None:
    """Mirror the cost terms in serving.score from the frozen prediction."""
    cost = row.model_cost
    if cost is None or cost == 0:
        return cost
    try:
        if row.selected_model == "v14":
            # Without a recovery probability we still know the archived
            # contribution, but not the split between revenue and expense.
            if row.recovery_probability is None:
                return None
            recovery = Decimal(row.recovery_probability)
            if not recovery.is_finite() or not 0 <= recovery <= 1:
                return None
            return cost * (1 - recovery)
        if row.selected_model == "processing" and row.model_cancelled:
            if row.model_overseas_age is None or row.statement_net_vnd is None:
                return None
            net = Decimal(row.statement_net_vnd)
            if not net.is_finite():
                return None
            if int(row.model_overseas_age) < 0 and net == 0:
                return Decimal(0)
    except (InvalidOperation, ValueError):
        return None
    return cost


def _recognized(
    revenue: Decimal,
    cost: Decimal,
    *,
    provisional: bool = False,
    default_cost: bool = False,
    forecast: Valuation | None = None,
) -> Valuation:
    """Use one contribution for both columns unless V15 still owns the forecast."""
    current = CurrentProfit(revenue - cost, cost, default_cost)
    if forecast is not None:
        return replace(forecast, current=current)
    return Valuation(current.contribution, provisional or default_cost, cost, current)


def _value(
    row,
    evidence: _Facts,
    bill: Bill | None,
    *,
    confirmed: bool,
    cancelled: bool,
    package_lost: bool,
    return_loss: bool,
    cost: Decimal | None,
    default_cost: bool,
    sales: Decimal | None,
    fx: Decimal,
    session: Session | None = None,
) -> Valuation:
    model = Valuation(row.expected_cny, cost=_model_cost(row))
    if evidence.open_case or (row.open_case and evidence.success_refund is None):
        return model
    if confirmed:
        cost, fx = row.cost_cny, row.fx_vnd_per_cny
        default_cost = False
    elif row.status == "provisional" and row.fx_vnd_per_cny is not None:
        # The reconciler carries the original settlement FX across a reopening.
        fx = row.fx_vnd_per_cny
    if _refund_pending(evidence, bill):
        # The original PAID receipt can predate a successful full refund.
        # Do not recognize those proceeds or deduct the customer refund twice.
        if (
            evidence.success_refund
            and sales
            and sales > 0
            and evidence.refund >= sales
            and cost is not None
            and (not cancelled or package_lost or return_loss)
            and (bill is None or bill.paid or _processing(bill))
        ):
            net = min(Decimal(0), bill.net_vnd) if bill else Decimal(0)
            return _recognized(
                net / fx, cost, provisional=True, default_cost=default_cost
            )
        return model
    # A fully paid, fee-only revision still has a known contribution after
    # reconciliation. Require the original transactions plus a new one.
    if (
        not confirmed
        and bill is not None
        and bill.paid
        and bill.net_vnd <= 0
        and row.net_vnd == bill.net_vnd
        and row.prior_outcome == "sale"
        and row.prior_transactions
        and added_charge(session, row.prior_transactions, bill.transaction_pks)
        and row.fx_vnd_per_cny is not None
        and not (cancelled or package_lost or evidence.refunded or bill.refund_vnd)
        and (
            row.order_status in {"DELIVERED", "COMPLETED"}
            or row.delivered_at
            or evidence.delivered
        )
    ):
        # An unclassified payout can still carry a verified price correction.
        # Never let a missing or estimated quote displace a confirmed cost.
        revised_cost = (
            row.cost_cny
            if row.cost_cny is not None and row.estimated_cost is False
            else row.prior_cost
        )
        return _recognized(bill.net_vnd / fx, revised_cost)
    # Paid fee adjustments can arrive without a return or a loss event.
    # Use the revised cumulative net with the original basis. Incomplete
    # evidence alone cannot supersede an ordinary confirmed payment.
    recheck = PACKAGE_LOST in evidence.codes or evidence.success_refund is not None
    if (
        confirmed
        and not (package_lost and row.outcome == "recovered")
        and (not recheck or bill is None or (bill.paid and bill.net_vnd == row.net_vnd))
    ):
        net = row.net_vnd
        if (
            bill is not None
            and bill.paid
            and bill.net_vnd != net
            and _current_payment(row, bill)
        ):
            net = bill.net_vnd
        locked_cost = Decimal(0) if row.outcome == "recovered" else row.cost_cny
        return _recognized(net / fx, locked_cost)

    # A terminal loss can arrive after the forecast or contradict a model
    # assumption of domestic recovery. The original prediction stays frozen.
    if package_lost and cost is not None:
        if bill is None:
            return _recognized(
                Decimal(0), cost, provisional=True, default_cost=default_cost
            )
        if _processing(bill):
            return _recognized(
                bill.net_vnd / fx, cost, provisional=True, default_cost=default_cost
            )

    # Processing cash is visible today. Keep yesterday's official forecast
    # intact until payment, even if the bill or FX changed since that run.
    preferred = None
    if bill is not None and not bill.paid:
        if not _processing(bill):
            return model
        if model.amount is not None:
            preferred = model
    if cancelled and not package_lost:
        if bill is None and model.amount is not None and not return_loss:
            return model
        if not return_loss:
            if _recovered(row, evidence, bill):
                return _recognized(
                    Decimal(0),
                    Decimal(0),
                    provisional=bill is not None and not bill.paid,
                    forecast=preferred,
                )
            return model
        # A positive payment contradicts an ordinary overseas return. Only
        # a documented lost package supports a positive compensation amount.
        if bill is not None and bill.net_vnd > 0:
            return model
    # Only PAID receipts need evidence of a fresh payment after reopening.
    # A validated PROCESSING bill remains an estimate across audit runs.
    elif not package_lost and (
        bill is None or (bill.paid and not _current_payment(row, bill))
    ):
        return model

    if cost is None:
        return model
    if bill is None:
        return _recognized(
            Decimal(0),
            cost,
            provisional=True,
            default_cost=default_cost,
            forecast=model if model.amount is not None else None,
        )
    return _recognized(
        bill.net_vnd / fx,
        cost,
        provisional=not bill.paid,
        default_cost=default_cost,
        forecast=preferred,
    )


def contributions(
    session: Session,
    *,
    shop_pk: int,
    now: datetime,
    costs: dict[int, Decimal | None],
    default_costs: set[int],
    sales: dict[int, Decimal],
    cancelled: set[int],
    losses: set[int],
    vnd_per_cny: Decimal,
) -> dict[int, Valuation]:
    """Price each order once and distinguish provisional values from coverage."""
    if not costs:
        return {}
    rows = {r.id: r for r in session.execute(_valuations(shop_pk, costs.keys(), now))}
    values: dict[int, Valuation] = {}
    confirmed = {
        key
        for key, row in rows.items()
        if row.status == "confirmed"
        and (row.expected_cny is None or row.observed_at >= row.cutoff_at)
    }
    # Even a confirmed order may have a later paid adjustment. Load the
    # cumulative ledger alongside the reconciler's case and movement facts.
    for batch in batched(sorted(rows), 1000):
        bills = load_ledger(session, list(batch), now)
        facts = _facts(session, list(batch), now)
        # A delivery recorded on the order supersedes a stale parcel scan
        # for both income and cost. Keep ordinary paid sales on their basis.
        lost = {
            k
            for k, f in facts.items()
            if f.package_lost
            and not rows[k].delivered_at
            and rows[k].order_status not in {"DELIVERED", "COMPLETED"}
        }
        verified = _verified_costs(
            session,
            shop_pk,
            now,
            {
                k: f
                for k, f in facts.items()
                if k in default_costs
                and k not in confirmed
                and costs[k] is not None
                and (k in lost or k in losses or f.success_refund is not None)
            },
        )
        for key, evidence in facts.items():
            values[key] = _value(
                rows[key],
                evidence,
                bills.get(key),
                confirmed=key in confirmed,
                cancelled=key in cancelled,
                package_lost=key in lost,
                return_loss=key in losses,
                cost=verified.get(key, costs[key]),
                default_cost=key in default_costs and key not in verified,
                sales=sales.get(key),
                fx=vnd_per_cny,
                session=session,
            )
    return values
