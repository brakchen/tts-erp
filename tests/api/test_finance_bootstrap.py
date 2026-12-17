from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from tts_erp_v2.accounts.pages import BUILTIN_ROLES, navigation_pages
from tts_erp_v2.api.v2.finance import coverage, require_finance


def test_finance_default_permissions():
    for name, (_, pages) in BUILTIN_ROLES.items():
        assert ("finance" in pages) == (name == "admin")
    assert any(page.page_id == "finance" for page in navigation_pages(None))


@pytest.mark.parametrize("pages", [None, set(), {"page:bi-cockpit"}, {"page:finance"}])
def test_finance_session(pages):
    user = None if pages is None else SimpleNamespace(pages=pages)
    request = Request({"type": "http", "access_grant": SimpleNamespace(user=user)})
    if pages == {"page:finance"}:
        require_finance(request)
    else:
        with pytest.raises(HTTPException) as exc:
            require_finance(request)
        assert exc.value.status_code == 403


def test_finance_coverage():
    assert coverage(0, 0, False) == "NO_SHOPS"
    assert coverage(2, 0, False) == "NO_ROWS"
    assert coverage(2, 1, False) == "PARTIAL"
    assert coverage(2, 2, True) == "PARTIAL"
    assert coverage(2, 2, False) == "OBSERVED"


def test_bootstrap_empty_database(db_engine, monkeypatch):
    from fastapi import Response
    from sqlalchemy.orm import Session

    from tts_erp_v2.api.v2 import finance

    request = Request({"type": "http", "query_string": b""})
    for shops, expected in [
        ([], "NO_SHOPS"),
        ([finance.Shop(shopPk="9223372036854775807", label="TEST_empty")], "NO_ROWS"),
    ]:
        with Session(db_engine) as session:
            if shops:
                monkeypatch.setattr(
                    finance, "visible_shops", lambda session, shops=shops: shops
                )
            else:
                assert isinstance(finance.visible_shops(session), list)
                session.rollback()
                monkeypatch.setattr(finance, "visible_shops", lambda session: [])
            response = Response()
            result = finance.bootstrap(request, response, session)
            assert result.coverage == expected
            assert result.currencies == []
            assert result.latestBillDay is None
            assert response.headers["cache-control"] == "private, no-store"


