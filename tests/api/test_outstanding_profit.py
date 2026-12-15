"""Synthetic snapshots only. Append-only rows stay in the rollback fixture."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from tests._job_invocation import authorize_test_shop
from tts_erp_v2.accounts.route_pages import required_pages
from tts_erp_v2.analytics import cockpit
from tts_erp_v2.analytics.forecast_audit.review import (
    list_runs,
    order_history,
    review_run,
)
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.db.models import ChannelAccount, SalesOrder
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOrder as Order
from tts_erp_v2.db.models.profit_forecast import ProfitForecastOutcome as Outcome
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]
URL = "/v2/bi/outstanding-profit"
# Still Dec 11 in UTC, already Dec 12 in Vietnam.
CUT = datetime(2026, 12, 11, 17, tzinfo=UTC)
HOUR = timedelta(hours=1)
NOW = CUT + 5 * HOUR


@pytest.fixture
def get(api_client, readonly_key, db_session, monkeypatch):
    # The request needs to see the uncommitted facts. Keep the real app, auth,
    # shop authorization and queries, but use the fixture transaction and clock.
    monkeypatch.setitem(
        api_client.app.dependency_overrides, get_session, lambda: db_session
    )
    monkeypatch.setattr(cockpit, "consistent_read_snapshot", lambda _: nullcontext(NOW))

    def fetch(**params):
        return api_client.get(URL, params=params, headers={"X-API-Key": readonly_key})

    return fetch


def _shop(session, code, *, authorized=True):
    shop = ChannelAccount(
        platform="tiktok",
        shop_id=f"TEST_PF_{code}",
        account_name="TEST_FALLBACK",
        shop_alias=f"TEST_ALIAS_{code}",
        region="VN",
    )
    session.add(shop)
    session.flush()
    if authorized:
        authorize_test_shop(session, shop.id, shop.shop_id)
    return shop.id


def _run(
    session,
    shops,
    *,
    count=0,
    hour=1,
    basis="as_of",
    official=True,
    strategy="age_half",
):
    manifest = {"data_flags": ["production_daily"] if official else []}
    if shops is not None:
        manifest["shop_pks"] = shops
    run = Run(
        run_id=uuid4(),
        as_of_date=CUT.date(),
        cutoff_at=CUT,
        model_version="stage-eb-v15",
        strategy=strategy,
        valuation_basis=basis,
        created_at=CUT + hour * HOUR,
        cost_as_of=CUT + hour * HOUR if basis == "restated" else CUT,
        input_hash="a" * 64,
        order_count=count,
        manifest=manifest,
    )
    session.add(run)
    session.flush()
    return run.run_id


def _line(session, run_id, shop, *, stage="SIGNED", risk="0.2", v14=True):
    order = SalesOrder(
        shop_pk=shop, order_id=f"TEST_FORECAST_{uuid4()}", currency="VND"
    )
    session.add(order)
    session.flush()
    expected = Decimal("10.004" if risk else "-7.004")
    session.add(
        Order(
            run_id=run_id,
            order_pk=order.id,
            shop_pk=shop,
            stage=stage,
            signed_age=3,
            bucket="unbilled" if risk else "processing",
            gmv_cny=100,
            cost_cny=2,
            fx_vnd_per_cny=4000,
            expected_cny=expected,
            stress_cny=expected - (5 if risk else 0),
            loss_probability=Decimal(risk) if risk else None,
            selected_model="age_half",
            features={
                "claim_live": True,
                "connected": True,
                "day_age": 22 if risk else 21,
                "lines": [{"source": "shop_median" if risk else "manual"}],
            },
            candidates={
                "age_half": {"expected_cny": str(expected)},
                **({"v14": {"expected_cny": str(expected - 2)}} if v14 else {}),
            },
        )
    )
    session.flush()
    return order


def _observe(session, order, hour, status="confirmed"):
    session.add(
        Outcome(
            order_pk=order.id,
            shop_pk=order.shop_pk,
            observed_at=CUT + hour * HOUR,
            status=status,
            outcome="sale" if status == "confirmed" else None,
            net_vnd=40000,
            fx_vnd_per_cny=4000,
            cost_cny=2,
            evidence={"source": "TEST_BILL"},
        )
    )
    session.flush()


def test_role_and_validation(api_client, readonly_key):
    assert required_pages("GET", URL) == ("page:bi-cockpit",)
    assert api_client.get(URL).status_code == 401
    headers = {"X-API-Key": readonly_key}
    for params in ({"as_of_date": "bad"}, {"shop_pk": 0}, {"run_id": "bad"}):
        assert api_client.get(URL, headers=headers, params=params).status_code == 422
    empty = api_client.get(URL, headers=headers, params={"as_of_date": "2000-01-01"})
    assert empty.status_code == 200
    assert empty.json()["totals"] is None


def test_default_selection_explicit_restatement_and_legacy_scope(get, db_session):
    shop = _shop(db_session, "A")
    unauthorized = _shop(db_session, "BLOCKED", authorized=False)
    hidden = _run(db_session, [unauthorized])
    _run(db_session, [shop], strategy="other")
    restated = _run(db_session, None, count=1, basis="restated", hour=4)
    _line(db_session, restated, shop, v14=False)
    offline = _run(db_session, [shop], official=False, hour=3)
    page = get().json()
    assert page["asOfDate"] == "2026-12-11"
    assert page["timeZone"] == "Asia/Ho_Chi_Minh"
    assert page["run"] is page["totals"] is None and page["rows"] == []
    assert [r["runId"] for r in page["runs"]] == [str(restated), str(offline)]
    assert all(not r["isOfficial"] for r in page["runs"])
    assert get(shop_pk=unauthorized).status_code == 404
    assert get(run_id=hidden).status_code == 404
    assert get(run_id=restated, as_of_date="2026-12-10").status_code == 404
    assert get(as_of_date="2026-12-10").json()["runs"] == []
    explicit = get(run_id=restated).json()
    assert explicit["run"]["valuationBasis"] == "restated"
    assert explicit["run"]["cutoffExclusive"] == "2026-12-12T00:00:00+07:00"
    assert explicit["totals"]["v14ContributionCny"] is None
    first = _run(db_session, [shop])
    latest = _run(db_session, [shop], hour=2)
    page = get().json()
    assert page["run"]["runId"] == str(latest)
    assert page["run"]["isOfficial"]
    assert get(run_id=first).json()["run"]["runId"] == str(first)
    assert page["rows"][0]["outstandingOrderCount"] == 0
    assert page["totals"]["expectedContributionCny"] == "0.00"
    assert page["totals"]["confirmationRate"] is None
    assert page["totals"]["unbilledFullLossRate"] is None
    assert first in {r["run_id"] for r in list_runs(db_session, shop_pk=shop)}
    zero = review_run(db_session, first, known_at=NOW, shop_pk=shop)
    assert zero["shops"][0]["order_count"] == 0


def test_authorized_same_pool_and_rounding(get, db_session):
    a, b, c = (_shop(db_session, code) for code in "ABC")
    hidden = _shop(db_session, "HIDDEN", authorized=False)
    run = _run(db_session, [a, b, c, hidden], count=4)
    sold = _line(db_session, run, a)
    partial = _line(db_session, run, b, stage="PARTIAL", risk="0.6")
    booked = _line(db_session, run, b, stage="REFUND", risk=None)
    _line(db_session, run, hidden)
    _observe(db_session, sold, 2)
    _observe(db_session, sold, 6, "pending")  # future revision
    _observe(db_session, partial, 1)
    _observe(db_session, partial, 3, "provisional")  # reopened
    response = get()
    assert response.status_code == 200
    assert all(
        k not in response.text
        for k in (
            "manifest",
            "features",
            "candidates",
            "evidence",
            "TEST_ALIAS_HIDDEN",
            "input_hash",
        )
    )
    data = response.json()
    assert [r["shopPk"] for r in data["rows"]] == [a, b, c]
    assert data["rows"][0]["shopName"] == "TEST_ALIAS_A"
    assert data["rows"][2]["outstandingOrderCount"] == 0
    t = data["totals"]
    assert t["outstandingOrderCount"] == t["signedOutstandingOrderCount"] == 3
    assert t["unbilledOrderCount"] == t["signedUnbilledOrderCount"] == 2
    assert t["processingOrderCount"] == t["signedProcessingOrderCount"] == 1
    assert t["signedApplicationRiskOrderCount"] == 1
    assert t["ageOver21OrderCount"] == t["fallbackCostLineCount"] == 2
    assert t["unbilledFullLossRate"] == t["signedUnbilledFullLossRate"] == "0.40000000"
    assert t["expectedFullLossOrderCount"] == "0.8000"
    assert t["unbilledContributionCny"] == t["signedUnbilledContributionCny"] == "20.01"
    assert (
        t["processingContributionCny"]
        == t["signedProcessingContributionCny"]
        == "-7.00"
    )
    assert (
        t["expectedContributionCny"] == t["signedOutstandingContributionCny"] == "13.00"
    )
    assert t["stressContributionCny"] == "3.00"
    assert t["v14ContributionCny"] == "7.00"
    assert t["confirmedOrderCount"] == 1 and t["confirmationRate"] == "0.33333333"
    assert t["pendingOrderCount"] == 0
    assert t["provisionalOrderCount"] == t["missingObservationCount"] == 1
    assert data["rows"][0]["provisionalOrderCount"] == 0
    assert data["rows"][1]["matchedExpectedCny"] is None
    assert t["matchedExpectedCny"] == "10.00"
    assert t["actualContributionCny"] is t["expectedMinusActualCny"] is None
    assert t["stressMinusActualCny"] is t["v14MinusActualCny"] is None
    assert t["matchedActualCny"] == "8.00"
    assert t["matchedExpectedMinusActualCny"] == "2.00"
    assert t["matchedStressMinusActualCny"] == "-3.00"
    assert t["matchedV14MinusActualCny"] == "0.00"
    only_a = get(shop_pk=a).json()
    assert len(only_a["rows"]) == 1
    assert only_a["totals"]["actualContributionCny"] == "8.00"
    assert only_a["totals"]["expectedMinusActualCny"] == "2.00"
    _observe(db_session, partial, 4)
    _observe(db_session, booked, 5)
    final = get().json()["totals"]
    assert final["pendingOrderCount"] == final["provisionalOrderCount"] == 0
    assert final["missingObservationCount"] == 0
    assert final["matchedExpectedCny"] == final["expectedContributionCny"]
    assert final["actualContributionCny"] == "24.00"
    assert final["expectedMinusActualCny"] == "-11.00"
    assert final["stressMinusActualCny"] == "-21.00"
    assert final["v14MinusActualCny"] == "-17.00"


def test_latest_state_before_cutoff_carries_only_open_bills(get, db_session):
    shop = _shop(db_session, "HISTORY")
    run = _run(db_session, [shop], count=3)
    for status in ("pending", "provisional", "confirmed"):
        order = _line(db_session, run, shop)
        _observe(db_session, order, -2, "pending")
        _observe(db_session, order, -1, status)
        history = order_history(db_session, order.id, known_at=NOW)
        expected = status if status != "confirmed" else "missing"
        assert history["forecasts"][0]["status"] == expected
    report = review_run(db_session, run, known_at=NOW)
    assert report["totals"]["status_counts"] == {
        "pending": 1,
        "provisional": 1,
        "missing": 1,
    }
    assert report["totals"]["confirmed_count"] == 0
    totals = get().json()["totals"]
    assert totals["pendingOrderCount"] == totals["provisionalOrderCount"] == 1
    assert totals["missingObservationCount"] == 1
    assert totals["matchedExpectedCny"] is totals["matchedActualCny"] is None
