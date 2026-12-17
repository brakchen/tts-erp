from __future__ import annotations

import pytest

from tests.api import test_spu_roi_model_profit as model

pytestmark = model.pytestmark
roi = model.roi
cockpit_read = model.cockpit_read


@pytest.fixture
def pair(db_session):
    a = model.book._store(db_session, 4)
    b = model._extra(db_session, a[0], "second")
    c = model._extra(db_session, a[0], "outside")
    idle = model._extra(db_session, a[0], "idle")
    model._focus(db_session, a, b, idle)
    return a, b, c, idle


@pytest.mark.parametrize("query", [
    # report_version 只剩 Literal["2"] 校验：非法版本仍是 422，缺省不再回退旧契约。
    "report_version=3&shop_pk=1",
    "profit_basis=model&shop_pk=1&focus=only",
    "profit_basis=model&scope=all&focus=only&stage=rows&batch=1234567890123456",
    "profit_basis=model",
    "shop_pk=1",
    "scope=all",
    "profit_basis=model&shop_pk=1&through_yesterday=true",
    "profit_basis=model&shop_pk=1&shop_pk=2",
    "profit_basis=model_projection&shop_pk=1",
    "profit_basis=model&shop_pk=1&view=table",
    "profit_basis=model&scope=all&spu_ids=1",
    "profit_basis=model&scope=focused",
])
def test_invalid_report(api_client, readonly_key, query):
    response = api_client.get(model.URL + "?" + query, headers={"X-API-Key": readonly_key})
    assert response.status_code == 422


def test_missing_report_version_uses_fixed_v2_report(pair, roi):
    # 2026-12-18 固定 V2 契约（#14）：不带 report_version 也走新版报告结构。
    result = roi(shop_pk=pair[0][0], scope="focused")
    assert result["meta"]["reportScope"]["version"] == 2
    assert result["meta"]["reportScope"]["kind"] == "focused"
    assert result["total"] == 3


def test_scope(pair, roi, db_session):
    a, b, c, _idle = pair
    for product in (a, b, c):
        model.book._order(db_session, product, model.book.BEFORE)
    params = {"shop_pk": a[0], "report_version": 2}
    shop = roi(**params)
    assert shop["totals"]["total_orders"] == 3
    params.update(scope="focused")
    focus = roi(**params)
    assert focus["totals"]["total_orders"] == 2
    assert focus["meta"]["reportScope"]["idleCount"] == 1
    assert focus["total"] == 3
    assert all(row["isFocused"] for row in focus["items"])
    assert focus["totals"]["returnRefundRate"] == "0.0000"
    for filters in ({"q": "no_hit"}, {"offset": 50}, {"delisted_only": True},
                    {"ad_delivery": "active"}, {"sort": "current_net_profit", "limit": 1}):
        assert roi(**params, **filters)["totals"] == focus["totals"]


def test_all_shops_focus(pair, roi, db_session):
    a, b, outside, idle = pair
    other = model.book._store(db_session, 5)
    blocked = model._shop(db_session, "TEST_FOCUS_BLOCKED", authorized=False)
    model._focus(db_session, other, model._extra(db_session, blocked, "hidden"))
    for product in (a, b, outside, other):
        model.book._order(db_session, product, model.book.BEFORE)
    params = {"scope": "all", "report_version": 2}
    assert roi(**params)["meta"]["reportScope"]["focusedCount"] is None
    for extra in ({}, {"stage": "forecast", "batch": "TEST_ALL_FOCUS_1234"}):
        result = roi(**params, focus="include", **extra)
        assert result["meta"]["reportScope"]["focusedCount"] == 4
        assert result["totals"]["total_orders"] == 4
        assert {int(row["spu_pk"]): row["isFocused"] for row in result["items"]} == {
            a[1]: True, b[1]: True, outside[1]: False, other[1]: True,
        }
    result = roi(**params, focus="only")
    assert result["meta"]["reportScope"] == {
        "version": 2, "kind": "focused", "shopPk": None, "baseCount": 4,
        "focusedCount": 4, "idleCount": 1, "emptyFocus": False,
    }
    assert {(int(r["shopPk"]), int(r["spu_pk"])) for r in result["items"]} == {a, b, idle, other}
    assert all(row["isFocused"] for row in result["items"])
    assert result["totals"]["total_orders"] == 3
    filtered = roi(**params, focus="only", q="TEST_NO_MATCH")
    assert filtered["items"] == [] and filtered["totals"] == result["totals"]


