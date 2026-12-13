"""Additive coverage for an order cohort, independent of the ad deduction."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class CurrentProfit:
    """Evidence available to ordinary profit, independent of model coverage."""

    contribution: Decimal
    cost: Decimal
    default_cost: bool = False


@dataclass(frozen=True, slots=True)
class Valuation:
    amount: Decimal | None
    estimated: bool = False
    # Inventory consumed by this exact contribution, net of recovery.
    cost: Decimal | None = None
    # A model can be covered without a receipt. A paid order can conversely
    # be estimated solely because it used a default purchase price.
    current: CurrentProfit | None = None


@dataclass
class ForecastTotal:
    contribution: Decimal = Decimal(0)
    covered: int = 0
    estimated: int = 0
    missing: int = 0
    _cost: Decimal | None = Decimal(0)

    def _add_cost(self, cost: Decimal | None) -> None:
        # A known contribution with no cost breakdown remains usable for
        # profit, but cannot establish either revenue or consumed inventory.
        if cost is None:
            self._cost = None
        elif self._cost is not None:
            self._cost += cost

    def record(self, value: Valuation) -> None:
        if value.amount is None:
            self.missing += 1
            return
        self.contribution += value.amount
        self._add_cost(value.cost)
        if value.estimated:
            self.estimated += 1
        else:
            self.covered += 1

    def add(self, other: ForecastTotal) -> None:
        self.contribution += other.contribution
        self._add_cost(other._cost)
        self.covered += other.covered
        self.estimated += other.estimated
        self.missing += other.missing

    @property
    def _unavailable(self) -> bool:
        # An ad-only window still has a known loss. A window with orders
        # but no usable valuations must not look like an ad-only window.
        return self.missing > 0 and not (self.covered or self.estimated)

    def profit(self, spend: Decimal) -> Decimal | None:
        return None if self._unavailable else self.contribution - spend

    @property
    def projected_cogs_total(self) -> Decimal | None:
        return None if self._unavailable else self._cost

    @property
    def projected_net_revenue(self) -> Decimal | None:
        cost = self.projected_cogs_total
        return None if cost is None else self.contribution + cost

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