def test_finance_http_boundary(db_engine, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

    from tts_erp_v2.api.deps import get_session
    from tts_erp_v2.api.v2 import finance

    app = FastAPI()
    app.include_router(finance.router)
    grant = SimpleNamespace(user=None)

    @app.middleware("http")
    async def auth(request, call_next):
        request.scope["access_grant"] = grant
        return await call_next(request)

    def session():
        with Session(db_engine) as conn:
            yield conn

    app.dependency_overrides[get_session] = session
    shop = finance.Shop(shopPk="9223372036854775807", label="TEST_empty")
    monkeypatch.setattr(finance, "visible_shops", lambda session: [shop])
    with TestClient(app) as client:
        base = "/v2/finance/"
        assert client.get(base + "bootstrap").status_code == 403
        grant.user = SimpleNamespace(user_id=1, pages={"page:finance"})
        bootstrap = client.get(base + "bootstrap")
        assert bootstrap.status_code == 200
        q = {
            "as_of": bootstrap.json()["asOf"],
            "start": "2026-12-14",
            "end": "2026-12-14",
            "currency": "VND",
        }
        for path in (
            "overview",
            "statements",
            "payouts",
            "transactions",
            "components",
            "orders",
        ):
            response = client.get(base + path, params=q)
            assert response.status_code == 200, response.text
            assert response.json()["meta"]["coverage"] == "NO_ROWS"
        assert (
            client.get(base + "overview", params=q | {"shop_pk": "1"}).status_code
            == 404
        )
        assert (
            client.get(base + "overview", params=q | {"end": "2027-06-10"}).status_code
            == 422
        )
        assert (
            client.get(base + "overview", params=q | {"unknown": "1"}).status_code
            == 422
        )
        assert (
            client.get(
                base + "transactions", params=q | {"nonzero": "true"}
            ).status_code
            == 422
        )
        assert (
            client.get(base + "statements", params=q | {"limit": "101"}).status_code
            == 422
        )
        scoped = q | {"shop_pk": shop.shopPk}
        for path, parent in (
            ("statements", {"payout_id": "TEST_PAY"}),
            ("orders", {"payout_id": "TEST_PAY"}),
            ("transactions", {"payout_id": "TEST_PAY"}),
            ("components", {"payout_id": "TEST_PAY"}),
            ("orders", {"statement_id": "TEST_BILL"}),
            ("transactions", {"statement_id": "TEST_BILL"}),
            ("components", {"statement_id": "TEST_BILL"}),
        ):
            response = client.get(base + path, params=scoped | parent)
            assert response.status_code == 200, response.text
            assert response.json()["total"] == 0
        for path in ("orders", "transactions", "components"):
            assert client.get(base + path, params=q | {"payout_id": "TEST_PAY"}).status_code == 422
            assert client.get(
                base + path,
                params=scoped | {"payout_id": "TEST_PAY", "statement_id": "TEST_BILL"},
            ).status_code == 422
        assert client.get(
            base + "statements", params=q | {"payout_id": "TEST_PAY"}
        ).status_code == 422
        assert client.get(
            base + "statements", params=q | {"shop_pk": "1", "payout_id": "TEST_PAY"}
        ).status_code == 404
        assert client.get(
            base + "statements", params=scoped | {"payout_id": "x" * 129}
        ).status_code == 422
        assert (
            client.get(base + "payouts", params=q | {"cursor": "bad"}).status_code
            == 422
        )
        cny = client.get(base + "overview", params=q | {"display_currency": "CNY"})
        assert cny.status_code == 200 and cny.json()["meta"]["displayCurrency"] == "CNY"
        entire = {"as_of": q["as_of"], "currency": "VND", "all_time": "true"}
        for path in (
            "overview",
            "payouts",
            "statements",
            "orders",
            "transactions",
            "components",
        ):
            response = client.get(base + path, params=entire)
            assert response.status_code == 200, response.text
            assert response.json()["meta"]["start"] is None
            assert response.json()["meta"]["end"] is None
        for invalid in (
            q | {"all_time": "true"},
            entire | {"all_time": "false"},
            entire | {"start": "2020-01-01"},
        ):
            assert client.get(base + "overview", params=invalid).status_code == 422
        grant.user.pages.clear()
        assert client.get(base + "overview", params=q).status_code == 403


def test_cny_projection_preserves_source_identity_and_uses_each_money_currency():
    from datetime import UTC, datetime
    from decimal import Decimal

    from tts_erp_v2.analytics.finance.display import display_cny
    from tts_erp_v2.fx.rates import RateMap

    now = datetime.now(UTC)
    snapshot = RateMap(
        1,
        "USD",
        now,
        None,
        now,
        {"USD": Decimal(1), "CNY": Decimal(7), "VND": Decimal(26000)},
    )
    meta = {"currency": "VND"}
    result = {
        "item": {
            "payoutId": "00123",
            "currency": "USD",
            "amount": "2.0000",
            "settlementCurrency": "VND",
            "settlementAmount": "52000.0000",
            "billNet": "78000.0000",
            "delta": "26000.0000",
            "billCount": 2,
        },
        "info": {
            "reserveCurrency": "CNY",
            "reserveAmount": "3.0000",
            "beforeExchangeCurrency": "USD",
            "beforeExchangeAmount": "1.0000",
            "exchangeRate": "42",
        },
        "items": [
            {
                "currency": "VND",
                "net": "-1.0000",
                "fee": None,
                "selectedAmount": "0.0000",
            }
        ],
        "days": [
            {"totals": {"billedAmount": "26000000.0000", "signedDelta": "-26000.0000"}}
        ],
        "parts": [{"amount": "13000.0000"}],
    }
    display_cny(result, meta, snapshot)
    assert meta["displayCurrency"] == "CNY" and meta["missingRates"] == []
    assert result["item"]["amount"] == result["item"]["settlementAmount"] == "14.0000"
    assert (
        result["item"]["delta"] == "7.0000" and result["item"]["billNet"] == "21.0000"
    )
    assert result["item"]["payoutId"] == "00123" and result["item"]["billCount"] == 2
    assert (
        result["info"]["exchangeRate"] == "42"
        and result["info"]["reserveAmount"] == "3.0000"
    )
    assert result["info"]["beforeExchangeAmount"] == "7.0000"
    assert result["items"][0] == {
        "currency": "VND",
        "net": "-0.0003",
        "fee": None,
        "selectedAmount": "0.0000",
    }
    assert result["days"][0]["totals"] == {
        "billedAmount": "7000.0000",
        "signedDelta": "-7.0000",
    }
    assert result["parts"][0]["amount"] == "3.5000"


def test_cny_missing_snapshot_never_mislabels_amounts():
    from tts_erp_v2.analytics.finance.display import display_cny

    meta = {"currency": "VND"}
    result = {"paidNet": "123.0000", "items": [{"paid": "22.0000", "currency": "CNY"}]}
    display_cny(result, meta, None)
    assert result["paidNet"] is None
    assert meta["missingRates"] == ["VND"]
    assert result["items"][0]["paid"] == "22.0000"
