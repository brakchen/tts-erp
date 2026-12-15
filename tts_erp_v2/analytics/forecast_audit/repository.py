"""Atomic append operations. The caller owns the outer transaction."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC
from itertools import batched

from sqlalchemy import and_, insert, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.finance import source as finance_source
from tts_erp_v2.db.constants import FINANCE_NEXT_READ
from tts_erp_v2.db.models.after_sales import Case
from tts_erp_v2.db.models.commerce import SalesOrder, SalesOrderLine
from tts_erp_v2.db.models.finance import SettlementComponent as Component
from tts_erp_v2.db.models.finance import SettlementTransaction as Tx
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Order
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOutcome as Outcome
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

from .records import Forecast, Observation, Prediction


def _check_shops(session: Session, items: Sequence[Prediction | Observation]) -> None:
    for part in batched(items, 1000):
        ids = {row.order_pk for row in part}
        owners = {
            key: shop
            for key, shop in session.execute(
                select(SalesOrder.id, SalesOrder.shop_pk).where(SalesOrder.id.in_(ids))
            )
        }
        if any(owners.get(row.order_pk) != row.shop_pk for row in part):
            raise ValueError("unknown order or wrong shop")


def _check_lines(session: Session, rows: Sequence[Prediction]) -> None:
    pairs = ((line.line_pk, o.order_pk) for o in rows for line in o.features.lines)
    for part in batched(pairs, 1000):
        mapping = {
            key: owner
            for key, owner in session.execute(
                select(SalesOrderLine.id, SalesOrderLine.order_pk).where(
                    SalesOrderLine.id.in_([key for key, _ in part])
                )
            )
        }
        if any(mapping.get(key) != owner for key, owner in part):
            raise ValueError("unknown cost line or wrong order")


def _check_transactions(session: Session, items: Sequence[Observation]) -> None:
    """Check new evidence only. A later ledger edit must not invalidate an exact retry."""
    keys = {pk for item in items for pk in item.evidence.transaction_pks}
    ledger = {}
    for part in batched(sorted(keys), 1000):
        stmt = (
            select(
                Tx.id,
                Tx.order_pk,
                SalesOrderLine.order_pk,
                Case.order_pk,
                Component.amount,
                Component.currency,
            )
            .select_from(Tx)
            .outerjoin(SalesOrderLine, Tx.sales_order_line_id == SalesOrderLine.id)
            .outerjoin(Case, Tx.after_sales_case_id == Case.id)
            .outerjoin(
                Component,
                and_(
                    Component.transaction_id == Tx.id,
                    Component.component_code == "SETTLEMENT",
                ),
            )
            .where(Tx.id.in_(part))
        )
        lookup = finance_source.evidence(part) if FINANCE_NEXT_READ else stmt
        for key, order, line, case, amount, currency in session.execute(lookup):
            ledger[key] = ({order, line, case} - {None}, amount, currency)
    for item in items:
        current = item.evidence.source == "erp_settlement"
        net = 0
        for pk in item.evidence.transaction_pks:
            if pk not in ledger or ledger[pk][0] != {item.order_pk}:
                raise ValueError("unknown transaction or wrong order")
            _, amount, currency = ledger[pk]
            if current and item.net_vnd is not None:
                if amount is None or currency != "VND":
                    raise ValueError("expected a VND SETTLEMENT component")
                net += amount
        if current and item.net_vnd is not None and net != item.net_vnd:
            raise ValueError("SETTLEMENT net does not reconcile")


def _detail(batch: Forecast, row: Prediction) -> dict:
    pick = row.candidates[row.selected_model]
    reserve = (
        row.gmv_cny * batch.manifest.stress_rate if row.bucket == "unbilled" else 0
    )
    details = row.model_dump(exclude={"features", "candidates"})
    details.update(
        run_id=batch.run_id,
        expected_cny=pick.expected_cny,
        stress_cny=pick.expected_cny - reserve,
        loss_probability=pick.loss_probability,
        features=row.features.model_dump(mode="json"),
        candidates={
            key: value.model_dump(mode="json") for key, value in row.candidates.items()
        },
    )
    return details


def save_forecast(session: Session, batch: Forecast) -> bool:
    """Replaying the same UUID and contents is a no-op. Corrections require a new UUID."""
    rows = sorted(batch.orders, key=lambda row: row.order_pk)
    payload = batch.model_dump(mode="json", exclude={"orders"})
    payload["orders"] = [r.model_dump(mode="json") for r in rows]
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    values = batch.model_dump(exclude={"manifest", "orders"})
    values.update(
        manifest=payload["manifest"], order_count=len(rows), input_hash=digest
    )
    with session.begin_nested():
        inserted = session.scalar(
            pg_insert(Run)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[Run.run_id])
            .returning(Run.run_id)
        )
        if inserted is None:
            stored = session.scalar(
                select(Run.input_hash).where(Run.run_id == batch.run_id)
            )
            if stored != digest:
                raise ValueError("run ID already used with different data")
            return False
        _check_shops(session, rows)
        _check_lines(session, rows)
        for part in batched(rows, 500):
            session.execute(insert(Order), [_detail(batch, r) for r in part])
    return True


def save_outcomes(session: Session, items: Sequence[Observation]) -> int:
    """Independent settlement revisions are shared by every forecast of that order."""
    rows = sorted(items, key=lambda r: (r.order_pk, r.observed_at))
    if len({(r.order_pk, r.observed_at) for r in rows}) != len(rows):
        raise ValueError("duplicate settlement observation")
    count = 0
    with session.begin_nested():
        _check_shops(session, rows)
        for part in batched(rows, 500):
            values = []
            for item in part:
                data = item.model_dump(exclude={"evidence"})
                data.update(
                    observed_at=item.observed_at.astimezone(UTC),
                    evidence=item.evidence.model_dump(mode="json"),
                )
                values.append(data)
            stmt = (
                pg_insert(Outcome)
                .values(values)
                .on_conflict_do_nothing()
                .returning(Outcome.order_pk, Outcome.observed_at)
            )
            added = {(key, at) for key, at in session.execute(stmt)}
            _check_transactions(
                session, [r for r in part if (r.order_pk, r.observed_at) in added]
            )
            count += len(added)
            if len(added) == len(part):
                continue
            keys = [(v["order_pk"], v["observed_at"]) for v in values]
            existing = {
                (o.order_pk, o.observed_at): o
                for o in session.scalars(
                    select(Outcome).where(
                        tuple_(Outcome.order_pk, Outcome.observed_at).in_(keys)
                    )
                )
            }
            for data, key in zip(values, keys, strict=True):
                if any(getattr(existing[key], k) != v for k, v in data.items()):
                    raise ValueError("observation changed; append with a new time")
    return count
