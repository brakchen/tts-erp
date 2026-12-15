"""Project reconciled finance DTO amounts into CNY without changing native keys."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, localcontext

from tts_erp_v2.fx.rates import RateMap

# All amounts in the finance wire contract. Counts, rates, IDs and statuses are not amounts.
MONEY = frozenset(
    ["paidAmount", "billedAmount", "processingAmount", "signedDelta", "absoluteDelta", "amount", "settlementAmount", "billNet", "delta", "net", "formulaDelta", "paidNet", "processingNet", "allObservedPaidNet", "revenue", "fee", "adjustment", "selectedAmount", "paid", "processing", "other", "beforeExchangeAmount", "reserveAmount", "detailNet"]
)


def display_cny(result: dict, meta: dict, rates: RateMap | None) -> None:
    """Mutate only this response. Reconciliation, aggregation and paging precede FX."""
    missing: set[str] = set()

    def convert(value: str, currency: str | None) -> str | None:
        if currency == "CNY":
            return value
        source = rates.rates.get(currency) if rates and currency else None
        target = rates.rates.get("CNY") if rates else None
        if not source or not target or source <= 0 or target <= 0:
            missing.add(currency or "UNKNOWN")
            return None
        # Rounding the bridge rate before multiplication loses precision for VND.
        with localcontext() as context:
            context.prec = 64
            money = (Decimal(value) * target / source).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )
            return format(money if money else abs(money), ".4f")

    def project(node: object, inherited: str | None) -> None:
        if isinstance(node, list):
            for row in node:
                project(row, inherited)
        if not isinstance(node, dict):
            return
        currency = node.get("currency", inherited)
        for field, value in node.items():
            if value is None:
                continue
            if field in MONEY:
                code = currency
                if (
                    "payoutId" in node
                    and "settlementCurrency" in node
                    and field != "amount"
                ):
                    code = node["settlementCurrency"]
                elif field == "beforeExchangeAmount":
                    code = node["beforeExchangeCurrency"]
                elif field == "reserveAmount":
                    code = node["reserveCurrency"]
                node[field] = convert(value, code)
            elif isinstance(value, (dict, list)):
                project(value, currency)

    project(result, meta.get("currency"))
    meta.update(
        displayCurrency="CNY",
        fxUpdatedAt=rates.upstream_last_update.isoformat() if rates else None,
        fxStale=rates.is_stale() if rates else False,
        missingRates=sorted(missing),
    )
