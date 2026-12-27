"""Contract tests for TikTok's statement-level 202501 transaction feed."""

from __future__ import annotations

from unittest.mock import Mock, call

import pytest

from tts_erp_v2.jobs.tiktok.finance._constants import (
    InvalidTransactionPage,
    UpstreamJobError,
)
from tts_erp_v2.jobs.tiktok.finance._v202501 import fetch_transactions

_PATH = "/finance/202501/statements/TEST_STMT/statement_transactions"


def _statement(amount: str = "0.30") -> dict:
    return {"id": "TEST_STMT", "currency": "USD", "settlement_amount": amount}


def _sale(index: int, amount: str) -> dict:
    return {
        "id": f"TEST_TX_{index}",
        "order_id": f"TEST_ORDER_{index}",
        "type": "ORDER",
        "settlement_amount": amount,
    }


def _page(**changes: object) -> dict:
    data = {
        "id": "TEST_STMT",
        "currency": "USD",
        "status": "SETTLED",
        "total_count": 2,
        "total_settlement_amount": "0.30",
        "transactions": [_sale(1, "0.10"), _sale(2, "0.20")],
        "next_page_token": "",
        **changes,
    }
    return {"code": 0, "data": data}


def test_verified_pages_preserve_raw_breakdowns_and_project_components() -> None:
    first = dict(
        _sale(1, "0.10"),
        fee_tax_amount="-0.05",
        shipping_cost_amount="-0.02",
        revenue_amount="0.17",
        revenue_breakdown={
            "subtotal_before_discount_amount": "0.19",
            "seller_discount_amount": "-0.02",
        },
        fee_tax_breakdown={
            "fee": {"platform_commission_amount": "-0.04"},
            "tax": {"pit_amount": "-0.01"},
        },
        shipping_cost_breakdown={
            "actual_shipping_fee_amount": "-0.03",
            "supplementary_component": {"customer_shipping_fee": "0.01"},
        },
        supplementary_component={
            "customer_refund_amount": "0",
            "unknown_new_field": "kept",
        },
    )
    adjustment = {
        "id": "TEST_TX_2",
        "type": "SATISFACTION_SUBSIDY",
        "adjustment_order_id": "TEST_ORDER_1",
        "settlement_amount": "0.20",
    }
    proxy = Mock(
        side_effect=[
            _page(transactions=[first], next_page_token="TEST_PAGE"),
            _page(transactions=[adjustment]),
        ]
    )
    sale, subsidy = fetch_transactions(proxy, statement=_statement(), page_size=1)
    body = {"sort_field": "order_create_time", "page_size": 1}
    assert proxy.call_args_list == [
        call("GET", _PATH, body=body),
        call("GET", _PATH, body={**body, "page_token": "TEST_PAGE"}),
    ]
    assert sale == {
        **first,
        "currency": "USD",
        "fee_amount": "-0.07",
        "customer_refund_amount": "0",
        "gross_sales_amount": "0.19",
        "seller_discount_amount": "-0.02",
        "platform_commission_amount": "-0.04",
        "pit_amount": "-0.01",
        "actual_shipping_fee_amount": "-0.03",
        "customer_shipping_fee_amount": "0.01",
    }
    assert "fee_amount" not in first
    assert subsidy == {**adjustment, "currency": "USD"}


def test_zero_bill_can_be_empty_or_have_offsetting_order_and_refund() -> None:
    empty = _page(total_count=0, total_settlement_amount="0", transactions=[])
    assert (
        fetch_transactions(
            Mock(return_value=empty), statement=_statement("0"), page_size=100
        )
        == []
    )
    refund = dict(
        _sale(2, "-0.3"), supplementary_component={"customer_refund_amount": "-0.30"}
    )
    page = _page(total_settlement_amount="0", transactions=[_sale(1, "0.30"), refund])
    rows = fetch_transactions(
        Mock(return_value=page), statement=_statement("0"), page_size=100
    )
    assert rows[1]["customer_refund_amount"] == "-0.30"
    assert rows[1]["settlement_amount"] == "-0.3"


def test_negative_statement_valid_without_payment_id() -> None:
    page = _page(
        total_count=1, total_settlement_amount="-4", transactions=[_sale(1, "-4.0000")]
    )
    rows = fetch_transactions(
        Mock(return_value=page), statement=_statement("-4"), page_size=100
    )
    assert len(rows) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"total_count": 0, "transactions": []},
        {"total_count": 3},
        {"total_count": -1},
        {"total_count": True},
        {"total_count": None},
        {"currency": "VND"},
        {"status": "FAILED"},
        {"id": "TEST_OTHER"},
        {"transactions": None},
        {"transactions": [None]},
        {"next_page_token": 25},
        {"total_settlement_amount": None},
        {"total_settlement_amount": "0.3001"},
        {"transactions": [_sale(1, "0.1"), _sale(2, "0.2001")]},
        {"transactions": [_sale(1, "0.1"), _sale(1, "0.2")]},
    ],
)
def test_invalid_page_fails_closed(changes: dict) -> None:
    with pytest.raises(InvalidTransactionPage):
        fetch_transactions(
            Mock(return_value=_page(**changes)), statement=_statement(), page_size=100
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"id": ""},
        {"order_id": ""},
        {"order_id": "0"},
        {"order_id": None},
        {"transaction_id": "TEST_OTHER"},
        {"currency": "VND"},
        {"settlement_amount_currency": "VND"},
        {"settlement_amount": None},
        {"settlement_amount": "NaN"},
        {"settlement_amount": "Infinity"},
        {"settlement_amount": "0.20001"},
        {"type": ""},
        {"fee_tax_amount": "invalid"},
        {"supplementary_component": {"customer_refund_amount": "NaN"}},
        {"fee_tax_breakdown": {"fee": ["invalid"]}},
    ],
)
def test_invalid_transaction_fails_closed(changes: dict) -> None:
    page = _page(transactions=[_sale(1, "0.10"), {**_sale(2, "0.20"), **changes}])
    with pytest.raises(InvalidTransactionPage):
        fetch_transactions(
            Mock(return_value=page), statement=_statement(), page_size=100
        )


@pytest.mark.parametrize(
    "last",
    [
        _page(transactions=[_sale(1, "0.20")]),
        _page(transactions=[_sale(2, "0.20")], total_count=3),
        _page(transactions=[_sale(2, "0.20")], total_settlement_amount="0.31"),
        _page(transactions=[_sale(2, "0.20")], next_page_token="TEST_PAGE"),
        _page(transactions=[_sale(2, "0.20")], currency="VND"),
        _page(transactions=[_sale(2, "0.20")], id="TEST_OTHER"),
        {"code": 0, "data": {"statement_transactions": []}},
        {"code": 123, "message": "TEST_ERROR"},
    ],
)
def test_later_page_failure_does_not_return_a_partial_statement(last: dict) -> None:
    proxy = Mock(
        side_effect=[
            _page(transactions=[_sale(1, "0.1")], next_page_token="TEST_PAGE"),
            last,
        ]
    )
    with pytest.raises(UpstreamJobError):
        fetch_transactions(proxy, statement=_statement(), page_size=1)
    assert proxy.call_count == 2
