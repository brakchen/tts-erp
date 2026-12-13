"""Rebuild the outstanding pool from business events visible at Vietnam close."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import batched

from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.orm import Session, load_only

from tts_erp_v2.db.models.after_sales import Case, CaseLine
from tts_erp_v2.db.models.commerce import ChannelProduct as Product
from tts_erp_v2.db.models.commerce import SalesOrder as Order
from tts_erp_v2.db.models.commerce import SalesOrderLine as Line
from tts_erp_v2.db.models.fulfillment import Shipment, TrackingEvent
from tts_erp_v2.db.models.integration import RawRecord as Raw
from tts_erp_v2.jobs.tiktok.after_sales import _parse_case
from tts_erp_v2.jobs.tiktok.orders import _parse_line_payload, _parse_order_payload

from .records import Signal
from .settlement import PACKAGE_LOST, REFUND_SUCCESS, Bill, _refund_amount, load_ledger

RETURN = {*range(70201, 70209), 80101, PACKAGE_LOST, 110101}
MOVE = {
    30201,
    38301,
    40601,
    40801,
    41001,
    41101,
    41801,
    41901,
    *range(70201, 70209),
    80101,
}
INACTIVE = {
    "REFUND_OR_RETURN_REQUEST_REJECT",
    "RETURN_OR_REFUND_REQUEST_CANCEL",
    "RETURN_OR_REFUND_REQUEST_REJECTED",
    "RETURN_OR_REFUND_REQUEST_CANCELLED",
}
COMPLETE = "RETURN_OR_REFUND_REQUEST_COMPLETE"


@dataclass
class Snapshot:
    order_pk: int
    shop_pk: int
    created: datetime
    synced: datetime
    bill: Bill | None
    times: dict[str, datetime] = field(default_factory=dict)
    tracking: dict[int, datetime] = field(default_factory=dict)
    lines: list[tuple[int, int | None, int, Decimal]] = field(default_factory=list)
    signals: list[Signal] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)
    claims: list[tuple[datetime, bool]] = field(default_factory=list)
    returned: set[int] = field(default_factory=set)
    refunded: bool = False
    refund: Decimal = Decimal(0)
    success_refund: Decimal = Decimal(0)

    def track(self, code: int, happened: datetime, seen: datetime) -> None:
        first = max(seen, happened)
        self.tracking[code] = min(first, self.tracking.get(code, first))
        self.signals.append(
            Signal(code=f"tracking.{code}", happened_at=happened, first_seen_at=first)
        )


def _order_versions(session: Session, keys: list[str], cut: datetime) -> dict:
    # Select only the pre-close fields needed to undo an overnight ERP update.
    if not keys:
        return {}
    fields = (
        "id",
        "order_id",
        "update_time",
        "create_time",
        "paid_time",
        "rts_time",
        "ship_time",
        "delivered_time",
        "delivery_time",
        "cancel_time",
        "cancelled_time",
        "currency",
        "line_items",
    )
    stmt = (
        select(Raw.external_id, *(Raw.payload[k] for k in fields))
        .where(
            Raw.endpoint.in_(("/order/202309/orders/search", "/order/202309/orders")),
            Raw.external_id.in_(keys),
            Raw.synced_at < cut,
            Raw.captured_at < cut,
            Raw.payload.is_not(None),
        )
        .order_by(Raw.captured_at, Raw.id)
    )
    versions = {}
    for key, *values in session.execute(stmt):
        data = dict(zip(fields, values, strict=True))
        if (
            not data.get("update_time")
            or str(data.get("id") or data.get("order_id")) != key
        ):
            continue
        parsed = _parse_order_payload(data)
        stamp = parsed["order_modify_time"]
        if (
            not stamp
            or stamp >= cut
            or (key in versions and stamp < versions[key][0]["order_modify_time"])
        ):
            continue
        details = [_parse_line_payload(key, v) for v in data.get("line_items") or []]
        versions[key] = (parsed, {v["external_line_id"]: v for v in details})
    return versions


def _headers(
    session: Session, orders: list[Order], ledger: dict[int, Bill], cut: datetime
) -> dict[int, Snapshot]:
    by_pk = {o.id: o for o in orders}
    stmt = (
        select(Line)
        .options(
            load_only(
                Line.order_pk,
                Line.external_line_id,
                Line.spu_pk,
                Line.quantity,
                Line.unit_price,
                Line.currency,
                Line.updated_at,
            )
        )
        .where(Line.order_pk.in_(by_pk), Line.synced_at < cut)
        .order_by(Line.id)
    )
    lines = session.scalars(stmt).all()
    # Catalog backfills touch the line without changing its parent. Batch
    # these order IDs into the same history read, keeping valid headers.
    changed_headers = {
        o.id
        for o in orders
        if o.updated_at >= cut or (o.order_modify_time and o.order_modify_time >= cut)
    }
    changed_lines: dict[int, set[str]] = defaultdict(set)
    for line in lines:
        if line.updated_at >= cut:
            changed_lines[line.order_pk].add(line.external_line_id)
    keys = [
        o.order_id for o in orders if o.id in changed_headers or o.id in changed_lines
    ]
    versions = _order_versions(session, keys, cut)
    prior_lines = {}
    result = {}
    for o in orders:
        if o.id in changed_headers:
            if o.order_id not in versions:
                raise ValueError("missing pre-close order version")
            data, items = versions[o.order_id]
            prior_lines[o.id] = items.copy()
        else:
            data = {
                k: getattr(o, k)
                for k in (
                    "order_time",
                    "paid_at",
                    "shipped_at",
                    "delivered_at",
                    "cancelled_at",
                    "currency",
                )
            }
        created = data["order_time"] or data["paid_at"]
        if created is None or created >= cut:
            continue
        if data["currency"] not in (None, "VND"):
            raise ValueError("non-VND order in Vietnam model")
        s = Snapshot(o.id, o.shop_pk, created, o.synced_at, ledger.get(o.id))
        s.times.update(created=created, synced=o.synced_at)
        if data["order_time"] is None:
            s.flags.add("paid_time_proxy")
        for key, name in (
            ("shipped_at", "dispatched"),
            ("cancelled_at", "cancelled"),
            ("delivered_at", "delivered"),
        ):
            if data[key] and data[key] < cut:
                s.times[name] = data[key]
        result[o.id] = s
        if o.id in changed_lines and o.id not in changed_headers:
            if o.order_id not in versions:
                raise ValueError("missing pre-close price observation")
            prior_lines[o.id] = {
                key: item
                for key, item in versions[o.order_id][1].items()
                if key in changed_lines[o.id]
            }
    # A post-close FK (even to an existing SPU) is not evidence of the
    # historical product. Resolve the raw product ID in its own shop's
    # pre-close catalog, leaving an unknown association for cost fallback.
    pairs = {
        (by_pk[pk].shop_pk, str(item["external_product_id_snapshot"]))
        for pk, items in prior_lines.items()
        for item in items.values()
        if item["external_product_id_snapshot"]
    }
    products = {}
    if pairs:
        catalog = select(Product.shop_pk, Product.spu_id, Product.id).where(
            Product.synced_at < cut,
            tuple_(Product.shop_pk, Product.spu_id).in_(pairs),
        )
        products = {(shop, key): spu for shop, key, spu in session.execute(catalog)}
    for line in lines:
        pk = line.order_pk
        if pk not in result:
            continue
        if pk in changed_headers or line.updated_at >= cut:
            version = prior_lines[pk].pop(line.external_line_id, None)
            if version is None:
                raise ValueError("order line missing in pre-close response")
            price, qty, currency = (
                version["unit_price"],
                version["quantity"],
                version["currency"],
            )
            product_id = version["external_product_id_snapshot"]
            if product_id:
                spu = products.get((result[pk].shop_pk, str(product_id)))
            else:
                spu = line.spu_pk if line.updated_at < cut else None
        else:
            price, qty, currency = line.unit_price, line.quantity, line.currency
            spu = line.spu_pk
        if (
            currency != "VND"
            or qty is None
            or qty <= 0
            or int(qty) != qty
            or price is None
            or price < 0
        ):
            raise ValueError("invalid quantity, price or currency")
        result[pk].lines.append((line.id, spu, int(qty), price))
    if any(prior_lines.values()):
        raise ValueError("unresolved historical order lines")
    return result


def _tracking(session: Session, rows: dict[int, Snapshot], cut: datetime) -> None:
    packages = select(Shipment.order_pk, Shipment.delivered_at).where(
        Shipment.order_pk.in_(rows),
        Shipment.synced_at < cut,
        Shipment.updated_at < cut,
        Shipment.delivered_at < cut,
    )
    for pk, delivered in session.execute(packages):
        t = rows[pk].times
        t["delivered"] = min(t.get("delivered", delivered), delivered)
    stmt = (
        select(
            Shipment.order_pk,
            TrackingEvent.action_code,
            TrackingEvent.event_at,
            TrackingEvent.synced_at,
        )
        .join(TrackingEvent, TrackingEvent.shipment_id == Shipment.id)
        .where(
            Shipment.order_pk.in_(rows),
            Shipment.synced_at < cut,
            TrackingEvent.synced_at < cut,
            TrackingEvent.updated_at < cut,
            TrackingEvent.event_at < cut,
            TrackingEvent.action_code.in_(MOVE | RETURN | {50101}),
        )
        .order_by(TrackingEvent.id)
    )
    for pk, code, event, seen in session.execute(stmt):
        rows[pk].track(code, event, seen)
    # A later sync can replace tracking rows. Recover their first visible time
    # from the append-only response history, without retaining descriptions.
    changed = (
        select(Shipment.order_pk, Order.order_id)
        .join(Order, Shipment.order_pk == Order.id)
        .where(
            Shipment.order_pk.in_(rows),
            Shipment.synced_at < cut,
            or_(
                Shipment.updated_at >= cut,
                Shipment.id.in_(
                    select(TrackingEvent.shipment_id).where(
                        TrackingEvent.updated_at >= cut
                    )
                ),
            ),
        )
    )
    keys = {
        f"/fulfillment/202309/orders/{key}/tracking": pk
        for pk, key in session.execute(changed)
    }
    if keys:
        raw = (
            select(
                Raw.endpoint, Raw.payload, func.greatest(Raw.synced_at, Raw.captured_at)
            )
            .where(Raw.endpoint.in_(keys), Raw.synced_at < cut, Raw.captured_at < cut)
            .order_by(Raw.id)
        )
        first = set()
        for path, events, seen in session.execute(raw):
            if not isinstance(events, list):
                continue
            for event in events:
                code = int(event.get("action_code") or 0)
                millis = event.get("update_time_millis")
                if (
                    code not in MOVE | RETURN | {50101}
                    or not millis
                    or (path, code) in first
                ):
                    continue
                happened = datetime.fromtimestamp(int(millis) / 1000, tz=cut.tzinfo)
                if happened < cut:
                    rows[keys[path]].track(code, happened, seen)
                    first.add((path, code))
    for s in rows.values():
        for name, codes in (
            ("overseas", {38301}),
            ("failed", {40601, 41001}),
            ("repeated", {40801, 41101, 41801, 41901}),
            ("returning", RETURN),
            ("delivered", {50101}),
        ):
            stamps = [s.tracking[code] for code in codes if code in s.tracking]
            if stamps:
                s.times[name] = min(*stamps, s.times.get(name, cut))
        shipped = min([*s.tracking.values(), s.times.get("dispatched", cut)])
        if shipped < cut:
            s.times["shipped"] = shipped


def _claims(session: Session, rows: dict[int, Snapshot], cut: datetime) -> None:
    cases = list(
        session.scalars(
            select(Case)
            .where(
                Case.order_pk.in_(rows),
                Case.synced_at < cut,
                Case.case_type.in_(("REFUND_ONLY", "RETURN_AND_REFUND")),
            )
            .order_by(Case.id)
        )
    )
    if not cases:
        return
    # Application IDs are shop-scoped. Also match the owning sales order.
    lookup = {c.id: c for c in cases}
    history = {}
    raw = (
        select(
            Case.id,
            func.greatest(Raw.captured_at, Raw.synced_at),
            Raw.payload["return_status"].astext,
            Raw.payload["status"].astext,
            Raw.payload["refund_amount"],
            Raw.payload["return_type"].astext,
            Raw.payload["update_time"].astext,
        )
        .select_from(Case)
        .join(Order, Case.order_pk == Order.id)
        .join(Raw, Raw.external_id == Case.external_case_id)
        .where(
            Raw.endpoint == "/return_refund/202309/returns/search",
            Case.id.in_(lookup),
            Order.shop_pk == Case.shop_pk,
            func.coalesce(
                Raw.payload["order_id"].astext,
                Raw.payload["related_order_id"].astext,
                Raw.payload["order"]["order_id"].astext,
            )
            == Order.order_id,
            Raw.synced_at < cut,
            Raw.captured_at < cut,
            Raw.payload.is_not(None),
        )
        .order_by(func.greatest(Raw.captured_at, Raw.synced_at), Raw.id)
    )
    for key, seen, status, state, money, kind, stamp in session.execute(raw):
        parsed = _parse_case(
            lookup[key].case_type,
            {
                "return_id": key,
                "status": state or status,
                "refund_amount": money,
                "return_type": kind,
                "update_time": int(stamp) if stamp else None,
            },
        )
        if parsed["updated_at_source"] and parsed["updated_at_source"] >= cut:
            continue
        history[key] = (history.get(key, (seen,))[0], seen, parsed)
    items = defaultdict(list)
    for line in session.scalars(
        select(CaseLine)
        .where(
            CaseLine.case_id.in_([c.id for c in cases]),
            CaseLine.created_at < cut,
            CaseLine.updated_at < cut,
        )
        .order_by(CaseLine.id)
    ):
        items[line.case_id].append(line)
    for c in cases:
        s = rows[c.order_pk]
        if c.id in history:
            seen, changed, details = history[c.id]
            state = details["status"]
            amount = details["refund_amount"]
            currency = details["currency"]
            kind = details["case_type"]
        elif c.updated_at < cut and (
            not c.updated_at_source or c.updated_at_source < cut
        ):
            seen, changed = c.synced_at, max(c.synced_at, c.updated_at)
            state, amount, currency, kind = (
                c.status,
                c.refund_amount,
                c.currency,
                c.case_type,
            )
            s.flags.add("case_snapshot")
        else:
            s.flags.add("case_history_missing")
            continue
        s.claims.append((seen, state not in INACTIVE))
        if c.created_at_source and c.created_at_source <= seen:
            s.signals.append(
                Signal(
                    code=f"claim.{c.id}",
                    happened_at=c.created_at_source,
                    first_seen_at=seen,
                )
            )
        s.times[f"case_{c.id}_seen"] = changed
        if state == REFUND_SUCCESS:
            # The case amount is the customer refund, not a second charge
            # on top of its lines. Unpriced claims remain risk signals.
            refund = _refund_amount(amount, currency)
            if not refund:
                s.flags.add("unpriced_refund")
                continue
            s.refunded = True
            s.refund += refund
            s.success_refund += refund
        elif state == COMPLETE:
            s.refunded = True
            lines = items[c.id]
            if (amount and currency != "VND") or any(
                item.refund_amount and item.currency != "VND" for item in lines
            ):
                raise ValueError("non-VND refund")
            line_amount = sum(abs(item.refund_amount or 0) for item in lines)
            s.refund += line_amount or abs(amount or 0)
            if kind == "RETURN_AND_REFUND":
                s.returned.update(item.sales_order_line_id for item in lines)


def outstanding(session: Session, shops: list[int], cut: datetime) -> list[Snapshot]:
    headers = (
        select(Order)
        .where(
            Order.shop_pk.in_(shops),
            Order.synced_at < cut,
            func.coalesce(Order.order_time, Order.paid_at) < cut,
        )
        .order_by(Order.id)
    )
    result = []
    for group in batched(session.scalars(headers), 1000):
        ledger = load_ledger(session, [o.id for o in group], cut)
        open_orders = [o for o in group if o.id not in ledger or not ledger[o.id].paid]
        if not open_orders:
            continue
        rows = _headers(session, open_orders, ledger, cut)
        _tracking(session, rows, cut)
        _claims(session, rows, cut)
        for s in rows.values():
            sent = (
                "dispatched" in s.times
                or "delivered" in s.times
                or bool(s.tracking.keys() & MOVE)
            )
            if "cancelled" in s.times and not sent and not s.refunded and not s.bill:
                continue
            if not s.lines or (s.bill and s.bill.net_vnd is None):
                raise ValueError("unresolved outstanding amount")
            result.append(s)
    return result
