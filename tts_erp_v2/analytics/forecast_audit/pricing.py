"""Vietnam-close valuation, with explicit currency and missing-price evidence."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from statistics import median

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, aliased

from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.db.constants import FINANCE_NEXT_READ, SHOP_FEE_RATE_CALCULATION_VERSION
from tts_erp_v2.db.models.commerce import ChannelProduct as Product
from tts_erp_v2.db.models.fx import ExchangeRate
from tts_erp_v2.db.models.fx import ExchangeRateSnapshot as Snap
from tts_erp_v2.db.models.procurement import ManualProductCost as Manual
from tts_erp_v2.db.models.profit_forecast import (
    ProfitForecastPurchaseVersion as Version,
)
from tts_erp_v2.db.models.reporting import NextShopFeeRateEstimate, ShopFeeRateEstimate

Quote = tuple[Decimal, str, str]


@dataclass(frozen=True)
class Prices:
    fx: Decimal
    fx_version: str
    fx_at: datetime
    cost_version: str
    fees: dict[int, Decimal]
    quotes: dict[tuple[int, int], Quote]
    medians: dict[int, Decimal]

    def cost(self, shop_pk: int, spu_pk: int | None) -> Quote:
        if spu_pk is not None and (shop_pk, spu_pk) in self.quotes:
            return self.quotes[shop_pk, spu_pk]
        if shop_pk in self.medians:
            return self.medians[shop_pk], "shop_median", self.cost_version
        return Decimal(40), "default", "missing"


Fee = NextShopFeeRateEstimate if FINANCE_NEXT_READ else ShopFeeRateEstimate


def load_prices(session: Session, shops: list[int], cutoff: datetime) -> Prices:
    if cutoff.utcoffset() is None:
        raise ValueError("timezone required for pricing")
    cny, vnd = aliased(ExchangeRate), aliased(ExchangeRate)
    snapshot = session.execute(
        select(Snap.id, Snap.fetched_at, cny.rate, vnd.rate)
        .select_from(Snap)
        .join(cny, cny.snapshot_id == Snap.id)
        .join(vnd, vnd.snapshot_id == Snap.id)
        .where(
            Snap.base_code == "USD",
            cny.base_code == "USD",
            vnd.base_code == "USD",
            cny.target_code == "CNY",
            vnd.target_code == "VND",
            cny.rate > 0,
            vnd.rate > 0,
            Snap.fetched_at < cutoff,
            Snap.upstream_last_update < cutoff,
            Snap.created_at < cutoff,
            cny.created_at < cutoff,
            vnd.created_at < cutoff,
        )
        .order_by(Snap.fetched_at.desc(), Snap.id.desc())
        .limit(1)
    ).first()
    if snapshot is None:
        raise LookupError("missing complete USD/CNY/VND snapshot before cutoff")
    ident, fx_at, usd_cny, usd_vnd = snapshot
    fx = usd_vnd / usd_cny
    day = (cutoff - timedelta(microseconds=1)).astimezone(REPORTING_TIMEZONE).date()
    fees = {
        shop: rate
        for shop, rate in session.execute(
            select(Fee.shop_pk, Fee.fee_rate)
            .where(
                Fee.shop_pk.in_(shops),
                Fee.currency == "VND",
                Fee.calculation_version == SHOP_FEE_RATE_CALCULATION_VERSION,
                Fee.calculated_at < cutoff,
                Fee.calculated_on.between(day - timedelta(days=7), day),
            )
            .order_by(Fee.calculated_on, Fee.calculated_at)
        )
    }
    quotes: dict[tuple[int, int], Quote] = {}
    # Select the last visible revision first. Filtering by store or eligibility
    # beforehand could resurrect a price that was reassigned or withdrawn.
    purchase = (
        select(Version)
        .where(Version.observed_at < cutoff)
        .distinct(Version.purchase_pk)
        .order_by(Version.purchase_pk, Version.observed_at.desc(), Version.id.desc())
        .subquery()
    )
    quote = purchase.c
    purchases = (
        select(
            Product.shop_pk,
            Product.id,
            quote.purchase_pk,
            quote.source_purchase_at,
            quote.unit_cost,
            quote.id,
        )
        .join(
            purchase,
            and_(quote.shop_pk == Product.shop_pk, quote.spu_id == Product.spu_id),
        )
        .where(
            Product.shop_pk.in_(shops),
            Product.synced_at < cutoff,
            quote.resolution_status == "matched_shop",
            quote.currency == "CNY",
            quote.unit_cost > 0,
            quote.source_purchase_at < cutoff,
        )
        .order_by(quote.source_purchase_at.desc(), quote.purchase_pk.desc())
    )
    latest = {}
    for shop, spu, pk, stamp, unit, version_pk in session.execute(purchases):
        key = (shop, spu)
        if key not in latest:
            latest[key] = (stamp, unit)
            quotes[key] = (
                unit,
                "purchase",
                f"purchase/{pk}/{unit}/revision/{version_pk}",
            )
        elif stamp == latest[key][0] and unit != latest[key][1]:
            quotes.pop(key, None)
    manual = (
        select(
            Product.shop_pk, Product.id, Manual.id, Manual.unit_cost, Manual.currency
        )
        .join(Manual, Manual.spu_pk == Product.id)
        .where(
            Product.shop_pk.in_(shops),
            Product.synced_at < cutoff,
            Manual.created_at < cutoff,
            Manual.valid_from < cutoff,
            or_(Manual.valid_to.is_(None), Manual.valid_to >= cutoff),
            Manual.unit_cost > 0,
        )
    )
    factors = {"CNY": Decimal(1), "USD": usd_cny, "VND": usd_cny / usd_vnd}
    for shop, spu, pk, unit, currency in session.execute(manual):
        if currency not in factors:
            raise ValueError("unknown manual cost currency")
        cost = unit * factors[currency]
        prior = quotes.get((shop, spu))
        if prior and prior[1] == "manual" and prior[0] != cost:
            raise ValueError("overlapping manual cost intervals")
        quotes[shop, spu] = (
            cost,
            "manual",
            f"manual/{pk}/{currency}/{unit}"
            + (f"/fx/{ident}" if currency != "CNY" else ""),
        )
    groups = defaultdict(list)
    for (shop, _), quote in quotes.items():
        groups[shop].append(quote[0])
    version = sha256(repr(sorted(quotes.items())).encode()).hexdigest()
    return Prices(
        fx,
        f"fx/{ident}",
        fx_at,
        version,
        fees,
        quotes,
        {shop: median(values) for shop, values in groups.items()},
    )
