"""Read finance as of a cutoff and append changes to the original forecast pool."""


from __future__ import annotations

from datetime import UTC
from itertools import batched

from sqlalchemy import or_

from tts_erp_v2.analytics.finance import source as finance_source
from tts_erp_v2.analytics.forecast_audit._settlement_facts import (
    _MOVED,
    PACKAGE_LOST,
    REFUND_SUCCESS,
    CaseLine,
    Label,
    Literal,
    Outcome,
    Prices,
    Session,
    Shipment,
    TrackingEvent,
    _classify,
    _cost,
    _Facts,
    _facts,
    _missing_packages,
    _refund_amount,
    _refund_pending,
    defaultdict,
    field,
    groupby,
    load_only,
)
from tts_erp_v2.analytics.forecast_audit._settlement_ledger import (
    _STATEMENTS,
    _ZERO,
    Any,
    Bill,
    Case,
    Component,
    Decimal,
    InvalidOperation,
    Line,
    Raw,
    SalesOrder,
    Signal,
    Statement,
    Tx,
    _bill,
    _digest,
    _ledger_query,
    _number,
    _processing,
    _raw_at,
    aliased,
    and_,
    case,
    dataclass,
    datetime,
    func,
    hashlib,
    json,
    select,
    true,
    union,
)
from tts_erp_v2.db.constants import FINANCE_NEXT_READ
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Order
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

from .pricing import load_prices
from .records import Evidence, Observation
from .repository import save_outcomes

__all__ = (
    "FINANCE_NEXT_READ",
    "PACKAGE_LOST",
    "REFUND_SUCCESS",
    "UTC",
    "_MOVED",
    "_STATEMENTS",
    "_ZERO",
    "Any",
    "Bill",
    "Case",
    "CaseLine",
    "Component",
    "Decimal",
    "Evidence",
    "InvalidOperation",
    "Label",
    "Line",
    "Literal",
    "Observation",
    "Order",
    "Outcome",
    "Prices",
    "Raw",
    "Run",
    "SalesOrder",
    "Session",
    "Shipment",
    "Signal",
    "Statement",
    "TrackingEvent",
    "Tx",
    "_Facts",
    "_bill",
    "_classify",
    "_cost",
    "_digest",
    "_facts",
    "_ledger_query",
    "_missing_packages",
    "_number",
    "_observation",
    "_processing",
    "_raw_at",
    "_refund_amount",
    "_refund_pending",
    "aliased",
    "and_",
    "batched",
    "case",
    "dataclass",
    "datetime",
    "defaultdict",
    "field",
    "finance_source",
    "func",
    "groupby",
    "hashlib",
    "json",
    "load_ledger",
    "load_only",
    "load_prices",
    "or_",
    "save_outcomes",
    "select",
    "sync_outcomes",
    "true",
    "union",
)


def load_ledger(
    session: Session, order_pks: list[int], cutoff: datetime
) -> dict[int, Bill]:
    """Only include issued bills. Every statement must be visible and PAID."""
    if cutoff.utcoffset() is None:
        raise ValueError("ledger requires an aware cutoff")
    result = {}
    for ids in batched(sorted(set(order_pks)), 1000):
        rows = (finance_source.ledger(session, ids, cutoff) if FINANCE_NEXT_READ else session.execute(_ledger_query(ids, cutoff)))
        for owner, records in groupby(rows, key=lambda r: r.owner):
            result[owner] = _bill(records)
    return result


