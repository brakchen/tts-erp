"""结算账单读取：原始账单快照、ledger 查询与 Bill 归一化。"""


from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import and_, case, func, select, true, union
from sqlalchemy.orm import aliased

from tts_erp_v2.db.models.after_sales import Case
from tts_erp_v2.db.models.commerce import SalesOrder
from tts_erp_v2.db.models.commerce import SalesOrderLine as Line
from tts_erp_v2.db.models.finance import SettlementComponent as Component
from tts_erp_v2.db.models.finance import SettlementStatement as Statement
from tts_erp_v2.db.models.finance import SettlementTransaction as Tx
from tts_erp_v2.db.models.integration import RawRecord as Raw

from .records import Signal

_STATEMENTS = "/finance/202309/statements"


_ZERO = Decimal(0)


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


def transaction_endpoint():
    """Include historical 202309 revisions and the subsequent 202501 feed."""
    suffix = "/" + Statement.external_statement_id + "/statement_transactions"
    return (Raw.endpoint == _STATEMENTS + suffix) | (
        Raw.endpoint == "/finance/202501/statements" + suffix
    )


def _raw_at(endpoint_match, external_id, cutoff: datetime, owner):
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
            endpoint_match,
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
        Raw.endpoint == _STATEMENTS, Statement.external_statement_id, cutoff, Statement
    )
    header = header_alias.c
    row_alias = _raw_at(
        transaction_endpoint(),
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
