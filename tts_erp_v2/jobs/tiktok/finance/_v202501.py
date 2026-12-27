"""Read and reconcile a complete TikTok Shop 202501 statement before publishing it."""

from __future__ import annotations

from decimal import Decimal, DecimalException

from ..finance_snapshots import _amount
from ..pagination import Page, walk_pages
from ._constants import (
    _COMPONENT_COLUMNS,
    _TXN_SORT_FIELD,
    STATEMENT_TRANSACTIONS_TEMPLATE,
    InvalidTransactionPage,
    ProxyCall,
    UpstreamJobError,
)

# Preserve the original nested data, exposing equivalent fields to the existing
# component writers. Missing components must stay missing, including on refunds.
_ALIASES = {
    "subtotal_before_discount_amount": "gross_sales_amount",
    "refund_subtotal_before_discount_amount": "gross_sales_refund_amount",
    "affiliate_commission_amount_before_pit": "affiliate_commission_before_pit",
    "isr_amount": "isr_income_tax_amount",
    "iva_amount": "iva_vat_amount",
    "shipping_fee_discount_amount": "shipping_cost_discount_amount",
    "customer_shipping_fee": "customer_shipping_fee_amount",
    "refunded_customer_shipping_fee_amount": "customer_paid_shipping_fee_refund_amount",
}


def _money(value: object, field: str) -> Decimal:
    # Validate against the same numeric(20, 4) range as the snapshot writer.
    try:
        amount = _amount(value)
    except (ValueError, DecimalException) as exc:
        raise InvalidTransactionPage(f"Invalid {field}") from exc
    if amount is None:
        raise InvalidTransactionPage(f"Missing {field}")
    return amount


def _section(row: dict, name: str) -> dict:
    value = row.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InvalidTransactionPage(f"Invalid {name} structure")
    return value


def _normalize(row: dict, currency: str) -> dict:
    if row.get("currency", currency) != currency:
        raise InvalidTransactionPage("Transaction currency mismatch")
    if not isinstance(row.get("type"), str) or not row["type"].strip():
        raise InvalidTransactionPage("Missing transaction type")
    if row["type"] == "ORDER":
        order_id = row.get("order_id")
        if not isinstance(order_id, str) or order_id.strip() in {"", "0"}:
            raise InvalidTransactionPage("Missing order ID on ORDER transaction")
    result = {**row, "currency": currency}
    fees = _section(row, "fee_tax_breakdown")
    shipping = _section(row, "shipping_cost_breakdown")
    for section in (
        _section(row, "supplementary_component"),
        _section(row, "revenue_breakdown"),
        _section(fees, "fee"),
        _section(fees, "tax"),
        shipping,
        _section(shipping, "supplementary_component"),
    ):
        for key, value in section.items():
            target = _ALIASES.get(key, key)
            if target in _COMPONENT_COLUMNS and value is not None:
                result.setdefault(target, value)
    # 202501 splits shipping out of fee_tax_amount. The ERP's historical FEE
    # bridge includes shipping. Keep both source amounts for audits.
    if row.get("fee_tax_amount") is not None:
        fee = _money(row["fee_tax_amount"], "fee_tax_amount")
        if row.get("shipping_cost_amount") is not None:
            fee += _money(row["shipping_cost_amount"], "shipping_cost_amount")
        result["fee_amount"] = str(fee)
    for name in _COMPONENT_COLUMNS:
        if result.get(name) is not None:
            _money(result[name], name)
            if result.get(name + "_currency", currency) != currency:
                raise InvalidTransactionPage(f"Currency mismatch for {name}")
    return result


def fetch_transactions(
    proxy_call: ProxyCall, *, statement: dict, page_size: int
) -> list[dict]:
    """Return only verified rows. Never expose a usable prefix on failure."""
    sid = statement.get("id") or statement.get("statement_id")
    if not isinstance(sid, str) or not sid.strip():
        raise InvalidTransactionPage("Missing statement ID")
    currency = statement.get("currency")
    if not (
        isinstance(currency, str)
        and len(currency) == 3
        and currency.isascii()
        and currency.isalpha()
        and currency.isupper()
    ):
        raise InvalidTransactionPage("Invalid statement currency")
    expected = _money(statement.get("settlement_amount"), "statement settlement_amount")
    endpoint = STATEMENT_TRANSACTIONS_TEMPLATE.format(statement_id=sid)
    count: int | None = None
    seen: set[str] = set()
    total = Decimal(0)

    def fetch(token: str | None) -> Page:
        nonlocal count, total
        body = {"sort_field": _TXN_SORT_FIELD, "page_size": page_size}
        if token:
            body["page_token"] = token
        response = proxy_call("GET", endpoint, body=body)
        code = response.get("code") if isinstance(response, dict) else None
        if type(code) is not int or code != 0:
            raise UpstreamJobError(f"{endpoint} non-zero code={code}")
        data = response.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("transactions"), list):
            raise InvalidTransactionPage("Missing or invalid data.transactions")
        if data.get("id") != sid or data.get("currency") != currency:
            raise InvalidTransactionPage("Statement ID or currency mismatch")
        if data.get("status") != "SETTLED":
            raise InvalidTransactionPage("Unexpected transaction statement status")
        if (
            _money(data.get("total_settlement_amount"), "total_settlement_amount")
            != expected
        ):
            raise InvalidTransactionPage(
                "Statement and transaction page amount mismatch"
            )
        n = data.get("total_count")
        if type(n) is not int or n < 0 or (count is not None and n != count):
            raise InvalidTransactionPage("Missing, invalid or inconsistent total_count")
        count = n
        next_token = data.get("next_page_token")
        if next_token is not None and not isinstance(next_token, str):
            raise InvalidTransactionPage("Invalid transaction page token")
        out = []
        for row in data["transactions"]:
            tid = row.get("id") if isinstance(row, dict) else None
            if not isinstance(tid, str) or not tid.strip() or tid in seen:
                raise InvalidTransactionPage("Missing or duplicate transaction ID")
            if row.get("transaction_id", tid) != tid:
                raise InvalidTransactionPage("Inconsistent transaction ID")
            seen.add(tid)
            total += _money(
                row.get("settlement_amount"), "transaction settlement_amount"
            )
            out.append(_normalize(row, currency))
        if len(seen) > n or (next_token and not out):
            raise InvalidTransactionPage("Inconsistent transaction pagination")
        return Page(out, next_token or None)

    transactions = list(walk_pages(fetch, InvalidTransactionPage, endpoint))
    if len(transactions) != count:
        raise InvalidTransactionPage("Transaction count mismatch")
    if total != expected:
        raise InvalidTransactionPage("Statement and transaction sum mismatch")
    return transactions
