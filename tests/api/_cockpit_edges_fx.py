"""驾驶舱边界测试：汇率、广告花费与越南日界（DST） — 由 test_bi_cockpit_business_edges.py 无损拆分而来。"""


from __future__ import annotations


from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api import test_bi_cockpit_business_results as ledger
from tests.api import test_spu_roi_api as seeds
from tests.api.test_spu_roi_fee_rate import _seed_estimate


from tests.api._cockpit_edges_shared import (
    DAY,
    _fx,
    _job,
    _read,
    _response,
    _unavailable_forecast,
)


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
            **_unavailable_forecast(profit_basis, 1),
            "roi_real": "8.0000",
            "roi_breakeven": "1.1111" if stored else "1.0526",
            "ad_system_actual_roi": "5.0000",
            "ad_system_breakeven_roi": "0.6944" if stored else "0.6579",
        }
    ]


def test_ad_campaigns_endpoints_have_exact_spend_and_profit(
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
        session.commit()
    if source == "preagg":
        _job(db_engine)
    body = _read(api_client, readonly_key, book, profit_basis)
    assert body["totals"] == {
        "gmv": "1000.0000",
        "sales": "1000.0000",
        "net_revenue": "800.0000",
        "net_profit": "570.0000",
        "ad_spend": "150.0000",
        "roi_real": "5.3333",
        "order_count": 1,
        "refund_rate": "0.0000",
        "spu_count": 1,
    }
    assert body["series"][0]["net_profit"] == "570.0000"
    assert body["series"][0]["ad_spend"] == "150.0000"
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
            # Neither alias is in the all-shop comparison scope.
            **_unavailable_forecast(profit_basis, 0),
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
