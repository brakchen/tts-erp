"""结算事实与分类：订单事实、退款/包裹证据、四类结果与成本归集。"""


from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import groupby
from typing import Any, Literal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, load_only

from tts_erp_v2.analytics.forecast_audit._settlement_ledger import _ZERO, Bill, _digest
from tts_erp_v2.db.models.after_sales import Case, CaseLine
from tts_erp_v2.db.models.commerce import SalesOrder
from tts_erp_v2.db.models.commerce import SalesOrderLine as Line
from tts_erp_v2.db.models.fulfillment import Shipment, TrackingEvent
from tts_erp_v2.db.models.integration import RawRecord as Raw
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOutcome as Outcome

from .pricing import Prices
from .records import Signal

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
