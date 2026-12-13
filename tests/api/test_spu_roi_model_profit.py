"""SPU model profits and cockpit contributions on the same rollback transaction."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.analytics.test_forecast_settlement import _tx
from tests.api import test_cockpit_model_profit as book
from tests.api.test_bi_cockpit import _seed_ad, _seed_spu
from tests.api.test_outstanding_profit import _observe, _run
from tts_erp_v2.db.models import ChannelAccount, ChannelProduct, SalesOrderLine
from tts_erp_v2.db.models.profit_forecast import (
    ProfitForecastOrder,
    ProfitForecastOutcome,
)

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
# Share the real ERP session, FX rates, authorization and fixed Vietnam clock.
cockpit_read = book.read
URL = "/v2/analytics/spu-roi"
DAY = "2026-12-10"


@pytest.fixture
def roi(cockpit_read, api_client, readonly_key, db_session):
    def get(*, day: str | None = DAY, model: bool = True, **params):
        db_session.flush()
        if model:
            params["profit_basis"] = "model"
        dates = {"w_start": day, "w_end": day} if day else {}
        response = api_client.get(
            URL,
            params={**dates, **params},
            headers={"X-API-Key": readonly_key},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        if model:
            assert body["meta"]["profit_basis"] == "model"
        return body

    return get


def _extra(session: Session, shop: int, name: str) -> tuple[int, int]:
    return shop, _seed_spu(session, shop, spu_id=f"TEST_MODEL_{name}")


def _profit(row: dict, expected: str | None, status: str) -> None:
    assert row["net_profit"] == row["projected_net_profit"] == expected
    assert row["profit_status"] == status
    current = (
        Decimal(row["net_revenue"]) - Decimal(row["cogs_total"]) - Decimal(row["spend"])
    )
    assert row["current_net_profit"] == f"{current:.4f}"
    if expected is None:
        assert row["projected_net_revenue"] is row["projected_cogs_total"] is None
    else:
        assert Decimal(row["projected_net_revenue"]) == (
            Decimal(expected)
            + Decimal(row["projected_cogs_total"])
            + Decimal(row["forecast_ad_spend"])
        )


def _forecast_parts(row: dict, revenue: int, cogs: int, spend: int) -> None:
    assert row["projected_net_revenue"] == f"{revenue:.4f}"
    assert row["projected_cogs_total"] == f"{cogs:.4f}"
    assert row["forecast_ad_spend"] == f"{spend:.4f}"


def test_model_allocates_once_and_matches_shop_and_all_shop_profit(
    db_session, roi, cockpit_read
):
    a, b = (book._store(db_session, n) for n in (3, 4))
    extra = _extra(db_session, a[0], "SECOND")
    mixed = book._order(db_session, a, book.BEFORE)
    db_session.add(
        SalesOrderLine(
            order_pk=mixed.id,
            external_line_id="TEST_MODEL_SECOND_LINE",
            spu_pk=extra[1],
            quantity=Decimal(3),
            unit_price=Decimal(500000),
            currency="VND",
            synced_at=book.BEFORE,
        )
    )
    sold = book._order(db_session, b, book.BEFORE)
    # Same UTC date as the other two orders, next creation day in Vietnam.
    next_day = book._order(db_session, a, book.MIDNIGHT)
    run = _run(db_session, [a[0], b[0]], count=3)
    # A non-v14 route can still contain v14's recovery prior. Only the
    # selected model should determine the projected cost.
    book._predict(
        db_session,
        run,
        mixed,
        80,
        features={"parameters": {"recovery_probability": "0.25"}},
    )
    book._predict(db_session, run, sold, 99)
    book._predict(db_session, run, next_day, 7, processing=True)
    _observe(db_session, sold, 2)
    book._ad(db_session, a, 10, 3)
    book._ad(db_session, extra, 10, 1)
    book._ad(db_session, b, 10, 1)
    book._ad(db_session, a, 11, 1)

    single = roi(shop_pk=a[0])
    products = {item["spu_pk"]: item for item in single["items"]}
    # 80 CNY allocated 1:3 by sales, minus product ads of 21 and 7.
    _profit(products[a[1]], "-1.0000", "loss")
    _profit(products[extra[1]], "53.0000", "profit")
    _profit(single["totals"], "52.0000", "profit")
    # Snapshot cost is 40 across both products, current cost is 4 * 40.
    _forecast_parts(products[a[1]], 30, 10, 21)
    _forecast_parts(products[extra[1]], 90, 30, 7)
    _forecast_parts(single["totals"], 120, 40, 28)
    assert single["totals"]["current_net_profit"] == "88.8000"
    for entry in (products[a[1]], products[extra[1]], single["totals"]):
        book._quality(entry, covered=1)
    all_shops = roi(scope="all")
    sold_item = next(item for item in all_shops["items"] if item["spu_pk"] == b[1])
    # Confirmed contribution 40000 / 4000 - 2 supersedes 99. Ads cost 7.
    _profit(sold_item, "1.0000", "profit")
    _profit(all_shops["totals"], "53.0000", "profit")
    _forecast_parts(sold_item, 10, 2, 7)
    _forecast_parts(all_shops["totals"], 130, 42, 35)
    book._quality(all_shops["totals"], covered=2)
    comparison = cockpit_read("shop-comparison", start_date=DAY, end_date=DAY)
    by_shop = {r["shopPk"]: r["current"]["forecast"] for r in comparison["rows"]}
    for shop, result in ((a[0], single), (None, all_shops)):
        assert Decimal(result["totals"]["net_profit"]) == Decimal(by_shop[shop])
    tomorrow = roi(shop_pk=a[0], day="2026-12-11")
    _profit(tomorrow["totals"], "0.0000", "break_even")
    _forecast_parts(tomorrow["totals"], 47, 40, 7)


def test_all_history_can_end_at_vietnam_yesterday_for_model_only(db_session, roi):
    a, b = (book._store(db_session, n) for n in (3, 4))
    run = _run(db_session, [a[0], b[0]], count=2)
    book._predict(db_session, run, book._order(db_session, a, book.BEFORE), 25)
    book._predict(db_session, run, book._order(db_session, b, book.CUT - book.HOUR), -5)
    # CUT is midnight on Dec 12 in Vietnam but still Dec 11 UTC.
    book._order(db_session, a, book.CUT)
    book._ad(db_session, b, 11, 1)
    book._ad(db_session, a, 12, 2)
    history = roi(scope="all", day=None, through_yesterday=True)
    assert history["meta"]["window"]["end"] == "2026-12-11"
    _profit(history["totals"], "13.0000", "profit")
    _forecast_parts(history["totals"], 100, 80, 7)
    book._quality(history["totals"], covered=2)
    assert history["totals"]["current_net_profit"] == "51.4000"
    # Without opt-in, and with explicit dates, the Dec 12 order and spend remain.
    for params in (
        {},
        {"w_start": DAY, "through_yesterday": True},
        {"w_end": "2026-12-12", "through_yesterday": True},
        {"w_start": DAY, "w_end": "2026-12-12", "through_yesterday": True},
    ):
        result = roi(scope="all", day=None, **params)
        _profit(result["totals"], "-1.0000", "loss")
        book._quality(result["totals"], covered=2, missing=1)
        assert result["totals"]["current_net_profit"] == "66.6000"
    legacy = roi(scope="all", day=None, through_yesterday=True, model=False)
    assert legacy["totals"]["net_profit"] == "66.6000"


def test_recovered_goods_and_v14_probability_reduce_only_projected_cost(
    db_session, roi
):
    a = book._store(db_session, 3)
    b = _extra(db_session, a[0], "RECOVERED")
    pending = book._order(db_session, a, book.BEFORE)
    pending.status = "IN_TRANSIT"
    recovered = book._order(db_session, b, book.BEFORE)
    recovered.status = "CANCELLED"
    recovered.cancelled_at = book.CUT
    db_session.add(
        ProfitForecastOrder(
            run_id=_run(db_session, [a[0]], count=1),
            shop_pk=a[0],
            order_pk=pending.id,
            stage="RETURN",
            signed_age=-1,
            bucket="unbilled",
            gmv_cny=100,
            cost_cny=60,
            fx_vnd_per_cny=4000,
            expected_cny=-5,
            stress_cny=-10,
            loss_probability=Decimal("0.2"),
            selected_model="v14",
            features={"parameters": {"recovery_probability": "0.25"}},
            candidates={"v14": {"expected_cny": "-5"}},
        )
    )
    db_session.add(
        ProfitForecastOutcome(
            order_pk=recovered.id,
            shop_pk=a[0],
            observed_at=book.CUT + book.HOUR,
            status="confirmed",
            outcome="recovered",
            net_vnd=0,
            cost_cny=50,
            fx_vnd_per_cny=4000,
            evidence={"source": "TEST_RECOVERED"},
        )
    )
    result = roi(shop_pk=a[0])
    rows = {row["spu_pk"]: row for row in result["items"]}
    _forecast_parts(rows[b[1]], 0, 0, 0)
    _forecast_parts(rows[a[1]], 40, 45, 0)
    _forecast_parts(result["totals"], 40, 45, 0)
    _profit(result["totals"], "-5.0000", "loss")


def test_net_profit_sort_ranks_all_model_rows_before_paging(db_session, roi):
    a = book._store(db_session, 3)
    b, c = (_extra(db_session, a[0], name) for name in ("B", "C"))
    run = _run(db_session, [a[0]], count=3)
    # The traditional ranking puts the highest GMV first. The model reverses it.
    for store, lines, amount in ((a, 3, -17), (b, 1, 33), (c, 2, 2)):
        book._predict(
            db_session,
            run,
            book._order(db_session, store, book.BEFORE, lines=lines),
            amount,
        )
    for direction, offset, store in (("desc", 0, b), ("desc", 1, c), ("asc", 0, a)):
        page = roi(
            shop_pk=a[0], sort="net_profit", order=direction, limit=1, offset=offset
        )
        assert page["total"] == 3
        assert [r["spu_pk"] for r in page["items"]] == [store[1]]
        _profit(page["totals"], "18.0000", "profit")


def test_one_unpriced_spu_leaves_other_profit_visible_across_pages(db_session, roi):
    a = book._store(db_session, 3)
    b = _extra(db_session, a[0], "NO_MODEL")
    first = book._order(db_session, a, book.BEFORE)
    missing = book._order(db_session, b, book.BEFORE)
    book._predict(db_session, _run(db_session, [a[0]], count=1), first, 19)
    replay = _run(db_session, [a[0]], count=1, hour=2, basis="restated")
    book._predict(db_session, replay, missing, 200)
    body = roi(shop_pk=a[0])
    items = {r["spu_pk"]: r for r in body["items"]}
    _profit(items[a[1]], "19.0000", "profit")
    _profit(items[b[1]], None, "unavailable")
    _profit(body["totals"], "19.0000", "profit")
    book._quality(items[a[1]], covered=1)
    book._quality(items[b[1]], missing=1)
    book._quality(body["totals"], covered=1, missing=1)
    # Legacy fee estimate and default per-unit cost still apply without opt-in.
    legacy = roi(shop_pk=a[0], model=False)
    model_fields = {
        "forecast_quality",
        "current_net_profit",
        "projected_cogs_total",
        "forecast_ad_spend",
    }
    for row in [legacy["totals"], *legacy["items"]]:
        assert model_fields.isdisjoint(row)
    assert legacy["totals"]["net_profit"] == "58.4000"
    assert {r["net_profit"] for r in legacy["items"]} == {"29.2000"}
    # Unavailable values always sort after real amounts, even for losses.
    for direction in ("asc", "desc"):
        page = roi(shop_pk=a[0], sort="net_profit", order=direction, limit=1)
        assert page["items"][0]["spu_pk"] == a[1]
        _profit(page["totals"], "19.0000", "profit")
        book._quality(page["totals"], covered=1, missing=1)


def test_same_product_retains_priced_orders_with_one_missing_and_one_estimate(
    db_session, roi, cockpit_read
):
    store = book._store(db_session, 3)
    missing = book._order(db_session, store, book.BEFORE, lines=2)
    book._ad(db_session, store, 10, 1)
    empty = roi(shop_pk=store[0])
    for row in (empty["items"][0], empty["totals"]):
        _profit(row, None, "unavailable")
        assert row["forecast_ad_spend"] == "7.0000"
        book._quality(row, missing=1)
    run = _run(db_session, [store[0]], count=2)
    model = book._order(db_session, store, book.BEFORE)
    book._predict(db_session, run, model, 19)
    # A processing statement may estimate an unpriced order but must not
    # replace the official contribution of an order in the current batch.
    _tx(db_session, model, book.CUT, 500000, status="PROCESSING")
    sold = book._order(db_session, store, book.BEFORE)
    book._predict(db_session, run, sold, 100)
    _observe(db_session, sold, 2)
    pending = book._order(db_session, store, book.BEFORE)
    _tx(db_session, pending, book.CUT, 300000, status="PROCESSING")
    # Missing amount is not a reliable processing estimate.
    _tx(db_session, missing, book.CUT, None, status="PROCESSING")
    result = roi(shop_pk=store[0])
    comparison = cockpit_read("shop-comparison", start_date=DAY, end_date=DAY)
    # V15 19 + confirmed 8 + (300000 / 5000 - 40) - 7 ad spend.
    for row in (result["items"][0], result["totals"]):
        _profit(row, "40.0000", "profit")
        book._quality(row, covered=2, estimated=1, missing=1)
        assert row["forecast_quality"] == comparison["rows"][0]["forecast_quality"]
    assert Decimal(comparison["rows"][0]["current"]["forecast"]) == 40


def test_model_preserves_unknown_shares_and_unmatched_shop_ads(
    db_session, roi, cockpit_read
):
    store = book._store(db_session, 3)
    order = book._order(db_session, store, book.BEFORE)
    db_session.add(
        SalesOrderLine(
            order_pk=order.id,
            external_line_id="TEST_UNLINKED_LINE",
            quantity=1,
            unit_price=500000,
            currency="VND",
            synced_at=book.BEFORE,
        )
    )
    book._predict(db_session, _run(db_session, [store[0]], count=1), order, 28)
    _seed_ad(
        db_session,
        day=date.fromisoformat(DAY),
        spend="3",
        seller=db_session.get(ChannelAccount, store[0]).shop_id,
        product="TEST_UNKNOWN_PRODUCT",
    )
    result = roi(shop_pk=store[0])
    # Half of the order and all of the shop-only ads stay out of the known row.
    _profit(result["items"][0], "14.0000", "profit")
    _profit(result["totals"], "7.0000", "profit")
    _forecast_parts(result["items"][0], 34, 20, 0)
    _forecast_parts(result["totals"], 68, 40, 21)

    # A new payment supersedes the model. Both lines have known quantities,
    # so the shop contribution is 500000 / 5000 - 2 * 40, even pre-sync.
    _tx(db_session, order, book.CUT + book.HOUR, 500000)
    settled = roi(shop_pk=store[0])
    _profit(settled["items"][0], "10.0000", "profit")
    _profit(settled["totals"], "-1.0000", "loss")
    _forecast_parts(settled["totals"], 100, 80, 21)
    book._quality(settled["totals"], estimated=1)
    comparison = cockpit_read("shop-comparison", start_date=DAY, end_date=DAY)
    assert Decimal(comparison["rows"][0]["current"]["forecast"]) == -1


def test_lost_parcel_only_product_is_not_hidden_by_zero_sales(db_session, roi):
    store = book._store(db_session, 3)
    order = book._order(db_session, store, book.BEFORE)
    order.status = "CANCELLED"
    order.cancelled_at = book.CUT
    book._event(db_session, order, 38301, 100101)
    _tx(db_session, order, book.CUT, 0, refund=-500000)
    result = roi(shop_pk=store[0])
    assert [r["spu_pk"] for r in result["items"]] == [store[1]]
    for row in (result["items"][0], result["totals"]):
        _profit(row, "-40.0000", "loss")
        book._quality(row, estimated=1)  # default purchase cost


def test_zero_gmv_uses_quantity_and_filter_does_not_redistribute_profit(
    db_session, roi
):
    store = book._store(db_session, 3)
    extra = _extra(db_session, store[0], "FREE")
    order = book._order(db_session, store, book.BEFORE)
    line = db_session.scalar(
        select(SalesOrderLine).where(SalesOrderLine.order_pk == order.id)
    )
    line.unit_price = 0
    db_session.add(
        SalesOrderLine(
            order_pk=order.id,
            external_line_id="TEST_SECOND_FREE_LINE",
            spu_pk=extra[1],
            quantity=2,
            unit_price=0,
            currency="VND",
            synced_at=book.BEFORE,
        )
    )
    book._predict(db_session, _run(db_session, [store[0]], count=1), order, -12)
    result = roi(shop_pk=store[0], spu_ids="TEST_MODEL_FREE")
    assert result["total"] == 1
    _profit(result["items"][0], "-8.0000", "loss")
    _profit(result["totals"], "-12.0000", "loss")


def test_snapshot_only_product_and_advertising_only_product(db_session, roi):
    store = book._store(db_session, 3)
    advertised = _extra(db_session, store[0], "AD_ONLY")
    order = book._order(db_session, store, book.BEFORE)
    line = db_session.scalar(
        select(SalesOrderLine).where(SalesOrderLine.order_pk == order.id)
    )
    line.spu_pk = None
    line.external_product_id_snapshot = db_session.get(ChannelProduct, store[1]).spu_id
    book._predict(db_session, _run(db_session, [store[0]], count=1), order, 14)
    book._ad(db_session, advertised, 10, 2)
    result = roi(shop_pk=store[0])
    rows = {row["spu_pk"]: row for row in result["items"]}
    _profit(rows[store[1]], "14.0000", "profit")
    _profit(rows[advertised[1]], "-14.0000", "loss")
    _forecast_parts(rows[advertised[1]], 0, 0, 14)
    book._quality(rows[advertised[1]])
    _profit(result["totals"], "0.0000", "break_even")


def test_legacy_table_view_rejects_a_model_basis(api_client, readonly_key):
    response = api_client.get(
        URL,
        params={"profit_basis": "model", "view": "table", "scope": "all"},
        headers={"X-API-Key": readonly_key},
    )
    assert response.status_code == 422