def _observation(
    order: SalesOrder,
    f: _Facts,
    bill: Bill | None,
    prices: Prices | None,
    previous: Outcome | None,
    locked: Outcome | None,
    observed_at: datetime,
) -> Observation | None:
    reasons = set(bill.reason_codes) if bill else {"no_statement"}
    label = _classify(order, f, bill, reasons, observed_at)
    if bill and label is None:
        reasons.add("unresolved_outcome")
    if bill and len(bill.transaction_pks) > 1:
        reasons.add("multiple_transactions")
    net = bill.net_vnd if bill else None
    source = "erp_order"
    pks = bill.transaction_pks if bill else ()
    if pks:
        source = (
            "erp_statement_raw" if "raw_settlement" in reasons else "erp_settlement"
        )
    if bill is None and label == "recovered":
        source = "erp_cancellation"
        net = _ZERO

    cost, version = _cost(order.shop_pk, f.lines, prices, reasons, locked)
    if prices is None:
        reasons.add("missing_fx")
    verified = bill.paid if bill else label == "recovered"
    confirmed = (
        verified
        and label is not None
        and cost is not None
        and prices is not None
        and ("estimated_cost" not in reasons or label == "recovered")
    )
    status = "confirmed" if confirmed else "provisional" if bill else "pending"
    # First confirmed FX is locked across later adjustments and cost corrections.
    # Do not emit a revision solely because today's FX snapshot changed.
    fx = fx_version = None
    if locked:
        fx = locked.fx_vnd_per_cny
        fx_version = locked.evidence.get("fx_version")
    elif prices and confirmed:
        fx = prices.fx
        fx_version = prices.fx_version
    signals = tuple(f.signals) + (bill.signals if bill else ())
    codes = tuple(sorted(reasons))
    fingerprint = _digest(
        (
            order.id,
            status,
            label,
            net,
            cost,
            version,
            fx,
            fx_version,
            codes,
            bill.source_sha256 if bill else None,
            [(s.code, s.happened_at) for s in signals],
        )
    )
    if previous and previous.evidence.get("source_sha256") == fingerprint:
        return None
    return Observation(
        order_pk=order.id,
        shop_pk=order.shop_pk,
        observed_at=observed_at,
        status=status,
        outcome=label,
        net_vnd=net,
        cost_cny=cost,
        fx_vnd_per_cny=fx,
        evidence=Evidence(
            source=source,
            source_sha256=fingerprint,
            transaction_pks=pks,
            reason_codes=codes,
            cost_version=version,
            fx_version=fx_version,
            available_at=observed_at,
            signals=signals,
        ),
    )


def sync_outcomes(
    session: Session, *, observed_at: datetime, order_pks: set[int] | None = None
) -> int:
    """Revisit every archived order, including confirmed ones with late adjustments.

    The caller controls the transaction. No mutable settlement flag is written
    back to the ERP or to the forecast that is being reconciled.
    """
    if observed_at.utcoffset() is None:
        raise ValueError("settlement requires an aware observation time")
    observed_at = observed_at.astimezone(UTC)
    # Serialize the latest-revision check and append across worker retries.
    session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended("reporting.profit_forecast_outcomes", 0)
            )
        )
    )
    archived = (
        select(Order.order_pk)
        .join(Run, Run.run_id == Order.run_id)
        .where(
            Run.cutoff_at <= observed_at,
            Run.cost_as_of <= observed_at,
            Order.shop_pk == SalesOrder.shop_pk,
            Order.order_pk == SalesOrder.id,
        )
    )
    if order_pks is not None:
        archived = archived.where(Order.order_pk.in_(order_pks))
    orders = session.scalars(
        select(SalesOrder)
        .options(
            load_only(
                SalesOrder.shop_pk,
                SalesOrder.status,
                SalesOrder.shipped_at,
                SalesOrder.delivered_at,
                SalesOrder.cancelled_at,
            )
        )
        .where(archived.exists(), SalesOrder.synced_at < observed_at)
        .order_by(SalesOrder.id)
    ).all()
    if not orders:
        return 0
    try:
        prices = load_prices(session, sorted({o.shop_pk for o in orders}), observed_at)
    except LookupError:
        prices = None
    count = 0
    for part in batched(orders, 500):
        ids = [o.id for o in part]
        ledger = load_ledger(session, ids, observed_at)
        facts = _facts(session, ids, observed_at)
        latest = (
            select(
                Outcome.order_pk,
                func.max(Outcome.observed_at).label("latest"),
                func.max(Outcome.observed_at)
                .filter(Outcome.status == "confirmed")
                .label("confirmed"),
            )
            .where(Outcome.order_pk.in_(ids))
            .group_by(Outcome.order_pk)
        ).subquery()
        history = (
            select(Outcome)
            .join(
                latest,
                and_(
                    Outcome.order_pk == latest.c.order_pk,
                    or_(
                        Outcome.observed_at == latest.c.latest,
                        Outcome.observed_at == latest.c.confirmed,
                    ),
                ),
            )
            .order_by(Outcome.observed_at)
        )
        previous = {}
        locked = {}
        for item in session.scalars(history):
            previous[item.order_pk] = item
            if item.status == "confirmed":
                locked[item.order_pk] = item
        updates = []
        for order in part:
            pk = order.id
            if (
                FINANCE_NEXT_READ
                and pk not in ledger
                and pk in locked
                and locked[pk].evidence.get("source") != "erp_cancellation"
            ):
                continue
            prior = previous.get(pk)
            if prior and prior.observed_at > observed_at:
                continue
            update = _observation(
                order,
                facts[pk],
                ledger.get(pk),
                prices,
                prior,
                locked.get(pk),
                observed_at,
            )
            if update is not None:
                updates.append(update)
        if updates:
            count += save_outcomes(session, updates)
    return count
