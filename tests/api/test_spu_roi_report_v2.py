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
    "report_version=3&shop_pk=1",
    "report_version=2&profit_basis=model",
    "report_version=2&shop_pk=1",
    "report_version=2&profit_basis=model&shop_pk=1&through_yesterday=true",
    "report_version=2&profit_basis=model&shop_pk=1&shop_pk=2",
    "report_version=2&profit_basis=model_projection&shop_pk=1&scope=focused",
])
def test_invalid_report(api_client, readonly_key, query):
    response = api_client.get(model.URL + "?" + query, headers={"X-API-Key": readonly_key})
    assert response.status_code == 422


def test_legacy(pair, roi):
    result = roi(shop_pk=pair[0][0], scope="focused")
    assert "reportScope" not in result["meta"]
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


def test_empty_and_large(db_session, roi):
    shop, pk = model.book._store(db_session, 3)
    params = {"shop_pk": shop, "report_version": 2, "scope": "focused", "limit": 50}
    empty = roi(**params)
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
