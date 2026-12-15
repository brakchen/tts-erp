"""Fit V16's two normal-receipt estimates from pre-close Vietnam evidence."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from itertools import batched, groupby

from sqlalchemy import BigInteger, and_, case, func, select
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.finance import source as finance_source
from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.db.constants import FINANCE_NEXT_READ, SHOP_FEE_RATE_CALCULATION_VERSION
from tts_erp_v2.db.models.commerce import ChannelProduct as Product
from tts_erp_v2.db.models.commerce import SalesOrder as Order
from tts_erp_v2.db.models.finance import SettlementStatement as Statement
from tts_erp_v2.db.models.finance import SettlementTransaction as Tx
from tts_erp_v2.db.models.integration import RawRecord as Raw
from tts_erp_v2.db.models.reporting import NextShopFeeRateEstimate, ShopFeeRateEstimate

from .settlement import _STATEMENTS, _bill, _digest, _ledger_query, _number

# The six-shop experiment uses an expanding history starting at Vietnam July 14.
_START = datetime(2026, 7, 14, tzinfo=REPORTING_TIMEZONE)
_MIN_SHOP = 30
_PRIOR = 10


@dataclass(frozen=True)
class Receipt:
    fresh: bool = False
    fee_rate: Decimal | None = None
    merchant_vnd: Decimal | None = None
    sale_vnd: Decimal | None = None
    rate: Decimal | None = None
    shop_n: int = 0
    spu_n: int = 0
    spu_pk: int | None = None
    last_paid_at: datetime | None = None
    fee_on: date | None = None
    fee_available_at: datetime | None = None
    shop_rate: Decimal | None = None


@dataclass(frozen=True)
class Receipts:
    digest: str
    targets: dict[tuple[int, int], Receipt]

    def lookup(self, shop_pk: int, order_pk: int) -> Receipt:
        return self.targets.get((shop_pk, order_pk), Receipt())


@dataclass
class _Totals:
    n: int = 0
    net: Decimal = Decimal(0)
    merchant: Decimal = Decimal(0)

    def add(self, net: Decimal, merchant: Decimal) -> None:
        self.n += 1
        self.net += net
        self.merchant += merchant


Fee = NextShopFeeRateEstimate if FINANCE_NEXT_READ else ShopFeeRateEstimate


def _fees(
    session: Session, shops: list[int], day: date, cutoff: datetime
) -> dict[int, tuple[Decimal, date, datetime]]:
    available = func.greatest(Fee.calculated_at, Fee.created_at, Fee.updated_at)
    rows = (
        select(Fee.shop_pk, Fee.fee_rate, Fee.calculated_on, available)
        .where(
            Fee.shop_pk.in_(shops),
            Fee.calculation_version == SHOP_FEE_RATE_CALCULATION_VERSION,
            Fee.currency == "VND",
            Fee.calculated_on.between(day - timedelta(days=7), day),
            available < cutoff,
        )
        .order_by(available, Fee.calculated_on, Fee.id)
    )
    return {
        shop: (rate, calculated, seen.astimezone(UTC))
        for shop, rate, calculated, seen in session.execute(rows)
    }


def _prices(
    session: Session, ids: tuple[int, ...], cutoff: datetime
) -> dict[int, tuple[int, Decimal, Decimal]]:
    """Select the last visible source revision before testing price eligibility."""
    updated = Raw.payload["update_time"].astext
    version = case((updated.regexp_match(r"^[0-9]{1,11}$"), updated.cast(BigInteger)))
    latest = (
        select(
            Order.id,
            Order.shop_pk,
            Raw.payload["line_items"].label("items"),
            func.row_number()
            .over(
                partition_by=Order.id,
                order_by=(
                    version.desc(),
                    func.greatest(Raw.captured_at, Raw.synced_at).desc(),
                    Raw.id.desc(),
                ),
            )
            .label("position"),
        )
        .join(Raw, Raw.external_id == Order.order_id)
        .where(
            Order.id.in_(ids),
            Raw.endpoint.in_(("/order/202309/orders/search", "/order/202309/orders")),
            Raw.captured_at >= _START,
            Raw.captured_at < cutoff,
            Raw.synced_at < cutoff,
            func.coalesce(Raw.payload["id"].astext, Raw.payload["order_id"].astext)
            == Order.order_id,
            version > 0,
            version < cutoff.timestamp(),
        )
        .subquery()
    )
    items = latest.c["items"]
    line = items[0]
    stmt = (
        select(
            latest.c.id,
            Product.id,
            line["quantity"].astext,
            line["original_price"].astext,
            line["seller_discount"].astext,
            line["sale_price"].astext,
        )
        .join(
            Product,
            and_(
                Product.shop_pk == latest.c.shop_pk,
                Product.spu_id == line["product_id"].astext,
                Product.synced_at < cutoff,
            ),
        )
        .where(
            latest.c.position == 1,
            case((func.jsonb_typeof(items) == "array", func.jsonb_array_length(items)))
            == 1,
            line["currency"].astext == "VND",
        )
    )
    prices = {}
    for pk, spu, qty, original, discount, sale in session.execute(stmt):
        if qty is not None and _number(qty) != 1:
            continue
        original, discount, sale = map(_number, (original, discount, sale))
        if (
            original is not None
            and discount is not None
            and original > discount >= 0
            and sale is not None
            and sale > 0
        ):
            prices[pk] = (spu, original - discount, sale)
    return prices


def _payments(
    session: Session, ids: tuple[int, ...], cutoff: datetime
) -> Iterator[tuple[int, datetime, Decimal | None]]:
    """Yield a training net per order and the last qualifying payment, independently."""
    if not ids:
        return
    if FINANCE_NEXT_READ:
        for owner, group in groupby(finance_source.ledger(session, ids, cutoff), key=lambda r: r.owner):
            rows_next = list(group)
            eligible = []
            for row in rows_next:
                bill = _bill([row])
                if (bill.paid and bill.net_vnd is not None and bill.net_vnd > 0
                        and not bill.refund_vnd and row.fee and row.tx_matches and row.order_matches
                        and row.first_paid and row.first_paid < cutoff):
                    eligible.append((row.first_paid, bill.net_vnd))
            if eligible:
                amount = sum((v for _, v in eligible), Decimal(0)) if len(eligible) == len(rows_next) else None
                yield owner, max(stamp for stamp, _ in eligible), amount
        return
    query = _ledger_query(ids, cutoff).add_columns(
        Statement.id.label("sid"),
        func.greatest(
            Tx.synced_at,
            Statement.synced_at,
            Tx.transaction_time,
            Statement.statement_time,
        ).label("opened"),
    )
    rows = session.execute(query).all()
    # The ledger already selected the current as-of revision and deduplicated
    # all three ownership paths. Its latest capture is not the first PAID time.
    candidates = {
        r.pk: r
        for r in rows
        if r.payment == "PAID"
        and r.raw_id
        and r.tx_matches
        and r.order_matches
        and r.raw_currency == "VND"
    }
    if not candidates:
        return
    seen = func.greatest(Raw.captured_at, Raw.synced_at)
    paid = dict(
        session.execute(
            select(Statement.id, func.min(seen))
            .join(
                Raw,
                and_(
                    Raw.endpoint == _STATEMENTS,
                    Raw.external_id == Statement.external_statement_id,
                ),
            )
            .where(
                Statement.id.in_({r.sid for r in candidates.values()}),
                Raw.captured_at < cutoff,
                Raw.synced_at < cutoff,
                Raw.payload["payment_status"].astext == "PAID",
            )
            .group_by(Statement.id)
        ).all()
    )
    # A repeated download of an old transaction must not open the guard.
    # Use only the fee from the exact revision selected by the ledger.
    fee = Raw.payload["fee_amount"]
    versions = (
        select(
            Tx.id,
            Raw.id,
            func.min(seen).over(partition_by=Tx.id),
            func.coalesce(fee["value"].astext, fee.astext),
            func.coalesce(
                Raw.payload["fee_amount_currency"].astext, fee["currency"].astext
            ),
        )
        .select_from(Tx)
        .join(Statement, Statement.id == Tx.settlement_statement_id)
        .join(
            Raw,
            and_(
                Raw.endpoint
                == _STATEMENTS
                + "/"
                + Statement.external_statement_id
                + "/statement_transactions",
                Raw.external_id == Tx.external_transaction_id,
            ),
        )
        .where(Tx.id.in_(candidates), Raw.synced_at < cutoff, Raw.captured_at < cutoff)
    )
    clocks = {
        pk: first
        for pk, raw_id, first, value, currency in session.execute(versions)
        if raw_id == candidates[pk].raw_id
        and currency in (None, "VND")
        and _number(value)
    }
    for owner, group in groupby(rows, key=lambda r: r.owner):
        clean = True
        net = Decimal(0)
        latest = None
        for r in group:
            bill = _bill([r])
            if (
                r.pk not in clocks
                or r.sid not in paid
                or not bill.paid
                or bill.net_vnd is None
                or bill.net_vnd <= 0
                or bill.refund_vnd
            ):
                clean = False
                continue
            stamp = max(r.opened, paid[r.sid], clocks[r.pk]).astimezone(UTC)
            latest = max(latest, stamp) if latest else stamp
            net += bill.net_vnd
        if latest:
            yield owner, latest, net if clean else None


def fit_receipts(
    session: Session, shops: list[int], cutoff: datetime, order_pks: list[int]
) -> Receipts:
    """Fit the two estimates once per close and hold out every prediction target."""
    if cutoff.utcoffset() is None:
        raise ValueError("receipt fit requires an aware cutoff")
    day = (cutoff - timedelta(microseconds=1)).astimezone(REPORTING_TIMEZONE).date()
    targets = set(order_pks)
    fees = _fees(session, shops, day, cutoff)
    stores: dict[int, _Totals] = defaultdict(_Totals)
    products: dict[tuple[int, int], _Totals] = defaultdict(_Totals)
    latest: dict[int, datetime] = {}
    requested = {}
    # V15 already established target membership at close. A corrected order
    # header must neither remove its fee estimate nor supply a new price.
    for part in batched(sorted(targets), 1000):
        owners = dict(
            session.execute(
                select(Order.id, Order.shop_pk).where(
                    Order.id.in_(part), Order.shop_pk.in_(shops)
                )
            ).all()
        )
        prices = _prices(session, tuple(owners), cutoff) if owners else {}
        for pk, shop in owners.items():
            requested[shop, pk] = prices.get(pk)

    digest = sha256(_digest(("v16-ab", day, sorted(set(shops)), fees)).encode())
    created = func.coalesce(Order.order_time, Order.paid_at)
    orders = (
        select(Order.id, Order.shop_pk)
        .where(
            Order.shop_pk.in_(shops),
            Order.synced_at < cutoff,
            created >= _START,
            created < cutoff,
        )
        .order_by(Order.id)
        .execution_options(yield_per=1000)
    )
    for batch in batched(session.execute(orders), 1000):
        owners = dict(batch)
        train = tuple(pk for pk in owners if pk not in targets)
        nets = {}
        for pk, paid_at, net in _payments(session, train, cutoff):
            shop = owners[pk]
            latest[shop] = max(paid_at, latest.get(shop, paid_at))
            if net is not None:
                nets[pk] = net
        if not nets:
            continue
        prices = _prices(session, tuple(nets), cutoff)
        for pk in sorted(prices):
            shop = owners[pk]
            spu, merchant, _ = prices[pk]
            stores[shop].add(nets[pk], merchant)
            products[shop, spu].add(nets[pk], merchant)
            digest.update(_digest((shop, pk, spu, merchant, nets[pk])).encode())

    result = {}
    for (shop, pk), price in requested.items():
        spu, merchant, sale = price or (None, None, None)
        store = stores[shop]
        item = products[shop, spu] if spu is not None else _Totals()
        prior = store.net / store.merchant if store.n else None
        rate = None
        if spu is not None and store.n >= _MIN_SHOP and prior is not None:
            rate = prior
            if item.n:
                rate = (item.n * (item.net / item.merchant) + _PRIOR * prior) / (
                    item.n + _PRIOR
                )
        paid_at = latest.get(shop)
        fee, calculated, available = fees.get(shop, (None, None, None))
        result[shop, pk] = Receipt(
            fresh=paid_at is not None
            and (day - paid_at.astimezone(REPORTING_TIMEZONE).date()).days < 3,
            fee_rate=fee,
            merchant_vnd=merchant,
            sale_vnd=sale,
            rate=rate,
            shop_n=store.n,
            spu_n=item.n,
            spu_pk=spu,
            last_paid_at=paid_at,
            fee_on=calculated,
            fee_available_at=available,
            shop_rate=prior,
        )
    digest.update(_digest((latest, sorted(requested.items()))).encode())
    return Receipts(digest.hexdigest(), result)
