"""Read finance as of a cutoff and append changes to the original forecast pool."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from itertools import batched, groupby
from typing import Any, Literal

from sqlalchemy import and_, case, func, or_, select, true, union
from sqlalchemy.orm import Session, aliased, load_only

from tts_erp_v2.analytics.finance import source as finance_source
from tts_erp_v2.db.constants import FINANCE_NEXT_READ
from tts_erp_v2.db.models.after_sales import Case, CaseLine
from tts_erp_v2.db.models.commerce import SalesOrder
from tts_erp_v2.db.models.commerce import SalesOrderLine as Line
from tts_erp_v2.db.models.finance import SettlementComponent as Component
from tts_erp_v2.db.models.finance import SettlementStatement as Statement
from tts_erp_v2.db.models.finance import SettlementTransaction as Tx
from tts_erp_v2.db.models.fulfillment import Shipment, TrackingEvent
from tts_erp_v2.db.models.integration import RawRecord as Raw
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Order
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOutcome as Outcome
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

from .pricing import Prices, load_prices
from .records import Evidence, Observation, Signal
from .repository import save_outcomes

_STATEMENTS = "/finance/202309/statements"
_ZERO = Decimal(0)
PACKAGE_LOST = 100101
REFUND_SUCCESS = "RETURN_OR_REFUND_REQUEST_SUCCESS"
_MOVED = {
    30201,
    38301,
    40601,
    40801,
    41001,
    41101,
    41801,
    41901,
    50101,
    80101,
    PACKAGE_LOST,
    *range(70201, 70209),
}
Label = Literal["sale", "partial", "full_loss", "recovered"]


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Bill:
    paid: bool
    net_vnd: Decimal | None
    transaction_pks: tuple[int, ...]
    refund_vnd: Decimal = _ZERO
    reason_codes: tuple[str, ...] = ()
    signals: tuple[Signal, ...] = ()
    source_sha256: str = ""


def _processing(bill: Bill) -> bool:
    flags = set(bill.reason_codes)
    return (
        bill.net_vnd is not None
        and "payment_processing" in flags
        and flags <= {"payment_paid", "payment_processing", "raw_settlement"}
    )


def _raw_at(endpoint, external_id, cutoff: datetime, owner):
    # Legacy finance ingestion pointed A -> B -> A back to the FIRST A.
    # Use that pointer only if the link was already visible at cutoff and
    # is newer than the last capture. Ordinary refreshes of the latest raw
    # must not change first_seen_at or manufacture a settlement revision.
    newest = func.first_value(Raw.id).over(
        order_by=(Raw.captured_at.desc(), Raw.id.desc())
    )
    effective_at = case(
        (
            and_(
                Raw.id == owner.raw_record_id,
                Raw.id != newest,
                owner.updated_at < cutoff,
            ),
            owner.updated_at,
        ),
        else_=Raw.captured_at,
    ).label("effective_at")
    return (
        select(
            Raw.id,
            Raw.payload,
            effective_at,
            func.greatest(Raw.synced_at, Raw.captured_at, effective_at).label("seen"),
        )
        .where(
            Raw.endpoint == endpoint,
            Raw.external_id == external_id,
            Raw.synced_at < cutoff,
            Raw.captured_at < cutoff,
        )
        .order_by(effective_at.desc(), Raw.id.desc())
        .limit(1)
        .correlate(Tx, Statement)
        .lateral()
    )


def _ledger_query(ids: tuple[int, ...], cutoff: datetime):
    # UNION allows all three ownership paths without multiplying the cash amount.
    links = union(
        select(Tx.order_pk.label("owner"), Tx.id).where(Tx.order_pk.in_(ids)),
        select(Line.order_pk, Tx.id)
        .join(Tx, Tx.sales_order_line_id == Line.id)
        .where(Line.order_pk.in_(ids)),
        select(Case.order_pk, Tx.id)
        .join(Tx, Tx.after_sales_case_id == Case.id)
        .where(Case.order_pk.in_(ids)),
    ).subquery()
    header_alias = _raw_at(
        _STATEMENTS, Statement.external_statement_id, cutoff, Statement
    )
    header = header_alias.c
    row_alias = _raw_at(
        _STATEMENTS + "/" + Statement.external_statement_id + "/statement_transactions",
        Tx.external_transaction_id,
        cutoff,
        Tx,
    )
    row = row_alias.c
    refund = aliased(Component)
    raw_net = row.payload["settlement_amount"]
    raw_refund = row.payload["customer_refund_amount"]

    def visible(component, code):
        # Components are upserted in place. A later change can only be replayed
        # through the matching historical raw version.
        return and_(
            component.transaction_id == Tx.id,
            component.component_code == code,
            component.created_at < cutoff,
            component.updated_at < cutoff,
        )

    return (
        select(
            links.c.owner,
            Tx.id.label("pk"),
            Tx.order_pk,
            Line.order_pk.label("line_order"),
            Case.order_pk.label("case_order"),
            Statement.statement_time,
            header.id.label("header_id"),
            header.payload["payment_status"].astext.label("payment"),
            row.id.label("raw_id"),
            (row.payload["order_id"].astext == SalesOrder.order_id).label(
                "order_matches"
            ),
            (
                func.coalesce(
                    row.payload["transaction_id"].astext, row.payload["id"].astext
                )
                == Tx.external_transaction_id
            ).label("tx_matches"),
            func.coalesce(raw_net["value"].astext, raw_net.astext).label("raw_net"),
            func.coalesce(raw_refund["value"].astext, raw_refund.astext).label(
                "raw_refund"
            ),
            func.coalesce(
                row.payload["settlement_amount_currency"].astext,
                raw_net["currency"].astext,
                row.payload["currency"].astext,
                header.payload["currency"].astext,
            ).label("raw_currency"),
            func.coalesce(
                row.payload["customer_refund_amount_currency"].astext,
                raw_refund["currency"].astext,
            ).label("raw_refund_currency"),
            Component.amount,
            Component.currency,
            refund.amount.label("refund"),
            refund.currency.label("refund_currency"),
            func.greatest(
                Tx.synced_at,
                Statement.synced_at,
                Tx.transaction_time,
                Statement.statement_time,
                header.seen,
                row.seen,
                Component.created_at,
                refund.created_at,
            ).label("seen"),
        )
        .select_from(links)
        .join(Tx, Tx.id == links.c.id)
        .join(Statement, Statement.id == Tx.settlement_statement_id)
        .join(SalesOrder, SalesOrder.id == links.c.owner)
        .outerjoin(Line, Line.id == Tx.sales_order_line_id)
        .outerjoin(Case, Case.id == Tx.after_sales_case_id)
        .outerjoin(header_alias, true())
        .outerjoin(row_alias, true())
        .outerjoin(Component, visible(Component, "SETTLEMENT"))
        .outerjoin(refund, visible(refund, "CUSTOMER_REFUND"))
        .where(
            func.greatest(
                Statement.statement_time,
                Statement.synced_at,
                Tx.transaction_time,
                Tx.synced_at,
            )
            < cutoff
        )
        .order_by(links.c.owner, Tx.id)
    )


def _number(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        d = Decimal(value)
        return (
            d
            if d.is_finite()
            and d.adjusted() < 16
            and d == d.quantize(Decimal("0.0001"))
            else None
        )
    except InvalidOperation:
        return None


def _bill(rows) -> Bill:
    flags: set[str] = set()
    evidence = []
    pks = []
    signals = []
    net = refund = _ZERO
    for r in rows:
        payment = (
            r.payment if r.payment in {"PAID", "PROCESSING", "FAILED"} else "UNKNOWN"
        )
        flags.add(f"payment_{payment.lower()}")
        if r.statement_time is None:
            flags.add("missing_statement_time")
        else:
            signals.append(
                Signal(
                    code=f"statement.{r.pk}.{payment}",
                    happened_at=r.statement_time,
                    first_seen_at=r.seen,
                )
            )
        evidence.append(
            (
                r.pk,
                # Re-fetching an unchanged statement produces new raw IDs.
                # The economic revision is tied to the transaction and its contents.
                payment,
                r.amount,
                r.refund,
                r.raw_net,
                r.raw_refund,
            )
        )
        if {r.order_pk, r.line_order, r.case_order} - {None} != {r.owner}:
            flags.add("ambiguous_transaction")
            continue
        pks.append(r.pk)
        if r.order_matches is False or r.tx_matches is False:
            flags.add("transaction_mismatch")
            continue
        if r.raw_id is not None and r.raw_net is None:
            # Component upserts leave the previous amount in place when a
            # correction omits settlement_amount. Explicit zero remains valid.
            flags.add("missing_settlement")
            continue
        if (
            r.currency not in {None, "VND"}
            or r.refund_currency not in {None, "VND"}
            or r.raw_currency not in {None, "VND"}
            or r.raw_refund_currency not in {None, "VND"}
        ):
            flags.add("non_vnd")
            continue
        amount = r.amount
        if amount is None:
            # Finance ingestion intentionally omits components without payment_id.
            # Only a verifiable raw order, transaction and currency can fill the gap.
            if r.order_matches and r.tx_matches and r.raw_currency == "VND":
                amount = _number(r.raw_net)
                flags.add("raw_settlement")
        elif r.raw_net is not None and _number(r.raw_net) != amount:
            flags.add("component_mismatch")
        if amount is None or not amount.is_finite():
            flags.add("missing_settlement")
            continue
        net += amount
        raw_refund = _number(r.raw_refund)
        if (r.refund is not None and not r.refund.is_finite()) or (
            r.raw_refund is not None
            and (
                raw_refund is None or (r.refund is not None and r.refund != raw_refund)
            )
        ):
            flags.add("refund_mismatch")
            continue
        # CUSTOMER_REFUND is already included in SETTLEMENT. Use it for classification only.
        refund += r.refund if r.refund is not None else (raw_refund or _ZERO)
    invalid = flags & {
        "missing_settlement",
        "component_mismatch",
        "ambiguous_transaction",
        "transaction_mismatch",
        "non_vnd",
    }
    paid = "payment_paid" in flags and flags <= {"payment_paid", "raw_settlement"}
    return Bill(
        paid,
        None if invalid else net,
        tuple(pks),
        abs(refund),
        tuple(sorted(flags)),
        tuple(signals),
        _digest(evidence),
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


@dataclass
class _Facts:
    lines: list[Line] = field(default_factory=list)
    signals: list[Signal] = field(default_factory=list)
    codes: set[int] = field(default_factory=set)
    returned: set[int] = field(default_factory=set)
    refund: Decimal = _ZERO
    refunded: bool = False
    unpriced_complete: bool = False
    # None: no SUCCESS case. Zero: at least one amount cannot be verified.
    success_refund: Decimal | None = None
    cancel_complete: bool = False
    delivered: bool = False
    shipped: bool = False
    package_lost: bool = False
    open_case: bool = False


def _refund_amount(amount: Decimal | None, currency: str | None) -> Decimal:
    if currency == "VND" and amount is not None and Decimal(amount).is_finite():
        return abs(Decimal(amount))
    return _ZERO


def _refund_pending(f: _Facts, bill: Bill | None) -> bool:
    """An older paid sale can predate a successful refund by weeks."""
    # Compare cumulative refunds across all cases. An old partial refund
    # cannot also cover a subsequent SUCCESS on the same order.
    return f.success_refund is not None and (
        f.success_refund == 0
        or f.unpriced_complete
        or bill is None
        or bill.refund_vnd < f.refund
    )


def _missing_packages(recorded: set[str], packages: Any, lines: Any) -> bool:
    # Order ingestion may materialize just the first package. Check both
    # declarations, including a split visible only on the order lines.
    headers = packages if isinstance(packages, list) else []
    items = lines if isinstance(lines, list) else []
    declared = {
        str(key)
        for entry in headers
        if isinstance(entry, dict)
        and (key := entry.get("id") or entry.get("package_id"))
    }
    if not declared <= recorded or len(headers) > len(recorded):
        return True
    declared.update(
        str(line["package_id"])
        for line in items
        if isinstance(line, dict) and line.get("package_id")
    )
    if len(headers) > 1 and len(declared) < len(headers):
        return True
    # A single package without a header ID can use the order ID as its stub.
    return len(declared) > 1 and not declared <= recorded


def _facts(session: Session, ids: list[int], cutoff: datetime) -> dict[int, _Facts]:
    facts = {pk: _Facts() for pk in ids}
    for line in session.scalars(
        select(Line)
        .options(
            load_only(
                Line.order_pk,
                Line.quantity,
                Line.unit_price,
                Line.currency,
                Line.spu_pk,
            )
        )
        .where(Line.order_pk.in_(ids), Line.synced_at < cutoff)
        .order_by(Line.id)
    ):
        facts[line.order_pk].lines.append(line)

    shipments: dict[int, dict[int, str]] = defaultdict(dict)
    for owner, package, external, shipped, delivered in session.execute(
        select(
            Shipment.order_pk,
            Shipment.id,
            Shipment.external_package_id,
            Shipment.shipped_at,
            Shipment.delivered_at,
        ).where(Shipment.order_pk.in_(ids), Shipment.synced_at < cutoff)
    ):
        shipments[owner][package] = external
        facts[owner].shipped |= shipped is not None and shipped < cutoff
        facts[owner].delivered |= delivered is not None and delivered < cutoff
    events = (
        select(
            Shipment.order_pk,
            TrackingEvent.shipment_id,
            TrackingEvent.action_code,
            TrackingEvent.event_at,
            TrackingEvent.synced_at,
        )
        .join(TrackingEvent, TrackingEvent.shipment_id == Shipment.id)
        .where(
            Shipment.order_pk.in_(ids),
            Shipment.synced_at < cutoff,
            TrackingEvent.synced_at < cutoff,
            TrackingEvent.event_at < cutoff,
            TrackingEvent.action_code.in_(_MOVED | {110101}),
        )
        .order_by(TrackingEvent.id)
    )
    latest: dict[int, tuple[datetime, int]] = {}
    for owner, package, code, event, seen in session.execute(events):
        f = facts[owner]
        f.codes.add(code)
        if package not in latest or event >= latest[package][0]:
            latest[package] = (event, code)
        f.signals.append(
            Signal(
                code=f"tracking.{code}",
                happened_at=event,
                first_seen_at=max(event, seen),
            )
        )

    # One lost parcel must not write off an entire split shipment.
    for owner, packages in shipments.items():
        f = facts[owner]
        f.package_lost = (
            not f.delivered
            and not f.codes & {50101, 80101, 110101}
            and all(p in latest and latest[p][1] == PACKAGE_LOST for p in packages)
        )

    lost = [pk for pk, f in facts.items() if f.package_lost]
    if lost:
        raw_orders = (
            select(SalesOrder.id, Raw.payload["packages"], Raw.payload["line_items"])
            .join(Raw, Raw.id == SalesOrder.raw_record_id)
            .where(
                SalesOrder.id.in_(lost),
                Raw.synced_at < cutoff,
                Raw.captured_at < cutoff,
            )
        )
        for owner, headers, items in session.execute(raw_orders):
            if _missing_packages(set(shipments[owner].values()), headers, items):
                facts[owner].package_lost = False

    cases = (
        select(
            Case.id,
            Case.order_pk,
            Case.case_type,
            Case.status,
            Case.refund_amount,
            Case.currency,
            Case.updated_at_source,
            func.greatest(Case.synced_at, Raw.captured_at, Raw.synced_at).label("seen"),
            CaseLine.sales_order_line_id,
        )
        .outerjoin(
            CaseLine, and_(CaseLine.case_id == Case.id, CaseLine.created_at < cutoff)
        )
        .outerjoin(Raw, Raw.id == Case.raw_record_id)
        .where(Case.order_pk.in_(ids), Case.synced_at < cutoff)
        .order_by(Case.id, CaseLine.id)
    )
    for _, records in groupby(session.execute(cases), key=lambda r: r.id):
        group = list(records)
        case = group[0]
        f = facts[case.order_pk]
        when = case.updated_at_source
        if case.seen >= cutoff or (when and when >= cutoff):
            f.open_case = True
            continue
        if case.status == "CANCELLATION_REQUEST_COMPLETE":
            f.cancel_complete = True
        elif case.status in {"RETURN_OR_REFUND_REQUEST_COMPLETE", REFUND_SUCCESS}:
            f.refunded = True
            amount = _refund_amount(case.refund_amount, case.currency)
            f.refund += amount
            if case.status == REFUND_SUCCESS:
                if amount == 0:
                    f.success_refund = _ZERO
                elif f.success_refund != 0:
                    f.success_refund = (f.success_refund or _ZERO) + amount
            elif not amount:
                f.unpriced_complete = True
            if case.case_type == "RETURN_AND_REFUND":
                f.returned.update(
                    r.sales_order_line_id for r in group if r.sales_order_line_id
                )
        elif case.status in {
            "CANCELLATION_REQUEST_REJECTED",
            "REFUND_OR_RETURN_REQUEST_REJECT",
            "RETURN_OR_REFUND_REQUEST_CANCEL",
            "RETURN_OR_REFUND_REQUEST_REJECTED",
            "RETURN_OR_REFUND_REQUEST_CANCELLED",
        }:
            continue
        else:
            f.open_case = True
            continue
        if when:
            f.signals.append(
                Signal(
                    code=f"case.{case.id}.{case.status}",
                    happened_at=when,
                    first_seen_at=max(when, case.seen),
                )
            )
    return facts


def _classify(
    order: SalesOrder, f: _Facts, bill: Bill | None, reasons: set[str], cutoff: datetime
) -> Label | None:
    if f.open_case:
        reasons.add("open_case")
        return None
    if _refund_pending(f, bill):
        reasons.add("refund_pending")
        return None
    if bill is not None and bill.net_vnd is None:
        return None
    overseas_return = {38301, 80101} <= f.codes
    delivered = (
        f.delivered
        or 50101 in f.codes
        or (order.delivered_at is not None and order.delivered_at < cutoff)
        or order.status in {"DELIVERED", "COMPLETED"}
    )
    net = bill.net_vnd if bill else None
    if f.package_lost and not delivered:
        reasons.add("package_lost")
        if net is None:
            return None
        if net > 0:
            # Positive compensation reduces the financial loss. The goods
            # are still gone: partial keeps the original cost in the P&L.
            reasons.add("loss_compensation")
            return "partial"
        return "full_loss"
    cancelled = order.cancelled_at is not None and order.cancelled_at < cutoff
    if cancelled or order.status == "CANCELLED":
        if overseas_return and net is not None and net <= 0:
            reasons.add("overseas_return")
            return "full_loss"
        if delivered or f.codes & _MOVED or f.refunded:
            return None
        if net == 0 and 110101 in f.codes and bill and not bill.refund_vnd:
            reasons.add("domestic_return")
            return "recovered"
        # Reversing the buyer's payment on a cancelled, never-shipped
        # order does not imply a return of shipped inventory.
        if (
            cancelled
            and order.status == "CANCELLED"
            and f.cancel_complete
            and not f.shipped
            and order.shipped_at is None
            and (bill is None or net == 0)
        ):
            reasons.add("cancelled_before_dispatch")
            return "recovered"
        return None
    if net is None or bill is None:
        return None
    if not delivered:
        if overseas_return and net < 0:
            reasons.add("overseas_return")
            return "full_loss"
        return None
    complete_lines = bool(f.lines) and all(
        l.unit_price is not None and l.currency == "VND" and l.quantity for l in f.lines
    )
    gmv = sum(l.quantity * l.unit_price for l in f.lines) if complete_lines else 0
    full = (
        bool(f.lines) and all(l.quantity == 1 and l.id in f.returned for l in f.lines)
    ) or (gmv > 0 and max(f.refund, bill.refund_vnd) >= gmv)
    if full:
        reasons.add("full_refund")
        return "full_loss" if net <= 0 else None
    if f.refunded or bill.refund_vnd > 0:
        reasons.add("refund")
        return "partial" if net > 0 else None
    return "sale" if net > 0 else None


def _cost(
    shop: int,
    lines: list[Line],
    prices: Prices | None,
    reasons: set[str],
    locked: Outcome | None,
) -> tuple[Decimal | None, str | None]:
    if (
        prices is None
        or not lines
        or any(l.quantity is None or l.quantity <= 0 for l in lines)
    ):
        reasons.add("missing_cost")
        return None, None
    cost = _ZERO
    versions = []
    conversion = ""
    for line in lines:
        unit, source, version = prices.cost(shop, line.spu_pk)
        if source in {"shop_median", "default"}:
            reasons.add("estimated_cost")
            version = source
        # Non-CNY manual quotes include the source price and a separate FX
        # snapshot. Reuse the confirmed valuation while source prices are stable.
        source_version, separator, fx_id = version.partition("/fx/")
        if separator:
            conversion = f"/fx/{fx_id}"
        versions.append(
            (
                line.id,
                line.quantity,
                source,
                source_version,
                None if separator else unit,
            )
        )
        cost += unit * line.quantity
    digest = _digest(versions)
    if locked is not None:
        old = locked.evidence.get("cost_version")
        if old and old.partition("/fx/")[0] == digest:
            return locked.cost_cny, old
    return cost, digest + conversion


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