def test_empty_and_large(db_session, roi, monkeypatch):
    from tts_erp_v2.analytics.spu_profitability import _context

    shop, pk = model.book._store(db_session, 3)
    params = {"shop_pk": shop, "report_version": 2, "scope": "focused", "limit": 50}
    with monkeypatch.context() as guard:
        guard.setattr(_context, "_resolve_fx_basis", lambda _: pytest.fail("empty scope needs no FX"))
        empty = roi(**params)
        cross = roi(report_version=2, scope="all", focus="only")
        assert cross["meta"]["reportScope"]["shopPk"] is None
        assert cross["meta"]["reportScope"]["emptyFocus"] and cross["totals"] == {}
    assert empty["meta"]["reportScope"]["emptyFocus"] and empty["totals"] == {}
    model._focus(db_session, (shop, pk), *(model._extra(db_session, shop, str(i)) for i in range(500)))
    result = roi(**params)
    assert len(result["items"]) == 50
    assert result["meta"]["reportScope"]["idleCount"] == result["total"] == 501
    assert result["totals"]["returnRefundRate"] is None


def test_risk_counts(pair, db_session, roi):
    from tests.api.test_spu_roi_api import _seed_case, _seed_tracking_event_overseas

    a, b, c, _ = pair
    orders = [model.book._order(db_session, a, model.book.BEFORE) for _ in range(38)]
    for order in orders[-4:]:
        order.status = "CANCELLED"
    for index, product in [(0, b), (2, c)]:
        db_session.add(model.SalesOrderLine(
            order_pk=orders[index].id, external_line_id=f"TEST_MIX_{index}",
            spu_pk=product[1], quantity=1, unit_price=500000,
            currency="VND", synced_at=model.book.BEFORE,
        ))
    db_session.flush()
    _seed_tracking_event_overseas(db_session, order_pk=orders[0].id, action_code=80101)
    line = model.SalesOrderLine
    for i, index in enumerate([0, 0, 1, 2, 3]):
        pk = db_session.scalar(model.select(line.id).where(
            line.order_pk == orders[index].id, line.spu_pk == (c if index == 2 else a)[1]
        ))
        _seed_case(
            db_session, shop_pk=a[0], order_pk=orders[index].id, ext_case=f"TEST_CASE_{i}",
            status="RETURN_OR_REFUND_REQUEST_COMPLETE" if index != 3 else "PENDING",
            case_type="REFUND_ONLY" if index == 1 else "RETURN_AND_REFUND",
            lines=[(pk, f"TEST_CL_{i}", "1", "100")], updated_iso="2026-12-13T00:00:00Z",
        )
    result = roi(shop_pk=a[0], report_version=2, scope="focused")
    total = result["totals"]
    assert total["total_orders"] == 38 and total["effective_order_count"] == 32
    assert total["refund_rate"] == "0.0526"
    assert total["returnRefundRate"] == total["strict_full_loss_rate"] == "0.0263"
    assert total["cancel_rate"] == "0.1053"
    assert sum(row["total_orders"] for row in result["items"]) == 39


def test_mixed_model(pair, db_session, roi):
    a, b, c, _ = pair
    order = model.book._order(db_session, a, model.book.BEFORE)
    for i, (pk, qty) in enumerate([(a[1], 2), (b[1], 2), (c[1], 4), (None, 1)]):
        db_session.add(model.SalesOrderLine(
            order_pk=order.id, external_line_id=f"TEST_LINE_{i}",
            spu_pk=pk, quantity=qty, unit_price=500000,
            currency="VND", synced_at=model.book.BEFORE,
        ))
    model.book._predict(db_session, model._run(db_session, [a[0]]), order, 120, cost=60)
    for product, dollars in [(a, 1), (b, 1), (c, 3)]:
        model.book._ad(db_session, product, 10, dollars)
    model._seed_ad(db_session, day=model.date.fromisoformat(model.DAY), spend="1",
                   seller=db_session.get(model.ChannelAccount, a[0]).shop_id, product="TEST_UNLINKED")
    shop = roi(shop_pk=a[0], report_version=2)["totals"]
    assert shop["net_profit"] == "78.0000"
    total = roi(shop_pk=a[0], report_version=2, scope="focused")["totals"]
    assert total["forecast_quality"]["total_count"] == 1
    assert total["net_profit"] == "46.0000"
    model._forecast_parts(total, 90, 30, 14)


