"""Additive coverage for an order cohort, independent of the ad deduction."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class Valuation:
    amount: Decimal | None
    estimated: bool = False


@dataclass
class ForecastTotal:
    contribution: Decimal = Decimal(0)
    covered: int = 0
    estimated: int = 0
    missing: int = 0

    def record(self, value: Valuation) -> None:
        if value.amount is None:
            self.missing += 1
            return
        self.contribution += value.amount
        if value.estimated:
            self.estimated += 1
        else:
            self.covered += 1

    def add(self, other: ForecastTotal) -> None:
        self.contribution += other.contribution
        self.covered += other.covered
        self.estimated += other.estimated
        self.missing += other.missing

    def profit(self, spend: Decimal) -> Decimal | None:
        # An ad-only window still has a known loss. A window with orders
        # but no usable valuations must not look like an ad-only window.
        if self.missing and not (self.covered or self.estimated):
            return None
        return self.contribution - spend

    def quality(self) -> dict[str, int | str | None]:
        total = self.covered + self.estimated + self.missing
        return {
            "total_count": total,
            "covered_count": self.covered,
            "estimated_count": self.estimated,
            "missing_count": self.missing,
            "coverage_rate": format(Decimal(self.covered) / total, "f")
            if total
            else None,
        }
