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
from tests.api.test_outstanding_profit import _observe, _run, _shop
from tts_erp_v2.db.models import ChannelAccount, ChannelProduct, SalesOrderLine
from tts_erp_v2.db.models.profit_forecast import (
    ProfitForecastOrder,
    ProfitForecastOutcome,
)
from tts_erp_v2.db.models.reporting import FocusedSpu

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
            params.setdefault("profit_basis", "model")
        dates = {"w_start": day, "w_end": day} if day else {}
        response = api_client.get(
            URL,
            params={**dates, **params},
            headers={"X-API-Key": readonly_key},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        if "profit_basis" in params:
            assert body["meta"]["profit_basis"] == params["profit_basis"]
        return body

    return get


def _extra(session: Session, shop: int, name: str) -> tuple[int, int]:
    return shop, _seed_spu(session, shop, spu_id=f"TEST_MODEL_{name}")


def _focus(session: Session, *products: tuple[int, int]) -> None:
    for shop, pk in products:
        session.add(
            FocusedSpu(shop_pk=shop, spu_id=session.get(ChannelProduct, pk).spu_id)
        )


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


def test_today_intraday_shared_by_all_three_pages(db_session, roi, cockpit_read):
    from uuid import uuid4

    from tts_erp_v2.db.models.plugin import AdSyncRun
    from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun

    store = book._store(db_session, 4)
    _focus(db_session, store)
    today = (book.NOW + 7 * book.HOUR).date().isoformat()
    fresh = book._order(db_session, store, book.CUT + book.HOUR)
    _run(db_session, [store[0]])
    assert roi(shop_pk=store[0], day=today)["meta"]["sources"]["basis"] == "daily"
    key = uuid4()
    at = book.NOW - book.HOUR
    db_session.add(
        ProfitForecastRun(
            run_id=key,
            as_of_date=(book.NOW + 7 * book.HOUR).date(),
            cutoff_at=at,
            cost_as_of=at,
            created_at=at,
            model_version="stage-eb-v15",
            strategy="age_half",
            valuation_basis="as_of",
            order_count=1,
            input_hash="b" * 64,
            manifest={"data_flags": ["production_intraday"], "shop_pks": [store[0]]},
        )
    )
    db_session.flush()
    book._predict(db_session, key, fresh, 33)
    book._ad(db_session, store, 12, 1)
    regular = roi(shop_pk=store[0], day=today)
    focused = roi(
        shop_pk=store[0], day=today, scope="focused", profit_basis="model_projection"
    )
    for page in (regular, focused):
        assert page["meta"]["sources"]["basis"] == "intraday"
        assert page["meta"]["sources"]["ads"]["missing"] == 1
        assert page["totals"]["projected_net_profit"] == "26.0000"
        book._quality(page["totals"], covered=1)
    dashboard = cockpit_read(
        "cockpit",
        shop_pk=store[0],
        start_date=today,
        end_date=today,
        profit_basis="shop_comparison",
    )
    assert dashboard["sources"] == regular["meta"]["sources"]
    assert Decimal(dashboard["series"][0]["forecast_profit"]) == 26
    book._quality(dashboard, covered=1)
    for age, expected in [(2, 1), (1, 0)]:
        observed = book.NOW - book.HOUR * age
        db_session.add(
            AdSyncRun(
                snapshot_id=f"TEST_HOURLY_{age}",
                seller_id=db_session.get(ChannelAccount, store[0]).shop_id,
                advertiser_id="TEST_ADS",
                day=(book.NOW + 7 * book.HOUR).date(),
                endpoint="/oec_ads/shopping/v1/oec/stat/post_product_list",
                observed_at=observed,
                started_observed_at=observed,
                completed_at=observed,
                listed_campaign_count=0,
                selected_campaign_ids=[],
            )
        )
        ads = roi(shop_pk=store[0], day=today)["meta"]["sources"]["ads"]
        assert ads["missing"] == 0 and ads["stale"] == expected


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
    batch = f"TEST_report_scope_{a[0]}"
    staged = roi(shop_pk=a[0], stage="forecast", batch=batch)
    assert staged["totals"] == single["totals"]
    for row, original in zip(staged["items"], single["items"], strict=True):
        assert row == {key: original[key] for key in row}
    for sort in ("net_profit", "roi_real", "effective_order_count", "purchasePriceMean"):
        for direction in ("asc", "desc"):
            params = {"shop_pk": a[0], "sort": sort, "order": direction, "offset": 1, "limit": 1}
            expected = roi(**params)
            page = roi(**params, stage="rows", batch=batch)
            assert page["total"] == expected["total"]
            assert [r["spu_pk"] for r in page["items"]] == [r["spu_pk"] for r in expected["items"]]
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


def test_focused_projection_replaces_only_final_profit_and_keeps_current_ranking(
    db_session, roi
):
    a, outside = (book._store(db_session, n) for n in (3, 4))
    b, hidden = (_extra(db_session, a[0], name) for name in ("SOLD", "OTHER"))
    mixed = book._order(db_session, a, book.BEFORE, lines=2)
    db_session.add(
        SalesOrderLine(
            order_pk=mixed.id,
            external_line_id="TEST_UNFOCUSED_SHARE",
            spu_pk=hidden[1],
            quantity=2,
            unit_price=500000,
            currency="VND",
            synced_at=book.BEFORE,
        )
    )
    sold = book._order(db_session, b, book.BEFORE)
    run = _run(db_session, [a[0], outside[0]], count=3)
    book._predict(db_session, run, mixed, -20)
    book._predict(db_session, run, sold, 99)
    _observe(db_session, sold, 2)
    book._predict(db_session, run, book._order(db_session, outside, book.BEFORE), 999)
    book._ad(db_session, a, 10, 1)
    book._ad(db_session, hidden, 10, 2)
    _seed_ad(
        db_session,
        day=date.fromisoformat(DAY),
        spend="1",
        seller=db_session.get(ChannelAccount, a[0]).shop_id,
        product="TEST_UNLINKED_FOCUS_AD",
    )
    _focus(db_session, outside)
    params = {
        "scope": "focused",
        "shop_pk": a[0],
        "sort": "net_profit",
        "order": "desc",
    }
    projection = {**params, "profit_basis": "model_projection"}
    empty = roi(**projection)
    assert empty["total"] == 0 and empty["items"] == []
    # Whole shop even with no members. Confirmed 8 replaces 99, and the
    # unmatched ad is charged once, along with both products' spend.
    assert empty["totals"]["projected_net_profit"] == "-40.0000"
    book._quality(empty["totals"], covered=2)

    _focus(db_session, a, b)
    legacy = roi(**params, model=False, projection_lookback_days=90)
    focused = roi(**projection, projection_lookback_days=90)
    standard = roi(shop_pk=a[0])
    sample = focused["meta"]["projection"]
    assert "V15" in sample["note"]
    assert sample == {**legacy["meta"]["projection"], "note": sample["note"]}
    # 2026-12-13 统计投影下线（逻辑保留待恢复）：meta.projection 为 offline 桩，不再有 lookback_days。
    assert sample["status"] == "offline"
    assert "lookback_days" not in sample
    assert [row["spu_pk"] for row in focused["items"]] == [a[1], b[1]]
    first, second = focused["items"]
    assert first["net_profit"] == "51.4000" and first["profit_status"] == "profit"
    # A gets half of the -20 order and pays 7 in advertising. Sorting by
    # projected profit instead of current profit would reverse these rows.
    assert first["projected_net_profit"] == "-17.0000"
    assert second["projected_net_profit"] == "8.0000"
    model_rows = {row["spu_pk"]: row for row in standard["items"]}
    for old, actual in zip(
        [legacy["totals"], *legacy["items"]],
        [focused["totals"], *focused["items"]],
        strict=True,
    ):
        source = model_rows[old["spu_pk"]] if "spu_pk" in old else standard["totals"]
        assert actual == {
            **old,
            "projected_net_profit": source["projected_net_profit"],
            "forecast_quality": source["forecast_quality"],
        }
    for filters in ({"q": "TEST_MODEL_SOLD"}, {"limit": 1, "offset": 1}):
        page = roi(**projection, **filters)
        # 2026-12-13 统计投影下线（逻辑保留待恢复）：offline 桩无 lookback_days。
        assert page["meta"]["projection"]["status"] == "offline"
        assert [row["spu_pk"] for row in page["items"]] == [b[1]]
        assert page["items"][0]["projected_net_profit"] == "8.0000"
        assert page["totals"]["projected_net_profit"] == "-40.0000"
        book._quality(page["totals"], covered=2)


def test_focused_history_matches_standard_and_explicit_vietnam_cutoff(db_session, roi):
    store = book._store(db_session, 3)
    _focus(db_session, store)
    run = _run(db_session, [store[0]], count=1)
    book._predict(
        db_session, run, book._order(db_session, store, book.CUT - book.HOUR), 25
    )
    # Both orders are on Dec 11 UTC, but the second is Dec 12 in Vietnam.
    book._order(db_session, store, book.CUT)
    book._ad(db_session, store, 11, 1)
    book._ad(db_session, store, 12, 2)
    params = {
        "shop_pk": store[0],
        "scope": "focused",
        "day": None,
        "profit_basis": "model_projection",
    }
    history = roi(**params, through_yesterday=True)
    explicit = roi(**params, w_end="2026-12-11")
    standard = roi(shop_pk=store[0], day=None, through_yesterday=True)
    assert history["meta"]["window"] == standard["meta"]["window"]
    assert history["meta"]["window"]["start"] is None
    assert history["meta"]["window"]["end"] == "2026-12-11"
    assert history["totals"] == explicit["totals"]
    assert history["items"] == explicit["items"]
    for focused, regular in (
        (history["totals"], standard["totals"]),
        (history["items"][0], standard["items"][0]),
    ):
        assert focused["spend"] == "7.0000"
        assert focused["net_profit"] == regular["current_net_profit"]
        assert focused["projected_net_profit"] == regular["net_profit"] == "18.0000"
        book._quality(focused, covered=1)

    # Explicit dates take precedence, including one-sided ranges.
    for bounds in (
        {"w_start": DAY},
        {"w_end": "2026-12-12"},
        {"w_start": DAY, "w_end": "2026-12-12"},
    ):
        result = roi(**params, through_yesterday=True, **bounds)
        assert result["meta"]["window"]["end"] == bounds.get("w_end")
        assert result["totals"]["spend"] == "21.0000"
        book._quality(result["totals"], covered=1, missing=1)


def test_focused_projection_preserves_today_and_does_not_fill_missing_model(
    db_session, roi
):
    store = book._store(db_session, 3)
    _focus(db_session, store)
    today = book._order(db_session, store, book.CUT)
    # The legacy formula sees the component. A failed statement is not
    # verified income and no official prediction covers this order.
    _tx(db_session, today, book.CUT + book.HOUR, 350000, status="FAILED")
    params = {"scope": "focused", "shop_pk": store[0], "day": None}
    legacy = roi(**params, model=False)
    focused = roi(**params, profit_basis="model_projection")
    for old, actual in zip(
        [legacy["totals"], legacy["items"][0]],
        [focused["totals"], focused["items"][0]],
        strict=True,
    ):
        # 2026-12-13 统计投影下线（逻辑保留待恢复）：legacy basis 的行级/汇总投影字段全部置 None，
        # V15 模型投影的 today 语义仍由 actual 侧断言保留。
        assert actual["net_profit"] == "30.0000"
        assert old["projected_net_profit"] is None
        assert actual["projected_net_revenue"] is None
        assert old["projected_net_revenue"] is None
        assert actual["profit_status"] == "profit"
        assert actual["projected_net_profit"] is None
        book._quality(actual, missing=1)


def test_focused_projection_requires_authorized_shop_and_overview(
    db_session, cockpit_read, api_client, readonly_key
):
    shop, _ = book._store(db_session, 3)
    blocked = _shop(db_session, "TEST_FOCUS_BLOCKED", authorized=False)
    headers = {"X-API-Key": readonly_key}
    params = {"profit_basis": "model_projection"}
    for invalid in (
        {"shop_pk": shop},
        {"scope": "all"},
        {"scope": "focused"},
        {"scope": "focused", "shop_pk": shop, "view": "table"},
    ):
        response = api_client.get(URL, params={**params, **invalid}, headers=headers)
        assert response.status_code == 422
    params.update(scope="focused", shop_pk=blocked)
    assert api_client.get(URL, params=params, headers=headers).status_code == 404
    assert api_client.get(URL, params=params).status_code == 401


@pytest.mark.parametrize("version", [None, 2])
def test_report_filters_and_pages_share_a_single_valuation(db_session, roi, monkeypatch, version):
    from tts_erp_v2.analytics.spu_profitability import _model_profit

    store = book._store(db_session, 5)
    idle = _extra(db_session, store[0], "IDLE")
    order = book._order(db_session, store, book.BEFORE)
    book._predict(db_session, _run(db_session, [store[0]], count=1), order, 19)
    original = _model_profit.order_amounts
    calls = []
    previews = []

    def count(*args, **kw):
        calls.append(kw["shop_pk"])
        # The current view is available before the first order valuation.
        previews.append(roi(**params, stage="current"))
        assert not roi(**params, stage="current", sort="net_profit")["items"]
        return original(*args, **kw)

    monkeypatch.setattr(_model_profit, "order_amounts", count)
    params = {"shop_pk": store[0], "batch": f"TEST_shared_report_{store[0]}"}
    if version:
        params["report_version"] = version
    full = roi(**params, stage="forecast")
    assert full["total"] == 1
    assert previews[0]["meta"]["forecast_pending"] is True
    assert previews[0]["items"][0]["net_profit"] is None
    if version:
        assert previews[0]["meta"]["reportScope"] == full["meta"]["reportScope"]
        assert previews[0]["meta"]["window"] == full["meta"]["window"]
        assert previews[0]["items"][0]["current_net_profit"] == full["items"][0]["current_net_profit"]
    assert previews[0]["items"][0]["spu_pk"] == full["items"][0]["spu_pk"]
    assert previews[0]["totals"]["current_net_profit"] == full["totals"]["current_net_profit"]
    assert full["meta"]["forecast_pending"] is False
    assert roi(**params, stage="rows", offset=1)["items"] == []
    assert roi(**params, stage="rows", ad_delivery="active")["items"] == []
    selected = roi(**params, stage="rows", spu_ids="TEST_MODEL_IDLE")
    assert [r["spu_pk"] for r in selected["items"]] == [idle[1]]
    assert selected["totals"] == full["totals"]
    if version:
        filters = {"spu_ids": "TEST_MODEL_IDLE", "ad_delivery": "active"}
        filtered = roi(**params, stage="rows", **filters)
        assert filtered["items"] == []
        assert filtered["meta"]["reportScope"]["baseCount"] == selected["meta"]["reportScope"]["baseCount"] == 2
        assert filtered["totals"] == full["totals"]
    assert calls == [store[0]]
