"""Adversarial ledgers for scope, fallback, FX and the page's live profit basis.

All amounts are independently worked literals. Corrupting owned test snapshots
is intentional: a fallback must discard their amounts, not just change a label.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tests.api import test_bi_cockpit_business_results as ledger
from tests.api import test_spu_roi_api as seeds
from tests.api.test_spu_roi_fee_rate import _seed_estimate
from tts_erp_v2.analytics import bi_preagg
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    consistent_read_snapshot,
    read_daily_profit_and_roi_in_snapshot,
    read_shop_daily_scope_counts_in_snapshot,
    read_spu_daily_facts_in_snapshot,
)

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


def _assert_two_days(body: dict[str, Any]) -> None:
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


def test_multiday_roi_uses_window_components_not_daily_average(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
    profit_basis,
) -> None:
    _seed_two_days(db_engine, book)
    if source == "preagg":
        _job(db_engine)
    body = _read(
        api_client, readonly_key, book, profit_basis, end_date=NEXT.isoformat()
    )
    assert (body["data_source"], body["totals_source"]) == (source, source)
    _assert_two_days(body)


def test_revoked_shop_with_same_product_id_cannot_pollute_any_response_section(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
    profit_basis,
) -> None:
    with Session(db_engine) as session:
        ledger._order(session, book)
        ledger._ad(session)
        blocked = seeds._seed_shop(session, "TEST_COCKPIT_BOOK_REVOKED")
        spu = seeds._seed_spu(session, blocked, ledger.SPU)
        ledger._order(
            session,
            {"shop_pk": blocked, "spu_pk": spu},
            key="REVOKED",
            price="999000000",
        )
        seeds._seed_ad_dump(
            session,
            seller="TEST_COCKPIT_BOOK_REVOKED",
            product_id=ledger.SPU,
            campaign_id="TEST_REVOKED_AD",
            spend="9999",
            orders="1",
            gmv="99999",
            day=DAY.isoformat(),
        )
        session.commit()
    # Fill the cache while BOTH shops are authorized; then revoke the noisy shop.
    if source == "preagg":
        _job(db_engine)
    with db_engine.begin() as connection:
        connection.execute(
            text("UPDATE commerce.shops SET credential_id = NULL WHERE id = :pk"),
            {"pk": blocked},
        )
    for scope in (book["shop_pk"], None):
        body = _read(api_client, readonly_key, book, profit_basis, shop_pk=scope)
        assert (body["data_source"], body["totals_source"]) == (source, source)
        assert body["scope"]["shop_count"] == 1
        assert body["totals"] == {
            "gmv": "1000.0000",
            "sales": "1000.0000",
            "net_revenue": "800.0000",
            "net_profit": "620.0000",
            "ad_spend": "100.0000",
            "roi_real": "8.0000",
            "order_count": 1,
            "refund_rate": "0.0000",
            "spu_count": 1,
        }
        assert [(r["shop_pk"], r["gmv"], r["ad_spend"]) for r in body["shops"]] == [
            (book["shop_pk"], "1000.0000", "100.0000")
        ]
        assert [(r["spu_pk"], r["net_profit"]) for r in body["top_spus"]] == [
            (book["spu_pk"], "620.0000")
        ]
        assert [
            (r["gmv"], r["net_profit"], r["order_count"]) for r in body["series"]
        ] == [("1000.0000", "620.0000", 1)]
    denied = _response(api_client, readonly_key, book, profit_basis, shop_pk=blocked)
    assert denied.status_code == 404
    assert denied.json()["detail"] == "shop not found or not authorized"


@pytest.mark.parametrize(
    "fault",
    [
        "shop-hole",
        "shop-previous-hole",
        "shop-version",
        "shop-stale",
        "scope-hole",
        "scope-version",
        "scope-stale",
        "spu-version",
    ],
)
def test_bad_preagg_discards_poisoned_amounts_for_the_whole_window(
    api_client,
    readonly_key,
    db_engine,
    book,
    profit_basis,
    monkeypatch,
    fault,
) -> None:
    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "1")
    _seed_two_days(db_engine, book)
    _job(db_engine)
    table = {"shop": "bi_shop_daily", "scope": "bi_scope_daily", "spu": "bi_spu_daily"}[
        fault.split("-")[0]
    ]
    poison = {
        "bi_shop_daily": "gmv_vnd=99000000, ad_spend_usd=999, net_profit_cny=99999, roi_nc_prime_cny=99999",
        "bi_scope_daily": "gmv_vnd=99000000, order_count=999",
        "bi_spu_daily": "sales_vnd=99000000, unsettled_sales_vnd=99000000, spend_usd=999",
    }[table]
    with db_engine.begin() as connection:
        connection.execute(
            text(
                f"UPDATE analytics.{table} SET {poison} WHERE shop_pk=:pk AND report_day >= :day"
            ),
            {"pk": book["shop_pk"], "day": DAY},
        )
        if fault.endswith("hole"):
            day = PREVIOUS if fault == "shop-previous-hole" else NEXT
            connection.execute(
                text(
                    f"DELETE FROM analytics.{table} WHERE shop_pk=:pk AND report_day=:day"
                ),
                {"pk": book["shop_pk"], "day": day},
            )
        elif fault.endswith("version"):
            connection.execute(
                text(
                    f"UPDATE analytics.{table} SET calculation_version='TEST_OLD_VERSION' WHERE shop_pk=:pk AND report_day=:day"
                ),
                {"pk": book["shop_pk"], "day": NEXT},
            )
        else:
            connection.execute(
                text(
                    f"UPDATE analytics.{table} SET calculated_at=calculated_at - interval '31 minutes' WHERE shop_pk=:pk"
                ),
                {"pk": book["shop_pk"]},
            )
    body = _read(
        api_client, readonly_key, book, profit_basis, end_date=NEXT.isoformat()
    )
    expected = (
        ("engine", "preagg") if fault.startswith("shop-") else ("preagg", "engine")
    )
    assert (body["data_source"], body["totals_source"]) == expected
    _assert_two_days(body)


@pytest.mark.parametrize(
    ("mode", "bounds", "gmv", "revenue", "profit", "spend", "roi", "orders", "days"),
    [
        (
            "end-only",
            {"start_date": None, "end_date": "2026-10-05"},
            "1200.0000",
            "960.0000",
            "650.0000",
            "150.0000",
            "6.4000",
            2,
            ["2026-10-04", "2026-10-05"],
        ),
        (
            "start-only",
            {"start_date": "2026-10-05", "end_date": None},
            "1500.0000",
            "1200.0000",
            "740.0000",
            "300.0000",
            "4.0000",
            2,
            ["2026-10-05", "2026-10-06"],
        ),
        (
            "all",
            {"start_date": None, "end_date": None},
            "1700.0000",
            "1360.0000",
            "770.0000",
            "350.0000",
            "3.8857",
            3,
            ["2026-10-04", "2026-10-05", "2026-10-06"],
        ),
    ],
)
def test_open_windows_have_exact_financials_without_inventing_previous_periods(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
    profit_basis,
    mode,
    bounds,
    gmv,
    revenue,
    profit,
    spend,
    roi,
    orders,
    days,
) -> None:
    _seed_two_days(db_engine, book)
    if source == "preagg":
        _job(db_engine)
    body = _read(api_client, readonly_key, book, profit_basis, **bounds)
    assert (body["data_source"], body["totals_source"]) == (source, source)
    assert body["totals"] == {
        "gmv": gmv,
        "sales": gmv,
        "net_revenue": revenue,
        "net_profit": profit,
        "ad_spend": spend,
        "roi_real": roi,
        "order_count": orders,
        "refund_rate": "0.0000",
        "spu_count": 1,
    }
    assert [r["date"] for r in body["series"]] == days
    assert body["range"]["start"] == days[0]
    assert body["range"]["end"] == days[-1]
    assert body["previous"] is None
    assert body["range"]["previous_start"] is None
    assert body["range"]["previous_end"] is None


def test_undated_paid_order_survives_unbounded_totals_without_an_invented_trend_day(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
    profit_basis,
) -> None:
    _seed_two_days(db_engine, book)
    if source == "preagg":
        _job(db_engine)
    with Session(db_engine) as session:
        pk = ledger._order(session, book, key="UNDATED", price="100000")
        session.execute(
            text(
                "UPDATE commerce.sales_orders SET order_time=NULL, paid_at=NULL WHERE id=:pk"
            ),
            {"pk": pk},
        )
        session.commit()
    body = _read(
        api_client, readonly_key, book, profit_basis, start_date=None, end_date=None
    )
    assert body["data_source"] == source
    assert body["totals_source"] == "engine"
    assert body["totals"] == {
        "gmv": "1900.0000",
        "sales": "1900.0000",
        "net_revenue": "1520.0000",
        "net_profit": "850.0000",
        "ad_spend": "350.0000",
        "roi_real": "4.3429",
        "order_count": 4,
        "refund_rate": "0.0000",
        "spu_count": 1,
    }
    assert [(r["date"], r["net_profit"]) for r in body["series"]] == [
        ("2026-10-04", "30.0000"),
        ("2026-10-05", "620.0000"),
        ("2026-10-06", "120.0000"),
    ]
    assert body["range"]["start"] == "2026-10-04"
    assert body["range"]["end"] == "2026-10-06"
    assert body["previous"] is None


def test_fx_change_preserves_stored_daily_components_and_revalues_window_totals(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
    profit_basis,
    fx_ids,
) -> None:
    with Session(db_engine) as session:
        ledger._order(session, book)
        ledger._ad(session)
        session.commit()
    if source == "preagg":
        _job(db_engine)
    _fx(db_engine, fx_ids, {"USD": "1", "VND": "10000", "CNY": "20"})
    body = _read(api_client, readonly_key, book, profit_basis)
    assert (body["data_source"], body["totals_source"]) == (source, source)
    assert body["totals"] == {
        "gmv": "2000.0000",
        "sales": "2000.0000",
        "net_revenue": "1600.0000",
        "net_profit": "1320.0000",
        "ad_spend": "200.0000",
        "roi_real": "8.0000",
        "order_count": 1,
        "refund_rate": "0.0000",
        "spu_count": 1,
    }
    stored = source == "preagg"
    assert body["series"] == [
        {
            "date": "2026-10-05",
            "gmv": "2000.0000",
            "order_count": 1,
            "ad_spend": "200.0000",
            "net_profit": "620.0000"
            if stored and profit_basis is None
            else "1320.0000",
            "roi_real": "8.0000",
            "roi_breakeven": "1.1111" if stored else "1.0526",
            "ad_system_actual_roi": "5.0000",
            "ad_system_breakeven_roi": "0.6944" if stored else "0.6579",
        }
    ]


@pytest.mark.parametrize("freshness", ["today-newer", "daily-newer", "tie"])
def test_ad_campaigns_endpoints_and_realtime_dedup_have_exact_spend_and_profit(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
    profit_basis,
    freshness,
) -> None:
    with Session(db_engine) as session:
        ledger._order(session, book)
        ledger._ad(session)
        seeds._seed_ad_dump(
            session,
            seller=ledger.SELLER,
            product_id=ledger.SPU,
            campaign_id="TEST_COCKPIT_BOOK_SECOND_CAMPAIGN",
            spend="5",
            orders="1",
            gmv="25",
            day=DAY.isoformat(),
        )
        # A non-product endpoint must not duplicate either campaign's spend.
        session.execute(
            text("""
            INSERT INTO plugin.ad_daily (seller_id, advertiser_id, endpoint, campaign_id, product_id,
                day, mixed_real_cost, onsite_roi2_shopping_value, metrics_extra)
            SELECT seller_id, advertiser_id, '/TEST_campaign_log', campaign_id, product_id,
                day, 9999, 99999, '{}'::jsonb FROM plugin.ad_daily
            WHERE seller_id=:seller AND mixed_real_cost=10
        """),
            {"seller": ledger.SELLER},
        )
        offset = {
            "today-newer": "1 second",
            "daily-newer": "-1 second",
            "tie": "0 seconds",
        }[freshness]
        session.execute(
            text("""
            INSERT INTO plugin.ad_today (seller_id, advertiser_id, endpoint, campaign_id, product_id,
                day, mixed_real_cost, onsite_roi2_shopping_value, updated_at)
            SELECT seller_id, advertiser_id, endpoint, campaign_id, product_id,
                day, 12, 100, updated_at + CAST(:offset AS interval) FROM plugin.ad_daily
            WHERE seller_id=:seller AND mixed_real_cost=10
        """),
            {"seller": ledger.SELLER, "offset": offset},
        )
        session.commit()
    if source == "preagg":
        _job(db_engine)
    body = _read(api_client, readonly_key, book, profit_basis)
    live = profit_basis == "shop_comparison" and freshness == "today-newer"
    assert body["totals"] == {
        "gmv": "1000.0000",
        "sales": "1000.0000",
        "net_revenue": "800.0000",
        "net_profit": "550.0000" if live else "570.0000",
        "ad_spend": "170.0000" if live else "150.0000",
        "roi_real": "5.3333",
        "order_count": 1,
        "refund_rate": "0.0000",
        "spu_count": 1,
    }
    assert body["series"][0]["net_profit"] == ("550.0000" if live else "570.0000")
    assert body["series"][0]["ad_spend"] == ("170.0000" if live else "150.0000")
    assert body["series"][0]["ad_system_actual_roi"] == "5.0000"
    assert (body["data_source"], body["totals_source"]) == (source, source)


@pytest.mark.parametrize(
    ("data_source", "totals_source"),
    [
        ("engine", "engine"),
        ("engine", "preagg"),
        ("preagg", "engine"),
        ("preagg", "preagg"),
    ],
)
def test_vn_and_gb_on_dst_transition_share_vietnam_midnight_in_all_source_combinations(
    api_client,
    readonly_key,
    db_engine,
    book,
    profit_basis,
    monkeypatch,
    data_source,
    totals_source,
) -> None:
    # GB changes clocks on Oct 25; report dates remain Vietnam's UTC+7 dates.
    monkeypatch.setattr(ledger, "NOW", datetime(2026, 10, 26, 12, tzinfo=UTC))
    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "1")
    with Session(db_engine) as session:
        other = seeds._seed_shop(session, "TEST_COCKPIT_BOOK_GB", region="GB")
        other_spu = seeds._seed_spu(session, other, "TEST_COCKPIT_BOOK_GB_SPU")
        gb = {"shop_pk": other, "spu_pk": other_spu}
        ledger._order(session, book, key="VN_START", at="2026-10-24T17:00:00Z")
        ledger._order(
            session, gb, key="GB_END", at="2026-10-25T16:59:59.999999Z", qty="1"
        )
        ledger._order(
            session,
            gb,
            key="GB_BEFORE",
            at="2026-10-24T16:59:59.999999Z",
            qty="1",
            price="900000",
        )
        ledger._order(
            session,
            gb,
            key="GB_AFTER",
            at="2026-10-25T17:00:00Z",
            qty="1",
            price="900000",
        )
        ledger._ad(session, day=date(2026, 10, 25))
        seeds._seed_ad_dump(
            session,
            seller="TEST_COCKPIT_BOOK_GB",
            product_id="TEST_COCKPIT_BOOK_GB_SPU",
            campaign_id="TEST_COCKPIT_BOOK_GB_AD",
            spend="30",
            orders="1",
            gmv="150",
            day="2026-10-25",
        )
        session.commit()
    _seed_estimate(db_engine, other, rate="0.2")
    _job(db_engine, now=ledger.NOW)
    with db_engine.begin() as connection:
        for kind, expected in (
            ("bi_shop_daily", data_source),
            ("bi_scope_daily", totals_source),
        ):
            if expected == "engine":
                connection.execute(
                    text(
                        f"UPDATE analytics.{kind} SET calculation_version='TEST_OLD_VERSION' WHERE shop_pk IN (:a,:b)"
                    ),
                    {"a": book["shop_pk"], "b": other},
                )
    body = _read(
        api_client,
        readonly_key,
        book,
        profit_basis,
        shop_pk=None,
        start_date="2026-10-25",
        end_date="2026-10-25",
    )
    assert (body["data_source"], body["totals_source"]) == (data_source, totals_source)
    assert body["range"]["timezone"] == "Asia/Ho_Chi_Minh"
    assert body["range"]["timezone_source"] == "vietnam"
    assert body["totals"] == {
        "gmv": "1500.0000",
        "sales": "1500.0000",
        "net_revenue": "1200.0000",
        "net_profit": "680.0000",
        "ad_spend": "400.0000",
        "roi_real": "3.0000",
        "order_count": 2,
        "refund_rate": "0.0000",
        "spu_count": 2,
    }
    assert body["series"] == [
        {
            "date": "2026-10-25",
            "gmv": "1500.0000",
            "order_count": 2,
            "ad_spend": "400.0000",
            "net_profit": "680.0000",
            "roi_real": "3.0000",
            "roi_breakeven": "1.1111",
            "ad_system_actual_roi": "5.0000",
            "ad_system_breakeven_roi": "1.8519",
        }
    ]
    assert [(r["region"], r["gmv"], r["ad_spend"]) for r in body["shops"]] == [
        ("VN", "1000.0000", "100.0000"),
        ("GB", "500.0000", "300.0000"),
    ]
    assert body["previous"] == {
        "gmv": "900.0000",
        "order_count": 1,
        "ad_spend": "0.0000",
    }


@pytest.mark.parametrize(
    "rates",
    [
        {},
        {"USD": "1", "CNY": "10"},
        {"USD": "1", "VND": "10000"},
        {"CNY": "0", "VND": "10000"},
        {"CNY": "10", "VND": "0"},
        {"CNY": "-1", "VND": "10000"},
        {"CNY": "10", "VND": "-1"},
        {"CNY": "NaN", "VND": "10000"},
        {"CNY": "10", "VND": "NaN"},
    ],
    ids=[
        "empty",
        "missing-vnd",
        "missing-cny",
        "zero-cny",
        "zero-vnd",
        "negative-cny",
        "negative-vnd",
        "nan-cny",
        "nan-vnd",
    ],
)
def test_bad_latest_fx_snapshot_returns_explicit_503_even_with_valid_cached_metrics(
    api_client,
    readonly_key,
    db_engine,
    book,
    fx_ids,
    rates,
    monkeypatch,
) -> None:
    monkeypatch.setenv("TTS_ERP_BI_PREAGG_READ", "1")
    with Session(db_engine) as session:
        ledger._order(session, book)
        ledger._ad(session)
        session.commit()
    _job(db_engine)
    _fx(db_engine, fx_ids, rates)
    response = _response(api_client, readonly_key, book, "shop_comparison")
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "FX_RATE_UNAVAILABLE"
    assert body["message"] == "汇率数据缺失，无法计算结果"
    assert body["retryable"] is True
    assert body["requestId"]
    assert "totals" not in body


def test_empty_unbounded_scope_has_no_invented_range_or_previous_period(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
    profit_basis,
) -> None:
    if source == "preagg":
        _job(db_engine)
    body = _read(
        api_client, readonly_key, book, profit_basis, start_date=None, end_date=None
    )
    assert body["range"]["start"] is None
    assert body["range"]["end"] is None
    assert body["range"]["days"] == 0
    assert body["range"]["previous_start"] is None
    assert body["range"]["previous_end"] is None
    assert body["previous"] is None
    assert body["series"] == []
    assert body["shops"] == []
    assert body["top_spus"] == []
    assert body["totals"]["net_profit"] == "0.0000"
    assert body["totals"]["roi_real"] is None


def test_no_usd_snapshot_returns_the_fx_error_instead_of_zero_totals(
    api_client,
    readonly_key,
    db_engine,
    book,
) -> None:
    # Hide and restore snapshots only inside this runner's ephemeral database.
    with db_engine.begin() as connection:
        hidden = (
            connection.execute(
                text(
                    "UPDATE fx.exchange_rate_snapshots SET base_code='TEST_COCKPIT_HIDDEN_USD' "
                    "WHERE base_code='USD' RETURNING id"
                )
            )
            .scalars()
            .all()
        )
    try:
        response = _response(api_client, readonly_key, book, "shop_comparison")
        assert response.status_code == 503
        body = response.json()
        assert body["code"] == "FX_RATE_UNAVAILABLE"
        assert body["message"] == "汇率数据缺失，无法计算结果"
        assert body["retryable"] is True
        assert body["requestId"]
        assert "totals" not in body
    finally:
        with db_engine.begin() as connection:
            for pk in hidden:
                connection.execute(
                    text(
                        "UPDATE fx.exchange_rate_snapshots SET base_code='USD' WHERE id=:pk"
                    ),
                    {"pk": pk},
                )


def test_public_daily_readers_exclude_undated_facts_before_sorting(
    db_engine,
    book,
) -> None:
    _seed_two_days(db_engine, book)
    with Session(db_engine) as session:
        pk = ledger._order(session, book, key="UNDATED_PUBLIC", price="100000")
        session.execute(
            text(
                "UPDATE commerce.sales_orders SET order_time=NULL, paid_at=NULL WHERE id=:pk"
            ),
            {"pk": pk},
        )
        session.commit()
    with (
        Session(db_engine) as session,
        consistent_read_snapshot(session) as calculated_at,
    ):
        scope = ProfitScope(shop_pk=book["shop_pk"])
        facts = read_spu_daily_facts_in_snapshot(
            session, scope=scope, calculated_at=calculated_at, wide=True
        )
        counts = read_shop_daily_scope_counts_in_snapshot(
            session, scope=scope, calculated_at=calculated_at
        )
        daily = read_daily_profit_and_roi_in_snapshot(
            session, scope=scope, calculated_at=calculated_at
        )
    assert [(r.report_day, r.order_count, r.units_sold) for r in facts] == [
        (PREVIOUS, 1, 2),
        (DAY, 1, 2),
        (NEXT, 1, 2),
    ]
    assert [(r.report_day, r.order_count, r.gmv_vnd) for r in counts] == [
        (PREVIOUS, 1, 200000),
        (DAY, 1, 1000000),
        (NEXT, 1, 500000),
    ]
    assert [(r.day, r.net_profit_cny) for r in daily.net_profit] == [
        (PREVIOUS, 30),
        (DAY, 620),
        (NEXT, 120),
    ]


def test_only_undated_orders_keep_totals_and_have_an_empty_trend(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
    profit_basis,
) -> None:
    with Session(db_engine) as session:
        pk = ledger._order(session, book, key="ONLY_UNDATED", price="100000")
        session.execute(
            text(
                "UPDATE commerce.sales_orders SET order_time=NULL, paid_at=NULL WHERE id=:pk"
            ),
            {"pk": pk},
        )
        session.commit()
    if source == "preagg":
        _job(db_engine)
    body = _read(
        api_client, readonly_key, book, profit_basis, start_date=None, end_date=None
    )
    assert body["totals_source"] == "engine"
    assert body["totals"] == {
        "gmv": "200.0000",
        "sales": "200.0000",
        "net_revenue": "160.0000",
        "net_profit": "80.0000",
        "ad_spend": "0.0000",
        "roi_real": None,
        "order_count": 1,
        "refund_rate": "0.0000",
        "spu_count": 1,
    }
    assert body["range"]["start"] is None
    assert body["range"]["end"] is None
    assert body["range"]["days"] == 0
    assert body["previous"] is None
    assert body["series"] == []
