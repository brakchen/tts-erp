"""Fixed business ledgers through the cockpit HTTP boundary, not engine parity.

The worked amounts live in docs/testing/cockpit-business-results.md. Expected
values are literals: neither the formula nor another endpoint is the oracle.
Every ledger runs against real facts and the real pre-aggregation writer.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, tzinfo
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tests.analytics.test_bi_preagg import _ensure_preagg_migration
from tests.api import test_spu_roi_api as seeds
from tests.api.test_bi_cockpit import _seed_cancelled_full_loss
from tests.api.test_spu_roi_fee_rate import _seed_estimate
from tts_erp_v2.analytics import bi_preagg
from tts_erp_v2.analytics.spu_profitability import _snapshot

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]

DAY = date(2026, 10, 5)
NOW = datetime(2026, 10, 6, 12, tzinfo=UTC)
SELLER = "TEST_COCKPIT_BOOK"
SPU = "TEST_COCKPIT_BOOK_A"
ROI_FIELDS = (
    "roi_real",
    "roi_breakeven",
    "ad_system_actual_roi",
    "ad_system_breakeven_roi",
)


@pytest.fixture(params=["engine", "preagg"])
def source(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv(
        "TTS_ERP_BI_PREAGG_READ", "1" if request.param == "preagg" else "0"
    )
    return request.param


@pytest.fixture
def book(
    db_engine: Engine, _isolate_state, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, int]]:
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return NOW.astimezone(tz) if tz else NOW

    monkeypatch.setattr(_snapshot, "datetime", FrozenDateTime)
    # Patch only fixture constants, never production calculation/fact readers.
    # 1 USD = 10 CNY = 10,000 VND; hence 1 CNY = 1,000 VND.
    monkeypatch.setattr(seeds, "FX_SEED_CNY", "10")
    monkeypatch.setattr(seeds, "FX_SEED_VND", "10000")
    _ensure_preagg_migration(db_engine)
    seeds._wipe(db_engine)
    seeds._seed_fx(db_engine)
    with Session(db_engine) as session:
        shop_pk = seeds._seed_shop(session, SELLER)
        spu_pk = seeds._seed_spu(session, shop_pk, SPU)
        session.commit()
    _seed_estimate(db_engine, shop_pk, rate="0.2")
    try:
        yield {"shop_pk": shop_pk, "spu_pk": spu_pk}
    finally:
        with db_engine.begin() as connection:
            for table in ("bi_shop_daily", "bi_spu_daily", "bi_scope_daily"):
                connection.execute(
                    text(
                        f"DELETE FROM analytics.{table} WHERE shop_pk IN "
                        "(SELECT id FROM commerce.shops WHERE shop_id LIKE 'TEST_COCKPIT_BOOK%')"
                    ),
                )
        seeds._wipe(db_engine)
        seeds._del_fx(db_engine)


def _order(
    session: Session,
    book: dict[str, int],
    *,
    key="A",
    status="DELIVERED",
    at: str | None = None,
    price="500000",
    qty="2",
) -> int:
    return seeds._seed_order_line(
        session,
        shop_pk=book["shop_pk"],
        spu_pk=book["spu_pk"],
        order_id=f"TEST_COCKPIT_BOOK_ORDER_{key}",
        status=status,
        line_ext=f"TEST_COCKPIT_BOOK_LINE_{key}",
        qty=qty,
        unit_price=price,
        paid=status not in {"UNPAID", "ON_HOLD"},
        paid_iso=at or "2026-10-05T08:00:00+00:00",
        order_iso=at or "2026-10-05T08:00:00+00:00",
    )


def _ad(
    session: Session, *, product=SPU, spend="10", gmv="50", day: date = DAY
) -> None:
    seeds._seed_ad_dump(
        session,
        seller=SELLER,
        product_id=product,
        campaign_id=f"TEST_COCKPIT_BOOK_CAMPAIGN_{product}_{day}",
        spend=spend,
        orders="1",
        gmv=gmv,
        day=day.isoformat(),
    )


def _refund(
    session: Session,
    book: dict[str, int],
    order_pk: int,
    *,
    amount,
    status="RETURN_OR_REFUND_REQUEST_COMPLETE",
    key="A",
) -> None:
    line_pk = seeds._fetch_spu_line_id(session, f"TEST_COCKPIT_BOOK_ORDER_{key}")
    seeds._seed_case(
        session,
        shop_pk=book["shop_pk"],
        order_pk=order_pk,
        ext_case=f"TEST_COCKPIT_BOOK_REFUND_{key}",
        case_type="REFUND_ONLY",
        status=status,
        lines=[(line_pk, f"TEST_COCKPIT_BOOK_REFUND_LINE_{key}", "2", amount)],
        # Refund/settlement timestamps are outside the selected order day.
        updated_iso="2026-10-06T00:00:00+00:00",
    )


def _get(
    api_client,
    readonly_key: str,
    db_engine: Engine,
    book: dict[str, int],
    source: str,
    *,
    start: date = DAY,
    end: date = DAY,
) -> dict[str, Any]:
    if source == "preagg":
        result = bi_preagg.run(lambda: Session(db_engine), days=6, now=NOW)
        assert result.skipped is False
    response = api_client.get(
        "/v2/bi/cockpit",
        headers={"X-API-Key": readonly_key},
        params={
            "shop_pk": book["shop_pk"],
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data_source"] == source
    assert body["totals_source"] == source
    return body


@pytest.mark.parametrize(
    ("scenario", "net_revenue", "net_profit", "refund_rate", "roi"),
    [
        (
            "unsettled",
            "800.0000",
            "620.0000",
            "0.0000",
            ("8.0000", "1.1111", "5.0000", "0.6944"),
        ),
        (
            "partial_refund",
            "720.0000",
            "540.0000",
            "1.0000",
            ("7.2000", "1.1250", "5.0000", "0.7813"),
        ),
        (
            "pending_refund",
            "800.0000",
            "620.0000",
            "0.0000",
            ("8.0000", "1.1111", "5.0000", "0.6944"),
        ),
        (
            "settled_refund",
            "600.0000",
            "420.0000",
            "1.0000",
            ("6.0000", "1.1538", "5.0000", "0.9615"),
        ),
        (
            "zero_settlement",
            "0.0000",
            "-180.0000",
            "1.0000",
            ("-0.8000", None, "5.0000", None),
        ),
        (
            "full_refund",
            "0.0000",
            "-180.0000",
            "1.0000",
            ("-0.8000", None, "5.0000", None),
        ),
        ("no_ads", "800.0000", "720.0000", "0.0000", (None, None, None, None)),
        (
            "manual_cost",
            "800.0000",
            "650.0000",
            "0.0000",
            ("8.0000", "1.0667", "5.0000", "0.6667"),
        ),
        (
            "baseline_fee",
            "692.0000",
            "512.0000",
            "0.0000",
            ("6.9200", "1.1307", "5.0000", "0.8170"),
        ),
    ],
)
def test_fixed_settlement_refund_and_roi_results(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
    scenario,
    net_revenue,
    net_profit,
    refund_rate,
    roi,
) -> None:
    with Session(db_engine) as session:
        order_pk = _order(session, book)
        if scenario == "manual_cost":
            session.execute(
                text(
                    "INSERT INTO procurement.manual_product_costs "
                    "(spu_pk, unit_cost, currency, valid_from, note, created_by) "
                    "VALUES (:spu, 25, 'CNY', now(), 'TEST book cost', 'TEST_book')"
                ),
                {"spu": book["spu_pk"]},
            )
        if scenario == "baseline_fee":
            session.execute(
                text(
                    "DELETE FROM reporting.shop_fee_rate_estimates WHERE shop_pk = :shop"
                ),
                {"shop": book["shop_pk"]},
            )
        if scenario != "no_ads":
            _ad(session)
        if scenario in {
            "partial_refund",
            "pending_refund",
            "settled_refund",
            "zero_settlement",
            "full_refund",
        }:
            _refund(
                session,
                book,
                order_pk,
                amount="1000000"
                if scenario in {"zero_settlement", "full_refund"}
                else "100000",
                status="RETURN_OR_REFUND_REQUEST_PENDING"
                if scenario == "pending_refund"
                else "RETURN_OR_REFUND_REQUEST_COMPLETE",
            )
        if scenario in {"settled_refund", "zero_settlement"}:
            seeds._seed_settlement(
                session,
                order_pk=order_pk,
                external_id="TEST_COCKPIT_BOOK_SETTLEMENT",
                amount_vnd="0" if scenario == "zero_settlement" else "600000",
                customer_refund_vnd="-1000000"
                if scenario == "zero_settlement"
                else "-100000",
            )
        session.commit()

    body = _get(api_client, readonly_key, db_engine, book, source)
    spend = "0.0000" if scenario == "no_ads" else "100.0000"
    assert body["totals"] == {
        "gmv": "1000.0000",
        "sales": "1000.0000",
        "net_revenue": net_revenue,
        "net_profit": net_profit,
        "ad_spend": spend,
        "roi_real": roi[0],
        "order_count": 1,
        "refund_rate": refund_rate,
        "spu_count": 1,
    }
    assert body["series"] == [
        {
            "date": "2026-10-05",
            "gmv": "1000.0000",
            "order_count": 1,
            "ad_spend": spend,
            "net_profit": net_profit,
            **dict(zip(ROI_FIELDS, roi, strict=True)),
        }
    ]
    top = body["top_spus"][0]
    assert {
        key: top[key]
        for key in (
            "net_profit",
            "gmv",
            "ad_spend",
            "roi_real",
            "refund_rate",
            "order_count",
        )
    } == {
        "net_profit": net_profit,
        "gmv": "1000.0000",
        "ad_spend": spend,
        "roi_real": roi[0],
        "refund_rate": refund_rate,
        "order_count": 1,
    }


def test_cross_spu_orders_and_refunds_are_deduplicated_before_ratios(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
) -> None:
    with Session(db_engine) as session:
        other_pk = seeds._seed_spu(session, book["shop_pk"], "TEST_COCKPIT_BOOK_B")
        order_pk = _order(session, book)
        seeds._seed_extra_order_line(
            session,
            order_id="TEST_COCKPIT_BOOK_ORDER_A",
            spu_pk=other_pk,
            line_ext="TEST_COCKPIT_BOOK_LINE_B",
            qty="1",
            unit_price="500000",
        )
        _refund(session, book, order_pk, amount="100000")
        line_b = session.execute(
            text(
                "SELECT id FROM commerce.sales_order_lines WHERE external_line_id = 'TEST_COCKPIT_BOOK_LINE_B'"
            )
        ).scalar_one()
        # A second case for the SAME order must not create a second refunded order.
        seeds._seed_case(
            session,
            shop_pk=book["shop_pk"],
            order_pk=order_pk,
            ext_case="TEST_COCKPIT_BOOK_REFUND_B",
            case_type="REFUND_ONLY",
            status="RETURN_OR_REFUND_REQUEST_COMPLETE",
            lines=[(line_b, "TEST_COCKPIT_BOOK_REFUND_LINE_B", "1", "50000")],
        )
        _ad(session)
        _ad(session, product="TEST_COCKPIT_BOOK_B", spend="30", gmv="150")
        session.commit()

    body = _get(api_client, readonly_key, db_engine, book, source)
    assert body["totals"] == {
        "gmv": "1500.0000",
        "sales": "1500.0000",
        "net_revenue": "1080.0000",
        "net_profit": "560.0000",
        "ad_spend": "400.0000",
        "roi_real": "2.7000",
        "order_count": 1,
        "refund_rate": "1.0000",
        "spu_count": 2,
    }
    assert body["series"] == [
        {
            "date": "2026-10-05",
            "gmv": "1500.0000",
            "order_count": 1,
            "ad_spend": "400.0000",
            "net_profit": "560.0000",
            "roi_real": "2.7000",
            "roi_breakeven": "1.1250",
            "ad_system_actual_roi": "5.0000",
            "ad_system_breakeven_roi": "2.0833",
        }
    ]
    assert [
        (row["spu_id"], row["net_profit"], row["roi_real"], row["order_count"])
        for row in body["top_spus"]
    ] == [
        (SPU, "540.0000", "7.2000", 1),
        ("TEST_COCKPIT_BOOK_B", "20.0000", "1.2000", 1),
    ]


def test_top_ten_active_spus_do_not_limit_or_filter_the_totals(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
) -> None:
    with Session(db_engine) as session:
        for index in range(1, 13):
            spu_pk = seeds._seed_spu(
                session,
                book["shop_pk"],
                f"TEST_COCKPIT_BOOK_RANK_{index:02}",
                status="DEACTIVATE" if index == 12 else "ACTIVATE",
            )
            _order(
                session,
                {**book, "spu_pk": spu_pk},
                key=f"RANK_{index}",
                qty="1",
                price=str(index * 100000),
            )
        session.commit()

    body = _get(api_client, readonly_key, db_engine, book, source)
    assert body["totals"] == {
        "gmv": "7800.0000",
        "sales": "7800.0000",
        "net_revenue": "6240.0000",
        "net_profit": "5760.0000",
        "ad_spend": "0.0000",
        "roi_real": None,
        "order_count": 12,
        "refund_rate": "0.0000",
        "spu_count": 13,
    }
    assert [(row["spu_id"], row["net_profit"]) for row in body["top_spus"]] == [
        ("TEST_COCKPIT_BOOK_RANK_11", "840.0000"),
        ("TEST_COCKPIT_BOOK_RANK_10", "760.0000"),
        ("TEST_COCKPIT_BOOK_RANK_09", "680.0000"),
        ("TEST_COCKPIT_BOOK_RANK_08", "600.0000"),
        ("TEST_COCKPIT_BOOK_RANK_07", "520.0000"),
        ("TEST_COCKPIT_BOOK_RANK_06", "440.0000"),
        ("TEST_COCKPIT_BOOK_RANK_05", "360.0000"),
        ("TEST_COCKPIT_BOOK_RANK_04", "280.0000"),
        ("TEST_COCKPIT_BOOK_RANK_03", "200.0000"),
        ("TEST_COCKPIT_BOOK_RANK_02", "120.0000"),
    ]


def test_strict_cancelled_loss_adds_cogs_once_without_becoming_a_paid_sale(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
) -> None:
    with Session(db_engine) as session:
        _order(session, book)
        _ad(session)
        _seed_cancelled_full_loss(
            session,
            shop_pk=book["shop_pk"],
            spu_pk=book["spu_pk"],
            order_id="TEST_COCKPIT_BOOK_CANCELLED_LOSS",
            at=datetime(2026, 10, 5, 8, tzinfo=UTC),
        )
        session.commit()
    body = _get(api_client, readonly_key, db_engine, book, source)
    # Window GMV includes cancelled face value; daily/shop GMV is paid sales only.
    assert body["totals"] == {
        "gmv": "1300.0000",
        "sales": "1000.0000",
        "net_revenue": "800.0000",
        "net_profit": "580.0000",
        "ad_spend": "100.0000",
        "roi_real": "7.6000",
        "order_count": 1,
        "refund_rate": "0.0000",
        "spu_count": 1,
    }
    assert body["series"] == [
        {
            "date": "2026-10-05",
            "gmv": "1000.0000",
            "order_count": 1,
            "ad_spend": "100.0000",
            "net_profit": "580.0000",
            "roi_real": "7.6000",
            "roi_breakeven": "1.1176",
            "ad_system_actual_roi": "5.0000",
            "ad_system_breakeven_roi": "0.7353",
        }
    ]


def test_local_midnight_paid_at_fallback_and_previous_period_have_exact_results(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
) -> None:
    with Session(db_engine) as session:
        _order(
            session,
            book,
            key="BEFORE",
            at="2026-10-04T16:59:59.999999+00:00",
            qty="1",
            price="200000",
        )
        first = _order(
            session,
            book,
            key="START",
            at="2026-10-04T17:00:00+00:00",
            qty="1",
            price="100000",
        )
        fallback = _order(
            session,
            book,
            key="FALLBACK",
            at="2026-10-05T16:59:59.999999+00:00",
            qty="1",
            price="300000",
        )
        _order(
            session,
            book,
            key="AFTER",
            at="2026-10-05T17:00:00+00:00",
            qty="1",
            price="400000",
        )
        session.execute(
            text(
                "UPDATE commerce.sales_orders SET paid_at = '2026-10-06T08:00:00Z' WHERE id = :pk"
            ),
            {"pk": first},
        )
        session.execute(
            text("UPDATE commerce.sales_orders SET order_time = NULL WHERE id = :pk"),
            {"pk": fallback},
        )
        _ad(session, day=date(2026, 10, 4), spend="5")
        _ad(session)
        session.commit()
    body = _get(api_client, readonly_key, db_engine, book, source)
    assert body["totals"] == {
        "gmv": "400.0000",
        "sales": "400.0000",
        "net_revenue": "320.0000",
        "net_profit": "140.0000",
        "ad_spend": "100.0000",
        "roi_real": "3.2000",
        "order_count": 2,
        "refund_rate": "0.0000",
        "spu_count": 1,
    }
    assert body["previous"] == {
        "gmv": "200.0000",
        "order_count": 1,
        "ad_spend": "50.0000",
    }
    assert body["range"]["previous_start"] == "2026-10-04"
    assert body["range"]["previous_end"] == "2026-10-04"
    assert body["series"][0]["gmv"] == "400.0000"
    assert body["series"][0]["order_count"] == 2
    assert body["series"][0]["net_profit"] == "140.0000"


@pytest.mark.parametrize(
    "status",
    [
        "AWAITING_SHIPMENT",
        "PARTIAL_SHIPPING",
        "AWAITING_COLLECTION",
        "IN_TRANSIT",
        "DELIVERED",
        "COMPLETED",
        "UNPAID",
        "ON_HOLD",
        "CANCELLED",
    ],
)
def test_order_status_changes_sales_cost_and_order_count_together(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
    status,
) -> None:
    with Session(db_engine) as session:
        _order(session, book, status=status)
        _ad(session)
        session.commit()
    body = _get(api_client, readonly_key, db_engine, book, source)
    paid = status in {
        "AWAITING_SHIPMENT",
        "PARTIAL_SHIPPING",
        "AWAITING_COLLECTION",
        "IN_TRANSIT",
        "DELIVERED",
        "COMPLETED",
    }
    assert body["totals"] == {
        "gmv": "1000.0000" if paid or status == "CANCELLED" else "0.0000",
        "sales": "1000.0000" if paid else "0.0000",
        "net_revenue": "800.0000" if paid else "0.0000",
        "net_profit": "620.0000" if paid else "-100.0000",
        "ad_spend": "100.0000",
        "roi_real": "8.0000" if paid else "0.0000",
        "order_count": 1 if paid else 0,
        "refund_rate": "0.0000" if paid or status == "CANCELLED" else None,
        "spu_count": 1,
    }
    assert body["series"][0]["gmv"] == ("1000.0000" if paid else "0.0000")
    assert body["series"][0]["net_profit"] == ("620.0000" if paid else "-100.0000")


def test_empty_day_has_zero_amounts_but_undefined_ratios(
    api_client,
    readonly_key,
    db_engine,
    book,
    source,
) -> None:
    body = _get(api_client, readonly_key, db_engine, book, source)
    assert body["totals"] == {
        "gmv": "0.0000",
        "sales": "0.0000",
        "net_revenue": "0.0000",
        "net_profit": "0.0000",
        "ad_spend": "0.0000",
        "roi_real": None,
        "order_count": 0,
        "refund_rate": None,
        "spu_count": 1,
    }
    assert body["series"] == [
        {
            "date": "2026-10-05",
            "gmv": "0.0000",
            "order_count": 0,
            "ad_spend": "0.0000",
            "net_profit": "0.0000",
            "roi_real": None,
            "roi_breakeven": None,
            "ad_system_actual_roi": None,
            "ad_system_breakeven_roi": None,
        }
    ]
    assert body["shops"] == []
    assert body["top_spus"] == []