def test_exact_allocation_and_missing():
    from decimal import Decimal

    from tts_erp_v2.analytics.spu_profitability._model_profit import (
        ForecastTotal,
        Valuation,
        _record_order,
    )

    order = {"product_pks": [1, 2, 3, None], "amounts": [3, 2, 4, 1], "quantities": [3, 2, 4, 1]}
    value = Valuation(Decimal(120), False, Decimal(60))
    for keys, spend, expected in [(None, 42, 78), (frozenset({1}), 10, 26),
                                  (frozenset({1, 2}), 15, 45)]:
        total = ForecastTotal()
        _record_order(total, order, value, keys)
        assert total.profit(Decimal(spend)) == expected and total.covered == 1
    assert total.projected_net_revenue == 90 and total.projected_cogs_total == 30
    order["amounts"] = [0] * 4
    total = ForecastTotal()
    _record_order(total, order, Valuation(None), frozenset({4}))
    assert total.profit(Decimal(17)) == -17 and total.missing == 0
    _record_order(total, order, Valuation(Decimal(120)), frozenset({1, 2}))
    assert total.contribution == 60 and total.projected_net_revenue is None
    order["quantities"] = [0] * 4
    _record_order(total, order, value, frozenset({1, 2}))
    assert total.missing == 1 and total.profit(Decimal(15)) == 45
    missing = ForecastTotal()
    _record_order(missing, order, value, frozenset({1}))
    assert missing.profit(Decimal(0)) is None


def test_independent_current_and_projected_sort(pair, db_session, roi):
    a, b, *_ = pair
    run = model._run(db_session, [a[0]], count=2)
    for product, spend, prediction in [(a, 1, 10), (b, 2, 60)]:
        order = model.book._order(db_session, product, model.book.BEFORE)
        model.book._predict(db_session, run, order, prediction)
        model.book._ad(db_session, product, 10, spend)
    params = {"shop_pk": a[0], "report_version": 2, "order": "desc"}
    shop = roi(**params)
    current = roi(**params, scope="focused", sort="current_net_profit")
    predicted = roi(**params, scope="focused", sort="net_profit")
    assert len(shop["items"]) == 2
    assert int(current["items"][0]["spu_pk"]) == a[1]
    assert int(predicted["items"][0]["spu_pk"]) == b[1]
    assert current["totals"] == predicted["totals"]
    for row in shop["items"]:
        same = next(item for item in current["items"] if item["spu_pk"] == row["spu_pk"])
        for key in ("current_net_profit", "net_profit", "roi_real", "spend", "refund_rate"):
            assert row[key] == same[key]


def test_shop_stages_match_v2_and_do_not_leak_into_focus(pair, db_session, roi):
    a, b, c, _idle = pair
    run = model._run(db_session, [a[0]], count=3)
    for item, spend, predicted in [(a, 1, 20), (b, 2, 50), (c, 3, 80)]:
        order = model.book._order(db_session, item, model.book.BEFORE)
        model.book._predict(db_session, run, order, predicted)
        model.book._ad(db_session, item, 10, spend)
    params = {"shop_pk": a[0], "report_version": 2, "order": "desc"}
    batch = f"TEST_v2_report_batch_{a[0]}"
    for index, sort in enumerate(("current_net_profit", "net_profit", "refund_rate")):
        full = roi(**params, sort=sort)
        staged = roi(**params, sort=sort, stage="rows" if index else "forecast", batch=batch)
        assert staged["totals"] == full["totals"]
        assert staged["meta"]["reportScope"] == full["meta"]["reportScope"]
        for left, right in zip(staged["items"], full["items"], strict=True):
            for key in ("spu_pk", "isFocused", "hasActivity", "current_net_profit", "net_profit",
                        "refund_rate", "refund_rate_alert", "strict_full_loss_rate", "spend"):
                assert left[key] == right[key]
    assert roi(**params, scope="focused")["totals"]["total_orders"] == 2
