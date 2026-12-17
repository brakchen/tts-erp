"""驾驶舱边界测试：窗口、权限范围、预聚合与无日期事实 — 由 test_bi_cockpit_business_edges.py 无损拆分而来。"""


from __future__ import annotations



import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.api import test_bi_cockpit_business_results as ledger
from tests.api import test_spu_roi_api as seeds
from tts_erp_v2.analytics.spu_profitability import (
    ProfitScope,
    consistent_read_snapshot,
    read_daily_profit_and_roi_in_snapshot,
    read_shop_daily_scope_counts_in_snapshot,
    read_spu_daily_facts_in_snapshot,
)


from tests.api._cockpit_edges_shared import (
    DAY,
    NEXT,
    PREVIOUS,
    _assert_two_days,
    _job,
    _read,
    _response,
    _seed_two_days,
)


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
