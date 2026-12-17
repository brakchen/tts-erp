"""驾驶舱边界测试共享夹具与助手 — 由 test_bi_cockpit_business_edges.py 无损拆分而来。"""


from __future__ import annotations


from collections.abc import Iterator
from datetime import date, datetime
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tests.api import test_bi_cockpit_business_results as ledger
from tts_erp_v2.analytics import bi_preagg


pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


DAY = ledger.DAY


NEXT = date(2026, 10, 6)


PREVIOUS = date(2026, 10, 4)


# Register the existing pytest fixture objects without collecting its tests.
book = ledger.book


source = ledger.source


@pytest.fixture(params=[None, "shop_comparison"], ids=["default-basis", "page-basis"])
def profit_basis(request: pytest.FixtureRequest) -> str | None:
    return request.param


@pytest.fixture
def fx_ids(db_engine: Engine, book: dict[str, int]) -> Iterator[list[int]]:
    owned: list[int] = []
    yield owned
    with db_engine.begin() as connection:
        for pk in owned:
            connection.execute(
                text("DELETE FROM fx.exchange_rate_snapshots WHERE id = :pk"),
                {"pk": pk},
            )


def _job(db_engine: Engine, *, now: datetime = ledger.NOW) -> None:
    result = bi_preagg.run(lambda: Session(db_engine), days=6, now=now)
    assert not result.skipped


def _response(api_client, key: str, book: dict[str, int], basis: str | None, **params):
    query = {
        "shop_pk": book["shop_pk"],
        "start_date": DAY.isoformat(),
        "end_date": DAY.isoformat(),
        **params,
    }
    if basis is not None:
        query["profit_basis"] = basis
    return api_client.get(
        "/v2/bi/cockpit",
        headers={"X-API-Key": key},
        params={k: v for k, v in query.items() if v is not None},
    )


def _read(
    api_client, key: str, book: dict[str, int], basis: str | None, **params
) -> dict[str, Any]:
    response = _response(api_client, key, book, basis, **params)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["profit_basis"] == basis
    return body


def _fx(db_engine: Engine, owned: list[int], rates: dict[str, str]) -> None:
    with db_engine.begin() as connection:
        pk = connection.execute(
            text(
                "INSERT INTO fx.exchange_rate_snapshots "
                "(base_code, upstream_last_update, next_update_at, fetched_at, rates_count) "
                "VALUES ('USD', '2100-01-01T00:00:00Z', '2100-01-02T00:00:00Z', now(), :n) RETURNING id"
            ),
            {"n": len(rates)},
        ).scalar_one()
        owned.append(pk)
        for code, rate in rates.items():
            connection.execute(
                text(
                    "INSERT INTO fx.exchange_rates (snapshot_id, base_code, target_code, rate) "
                    "VALUES (:pk, 'USD', :code, :rate)"
                ),
                {"pk": pk, "code": code, "rate": rate},
            )


def _seed_two_days(db_engine: Engine, book: dict[str, int]) -> None:
    with Session(db_engine) as session:
        ledger._order(session, book)
        ledger._ad(session)
        ledger._order(
            session, book, key="NEXT", at="2026-10-06T08:00:00Z", price="250000"
        )
        ledger._ad(session, day=NEXT, spend="20", gmv="100")
        ledger._order(
            session, book, key="PREVIOUS", at="2026-10-04T08:00:00Z", price="100000"
        )
        ledger._ad(session, day=PREVIOUS, spend="5", gmv="25")
        session.commit()


def _unavailable_forecast(basis: str | None, orders: int) -> dict[str, Any]:
    if basis != "shop_comparison":
        return {}
    return {
        "forecast_profit": None,
        "forecast_quality": {
            "total_count": orders,
            "covered_count": 0,
            "estimated_count": 0,
            "missing_count": orders,
            "coverage_rate": "0" if orders else None,
        },
    }


def _assert_two_days(body: dict[str, Any]) -> None:
    missing = _unavailable_forecast(body["profit_basis"], 1)
    assert body["totals"] == {
        "gmv": "1500.0000",
        "sales": "1500.0000",
        "net_revenue": "1200.0000",
        "net_profit": "740.0000",
        "ad_spend": "300.0000",
        "roi_real": "4.0000",
        "order_count": 2,
        "refund_rate": "0.0000",
        "spu_count": 1,
    }
    assert body["series"] == [
        {
            "date": "2026-10-05",
            "gmv": "1000.0000",
            "order_count": 1,
            "ad_spend": "100.0000",
            "net_profit": "620.0000",
            **missing,
            "roi_real": "8.0000",
            "roi_breakeven": "1.1111",
            "ad_system_actual_roi": "5.0000",
            "ad_system_breakeven_roi": "0.6944",
        },
        {
            "date": "2026-10-06",
            "gmv": "500.0000",
            "order_count": 1,
            "ad_spend": "200.0000",
            "net_profit": "120.0000",
            **missing,
            "roi_real": "2.0000",
            "roi_breakeven": "1.2500",
            "ad_system_actual_roi": "5.0000",
            "ad_system_breakeven_roi": "3.1250",
        },
    ]
    assert body["previous"] == {
        "gmv": "200.0000",
        "order_count": 1,
        "ad_spend": "50.0000",
    }
    assert [
        (r["gmv"], r["net_profit"], r["roi_real"], r["order_count"])
        for r in body["top_spus"]
    ] == [("1500.0000", "740.0000", "4.0000", 2)]
    assert [(r["gmv"], r["ad_spend"], r["order_count"]) for r in body["shops"]] == [
        ("1500.0000", "300.0000", 2)
    ]
