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
