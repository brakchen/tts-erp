"""纯函数的价格度量：加权价格汇总、币种换算上下文与成本指纹。"""


from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import (
    ROUND_HALF_EVEN,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    Underflow,
    localcontext,
)
from types import MappingProxyType

from tts_erp_v2.analytics.spu_profitability._price_math import (
    summarize_weighted_prices,
)
from tts_erp_v2.analytics.spu_profitability._types import (
    FxBasis,
    PriceFxUnavailable,
    UnitCost,
)

from ._models import PriceCoverageStatus, PriceMetric, PriceSource

# Line currencies that can be converted inside the read snapshot.  Anything else
# is rejected instead of guessed (docs/design/spu-price-statistics.md §2.3).
SUPPORTED_PRICE_CURRENCIES = ("CNY", "USD", "VND")


# Private conversion context (docs/design/spu-price-statistics.md §4.2): fixed
# precision and exponent bounds, ROUND_HALF_EVEN, exact-signal traps on, and
# inexact/rounded traps off so a rate division may stay finite.
_CONVERSION_PRECISION = 80


_CONVERSION_EMAX = 999_999


_CONVERSION_EMIN = -999_999


# Metric field selectors used by the bucket query.  ``original``/``paid`` are the
# two TikTok authority fields.
_ORIGINAL = "original"


_PAID = "paid"


# ─── pure helpers (unit-tested without a database) ───────────────────


def summarize_price_metric(
    *,
    eligible_quantity: int,
    eligible_line_count: int,
    observed_buckets: Mapping[Decimal, int] | None = None,
    observed_line_count: int = 0,
    missing_quantity: int = 0,
    missing_line_count: int = 0,
    invalid_quantity: int = 0,
    invalid_line_count: int = 0,
    source: PriceSource,
    estimated: bool = False,
) -> PriceMetric:
    """Assemble one metric from already-classified, CNY-converted buckets.

    ``observed_buckets`` maps one CNY unit price to the units observed at that
    price; the quantity-weighted mean/median come from the approved Decimal
    kernel, never from a row average.  Missing/invalid counts are this metric's
    own price-field coverage, not population exclusions.  An empty eligible
    population is ``no_samples`` with null statistics, never ``0``.
    """
    if eligible_quantity <= 0 or eligible_line_count <= 0:
        return PriceMetric(
            mean_cny=None,
            median_cny=None,
            eligible_quantity=0,
            observed_quantity=0,
            missing_quantity=0,
            invalid_quantity=0,
            observed_line_count=0,
            missing_line_count=0,
            invalid_line_count=0,
            coverage_ratio=None,
            status=PriceCoverageStatus.NO_SAMPLES,
            source=PriceSource.NONE,
            estimated=False,
        )

    summary = summarize_weighted_prices((observed_buckets or {}).items())
    observed_quantity = summary.observed_quantity
    if observed_quantity + missing_quantity + invalid_quantity != eligible_quantity:
        raise ValueError(
            "price metric counts must conserve the eligible quantity: "
            f"{observed_quantity}+{missing_quantity}+{invalid_quantity}"
            f" != {eligible_quantity}"
        )
    if (
        observed_line_count + missing_line_count + invalid_line_count
        > eligible_line_count
    ):
        raise ValueError("price metric line counts exceed the eligible line count")

    status = (
        PriceCoverageStatus.COMPLETE
        if observed_quantity == eligible_quantity
        else PriceCoverageStatus.PARTIAL
    )
    return PriceMetric(
        mean_cny=summary.mean_cny,
        median_cny=summary.median_cny,
        eligible_quantity=eligible_quantity,
        observed_quantity=observed_quantity,
        missing_quantity=missing_quantity,
        invalid_quantity=invalid_quantity,
        observed_line_count=observed_line_count,
        missing_line_count=missing_line_count,
        invalid_line_count=invalid_line_count,
        coverage_ratio=Decimal(observed_quantity) / Decimal(eligible_quantity),
        status=status,
        source=source,
        estimated=estimated,
    )


def native_to_cny_rates(fx: FxBasis) -> Mapping[str, Decimal]:
    """Return the validated native→CNY rates of one FX snapshot."""
    usd_cny = fx.usd_cny
    usd_vnd = fx.usd_vnd
    if not usd_cny.is_finite() or not usd_vnd.is_finite():
        raise PriceFxUnavailable("price FX snapshot rates must be finite")
    if usd_cny <= 0 or usd_vnd <= 0:
        raise PriceFxUnavailable("price FX snapshot rates must be positive")
    with _conversion_context():
        rates = {
            "CNY": Decimal(1),
            "USD": +usd_cny,
            "VND": usd_cny / usd_vnd,
        }
    return MappingProxyType(rates)


@contextmanager
def _conversion_context() -> Iterator[None]:
    with localcontext() as context:
        context.prec = _CONVERSION_PRECISION
        context.rounding = ROUND_HALF_EVEN
        context.Emax = _CONVERSION_EMAX
        context.Emin = _CONVERSION_EMIN
        context.clamp = 0
        context.clear_flags()
        for signal in context.traps:
            context.traps[signal] = False
        for signal in (InvalidOperation, DivisionByZero, Overflow, Underflow):
            context.traps[signal] = True
        yield


def _cny_unit_price(native_price: Decimal, rate: Decimal) -> Decimal:
    if not isinstance(native_price, Decimal) or not native_price.is_finite():
        raise ValueError("observed native price must be a finite Decimal")
    if native_price < 0:
        raise ValueError("observed native price must be non-negative")
    price = native_price * rate
    if not price.is_finite():
        raise ValueError("converted CNY price must be finite")
    return price


def _cost_basis_fingerprint(
    calculated_at: datetime, unit_costs_cny: Mapping[int, UnitCost]
) -> str:
    digest = hashlib.sha256()
    digest.update(calculated_at.astimezone(UTC).isoformat().encode("utf-8"))
    for spu_pk in sorted(unit_costs_cny):
        cost = unit_costs_cny[spu_pk]
        # 指纹要与旧 tuple 版本逐字节相同，因此显式取 .value 而非依赖 StrEnum 的 str()。
        digest.update(f"|{spu_pk}:{cost.amount}:{cost.source.value}".encode())
    return "sha256:" + digest.hexdigest()
