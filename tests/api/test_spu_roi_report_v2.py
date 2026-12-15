from __future__ import annotations

import pytest

from tests.api import test_spu_roi_model_profit as model

roi = model.roi
cockpit_read = model.cockpit_read
pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


@pytest.mark.parametrize(
    "query",
    [
        "report_version=3",
        "report_version=2",
        "report_version=2&profit_basis=model",
        "report_version=2&profit_basis=model&shop_pk=1&through_yesterday=true",
        "report_version=2&profit_basis=model&shop_pk=1&shop_pk=2",
        "report_version=2&profit_basis=model_projection&shop_pk=1&scope=focused",
    ],
)
def test_invalid_report(api_client, readonly_key, query):
    response = api_client.get(
        f"/v2/analytics/spu-roi?{query}",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 422


def test_legacy_smoke(api_client, readonly_key, pair, db_session):
    db_session.flush()
    response = api_client.get(
        "/v2/analytics/spu-roi?limit=1",
        headers={"Authorization": f"Bearer {readonly_key}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body["total"], int)
    assert isinstance(body["totals"], dict)
    assert isinstance(body["meta"], dict) and "reportScope" not in body["meta"]
    assert len(body["items"]) == 1
    assert {"spu_pk", "spu_id", "title"} <= body["items"][0].keys()


@pytest.fixture
def pair(db_session, roi):
    a = model.book._store(db_session, 3)
    b = model._extra(db_session, a[0], "OTHER")
    idle = model._extra(db_session, a[0], "IDLE")
    model._focus(db_session, a, idle)
    for product in (a, b):
        model.book._order(db_session, product, model.book.BEFORE, lines=2)
    return a[0]


def test_version_boundary(pair, roi):
    old = roi(shop_pk=pair, scope="focused")
    assert "reportScope" not in old["meta"]
    assert old["totals"]["total_orders"] == 2
    for params in ({}, {"scope": "focused"}):
        result = roi(shop_pk=pair, report_version=2, **params)
        assert result["meta"]["profit_basis"] == "model"
        assert result["total"] == 2


def test_scope_and_detail(pair, roi):
    params = {"shop_pk": pair, "report_version": 2}
    shop = roi(**params)
    assert shop["meta"]["reportScope"]["focusedCount"] == 2
    assert shop["totals"]["total_orders"] == 2
    params["scope"] = "focused"
    focus = roi(**params, sort="current_net_profit")
    assert focus["meta"]["reportScope"] == {
        "version": 2,
        "kind": "focused",
        "shopPk": str(pair),
        "focusedCount": 2,
        "baseCount": 2,
        "idleCount": 1,
        "emptyFocus": False,
    }
    assert focus["totals"]["total_orders"] == 1
    assert all(row["isFocused"] for row in focus["items"])
    assert sorted(row["hasActivity"] for row in focus["items"]) == [False, True]
    for filters in (
        {"q": "OTHER"},
        {"delisted_only": True},
        {"offset": 3},
        {"ad_delivery": "active"},
    ):
        result = roi(**params, **filters)
        assert result["items"] == []
        assert result["totals"] == focus["totals"]
    multi = roi(scope="all", report_version=2)
    assert multi["meta"]["reportScope"]["focusedCount"] is None
    assert all(row["isFocused"] is None for row in multi["items"])


def test_empty_focus(db_session, roi):
    shop, _ = model.book._store(db_session, 3)
    result = roi(shop_pk=shop, report_version=2, scope="focused")
    assert result["meta"]["reportScope"]["emptyFocus"]
    assert result["totals"] == {}
    assert result["items"] == []


def test_return_counts(db_session, roi):
    from tests.api.test_spu_roi_api import _seed_case

    a = model.book._store(db_session, 3)
    b = model._extra(db_session, a[0], "OTHER")
    model._focus(db_session, a)
    for index, product in enumerate((a, b, a)):
        order = model.book._order(db_session, product, model.book.BEFORE)
        line = db_session.scalar(
            model.select(model.SalesOrderLine).filter_by(order_pk=order.id)
        )
        for n in range(2):
            _seed_case(
                db_session,
                shop_pk=a[0],
                order_pk=order.id,
                ext_case=f"TEST_CASE_{index}_{n}",
                case_type="REFUND_ONLY" if index == 2 else "RETURN_AND_REFUND",
                status="RETURN_OR_REFUND_REQUEST_COMPLETE",
                lines=[(line.id, line.external_line_id, "1", "2000")],
            )
    totals = roi(shop_pk=a[0], report_version=2, scope="focused")["totals"]
    assert totals["total_orders"] == totals["refund_order_count"] == 2
    assert totals["returnRefundOrderCount"] == 1
    assert totals["returnRefundRate"] == "0.5000"
    assert totals["refund_rate"] == "1.0000"


def test_large_idle_list_is_shop_local(db_session, roi):
    first = model.book._store(db_session, 3)
    second = model.book._store(db_session, 4)
    other = model._extra(db_session, second[0], "0")
    model.book._order(db_session, other, model.book.BEFORE)
    for i in range(501):
        name = f"TEST_MODEL_{i}"
        model._seed_spu(db_session, first[0], spu_id=name)
        db_session.add(model.FocusedSpu(shop_pk=first[0], spu_id=name))
    result = roi(shop_pk=first[0], scope="focused", report_version=2, limit=50)
    assert result["total"] == result["meta"]["reportScope"]["idleCount"] == 501
    assert len(result["items"]) == 50
    assert result["totals"]["total_orders"] == 0
    assert result["totals"]["returnRefundRate"] is None
    assert roi(shop_pk=second[0], scope="focused", report_version=2)["totals"] == {}


def test_risk_denominators():
    from tts_erp_v2.analytics.spu_profitability._formula_v10 import (
        calculate_order_metrics,
        order_rate,
    )

    metrics = calculate_order_metrics(
        order_count=34,
        cancelled_orders=4,
        domestic_cancelled_orders=4,
        refund_order_count=2,
        strict_full_loss_order_count=1,
    )
    assert metrics.total_orders == 38
    assert metrics.effective_order_count == 32
    assert f"{metrics.refund_rate:.4f}" == "0.0526"
    assert f"{metrics.cancel_rate:.4f}" == "0.1053"
    assert metrics.strict_full_loss_rate == order_rate(1, 38)
    assert f"{metrics.strict_full_loss_rate:.4f}" == "0.0263"


def test_only_other_line_returned(db_session, roi):
    from tests.api.test_spu_roi_api import _seed_case

    a = model.book._store(db_session, 3)
    b = model._extra(db_session, a[0], "OTHER")
    model._focus(db_session, a)
    order = model.book._order(db_session, a, model.book.BEFORE)
    other = model.SalesOrderLine(
        order_pk=order.id,
        external_line_id="TEST_OTHER_LINE",
        spu_pk=b[1],
        quantity=1,
        unit_price=500000,
        currency="VND",
        synced_at=model.book.BEFORE,
    )
    db_session.add(other)
    db_session.flush()
    _seed_case(
        db_session,
        shop_pk=a[0],
        order_pk=order.id,
        ext_case="TEST_OTHER_CASE",
        case_type="RETURN_AND_REFUND",
        status="RETURN_OR_REFUND_REQUEST_COMPLETE",
        lines=[(other.id, other.external_line_id, "1", "2000")],
        updated_iso="2026-12-13T00:00:00+00:00",
    )
    for params, expected in (({}, 1), ({"scope": "focused"}, 0)):
        totals = roi(shop_pk=a[0], report_version=2, **params)["totals"]
        assert totals["total_orders"] == 1
        assert (
            totals["returnRefundOrderCount"] == totals["refund_order_count"] == expected
        )


def test_mixed_allocation(db_session, roi):
    a = model.book._store(db_session, 3)
    b, c = [model._extra(db_session, a[0], x) for x in ("B", "C")]
    model._focus(db_session, a, b)
    order = model.book._order(db_session, a, model.book.BEFORE, lines=3)
    for i, (pk, qty) in enumerate(((b[1], 2), (c[1], 4), (None, 1))):
        db_session.add(
            model.SalesOrderLine(
                order_pk=order.id,
                external_line_id=f"TEST_MIX_{i}",
                spu_pk=pk,
                quantity=qty,
                unit_price=500000,
                currency="VND",
                synced_at=model.book.BEFORE,
            )
        )
    model.book._predict(
        db_session, model._run(db_session, [a[0]], count=1), order, 120, cost=60
    )
    for product, dollars in ((a, 2), (b, 1), (c, 3)):
        model.book._ad(db_session, product, 10, dollars)
    model._seed_ad(
        db_session,
        day=model.date.fromisoformat(model.DAY),
        spend="1",
        seller=db_session.get(model.ChannelAccount, a[0]).shop_id,
        product="TEST_UNKNOWN_PRODUCT",
    )
    shop = roi(shop_pk=a[0], report_version=2)
    assert shop["totals"]["net_profit"] == "71.0000"
    focus = roi(shop_pk=a[0], report_version=2, scope="focused")
    totals = focus["totals"]
    assert totals["net_profit"] == "39.0000"
    model._forecast_parts(totals, 90, 30, 21)
    model.book._quality(totals, covered=1)
    assert totals["total_orders"] == 1
    assert totals["spend"] == totals["forecast_ad_spend"]
    assert {r["net_profit"] for r in focus["items"]} == {"22.0000", "17.0000"}


def test_ad_only_and_unrelated_missing(db_session, roi):
    a = model.book._store(db_session, 3)
    b = model._extra(db_session, a[0], "B")
    model._focus(db_session, a)
    model.book._order(db_session, b, model.book.BEFORE)
    model.book._ad(db_session, a, 10, 2)
    params = {"shop_pk": a[0], "scope": "focused", "report_version": 2}
    totals = roi(**params)["totals"]
    assert totals["net_profit"] == "-14.0000"
    model.book._quality(totals)
    model.book._order(db_session, a, model.book.BEFORE)
    totals = roi(**params)["totals"]
    assert totals["net_profit"] is None
    model.book._quality(totals, missing=1)


@pytest.mark.parametrize(
    ("quantities", "expected"),
    [
        ([3, 2, 4, 1], {1: 36, 2: 24, 3: 48, None: 12}),
        ([0, 0, 0, 0], {1: None, 2: None, 3: None, None: None}),
    ],
)
def test_fallback_weights(quantities, expected):
    from decimal import Decimal

    from tts_erp_v2.analytics.spu_profitability._model_profit import _allocate

    order = {
        "product_pks": [1, 2, 3, None],
        "amounts": [0] * 4,
        "quantities": quantities,
    }
    assert _allocate(order, Decimal(120)) == expected


def test_exact_allocation_and_coverage(monkeypatch):
    from decimal import Decimal
    from unittest.mock import Mock

    from tts_erp_v2.analytics.spu_profitability import _model_profit as engine

    session = Mock()
    session.execute.return_value = [(1, "TEST_SHOP")]
    orders = [
        {
            "id": 1,
            "status": "DELIVERED",
            "product_pks": [1, 2, 3, None],
            "amounts": [3, 2, 4, 1],
            "quantities": [1] * 4,
        }
    ]
    values = {1: engine.Valuation(Decimal(120), False, Decimal(60))}
    monkeypatch.setattr(engine, "read_orders", lambda *args, **kw: orders)
    monkeypatch.setattr(engine, "order_amounts", lambda *args, **kw: values)
    monkeypatch.setattr(engine, "ad_days", lambda *args, **kw: [{"spend": Decimal(42)}])

    def read(**scope):
        _, total, spend = engine.read_model_profit(
            session,
            shop_pk=1,
            catalog=[{"shop_pk": 1, "spu_pk": pk} for pk in (1, 2, 3)],
            start=None,
            end=None,
            now=model.book.NOW,
            usd_cny=Decimal(1),
            vnd_per_cny=Decimal(4000),
            **scope,
        )
        return total, total.profit(spend)

    assert read()[1] == 78
    assert read(focus_pks=frozenset(), focus_spend=Decimal(0))[1] == 0
    assert read(focus_pks=frozenset({1}), focus_spend=Decimal(10))[1] == 26
    scope = {"focus_pks": frozenset({1, 2}), "focus_spend": Decimal(15)}
    total, profit = read(**scope)
    assert (profit, total.projected_net_revenue, total.projected_cogs_total) == (
        45,
        90,
        30,
    )
    assert total.covered == 1
    orders.append({**orders[0], "id": 2})
    values[2] = engine.Valuation(None)
    values[1] = engine.Valuation(Decimal(120))
    total, profit = read(**scope)
    assert profit == 45 and total.missing == 1
    assert total.projected_net_revenue is total.projected_cogs_total is None
