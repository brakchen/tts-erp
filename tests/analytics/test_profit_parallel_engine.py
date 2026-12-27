"""Synthetic orders for the Dec 2026 parallel profit cohorts. No database access."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from tts_erp_v2.analytics.profit_parallel import engine

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]

DAY = timedelta(days=1)
VN = ZoneInfo("Asia/Ho_Chi_Minh")
ESTIMATE = date(2026, 12, 27)
CLOSE = datetime(2026, 12, 28, tzinfo=VN)
CAPTURE = CLOSE + timedelta(hours=8, minutes=15)


def _order(k=1, *, shop="4", day=ESTIMATE, **overrides):
    cut = CLOSE + (day - ESTIMATE)
    fields = {
        "k": k,
        "shop": shop,
        "d": day,
        "cutoff": cut,
        "shadow_pub": cut + timedelta(minutes=6),
        "published": cut + timedelta(minutes=5),
        "route": "ordinary",
        "backfill": False,
        "born": day - 5 * DAY,
        "first_confirmed": None,
        "actual": None,
        "label": None,
        "fx0": 3500.0,
        "stage": "SIGNED",
        "age": 0,
        "bucket": "unbilled",
        "fixed_cost": 32.0,
        "gmv": 100.0,
        "signals": [],
        "prob": 0.1,
        "pred": 40.0,
        "v16": 30.0,
    }
    return SimpleNamespace(**(fields | overrides))


def _compare(
    rows,
    *,
    now=CAPTURE,
    day=ESTIMATE,
    old=None,
    after=None,
    feed=None,
    paid=None,
    full=None,
    issued=None,
    requests=None,
    monthly=False,
    original=False,
):
    for row in rows:
        row.n = len(rows)
    return engine.evaluate(
        rows,
        {str(day): {"batches": 1, "orders": len(rows)}},
        now,
        day,
        day,
        after or {},
        feed or [],
        paid or set(),
        full or set(),
        issued or {},
        requests or {},
        old or {},
        original=original,
        monthly=monthly,
    )


@pytest.mark.parametrize(
    ("age", "expected"),
    [(0, 43.434371), (1, 45.951118), (2, 46.824763), (3, 46.875613), (4, 46.875613)],
)
def test_signed_age_probabilities_and_original_controls(age, expected):
    # Starting from 10% loss probability, cash adjustments use the frozen
    # signed-age population. Ages >= 3 have one shared residual-risk estimate.
    rows = [_order(age=age)]
    full = _compare(rows)
    original = _compare(rows, original=True)
    assert full["panels"][f"signed{min(age, 3)}"]["orders"] == 1
    current = full["days"][str(ESTIMATE)]["predicted"]
    prior = original["days"][str(ESTIMATE)]["predicted"]
    assert len(current) == 29 and len(prior) == 18
    assert list(current)[:18] == list(prior)
    assert all(current[k] == value for k, value in prior.items())
    assert current["lg_age"] == expected
    assert current["v15"] == 40.0 and current["v16"] == 30.0
    assert full["panels"]["signed"]["risk"]["pending"]["brier"] is None
    assert _compare(rows, original=True, old=original["days"]) == original


def test_excluding_the_target_shop_changes_only_its_cross_store_reference():
    models = []
    for shop in ("4", "5"):
        data = _compare([_order(shop=shop)])
        assert data["panels"]["target" + shop]["orders"] == 1
        assert data["panels"]["peer4"]["orders"] == int(shop != "4")
        models.append(data["days"][str(ESTIMATE)]["predicted"])
    assert [m["xs_pool"] for m in models] == [33.151655, 33.151655]
    assert [m["xs_other"] for m in models] == [33.697729, 31.659091]


@pytest.mark.parametrize(
    ("stage", "code", "active", "inactive"),
    [("FAIL", 40601, "fail", "repeat"), ("REPEAT", 40801, "repeat", "fail")],
)
def test_dispatch_routes_are_separated_and_cannot_use_future_events(
    stage, code, active, inactive
):
    when = (CLOSE - timedelta(hours=2)).isoformat()
    event = {"code": f"tracking.{code}", "first_seen_at": when, "happened_at": when}
    row = _order(stage=stage, signals=[event])
    result = _compare([row])
    models = result["days"][str(ESTIMATE)]["predicted"]
    assert models[active] == models["split"] != models["v15"]
    assert models[inactive] == models["v15"]
    assert result["panels"]["exceptions"]["orders"] == 1
    event["first_seen_at"] = CLOSE.isoformat()
    with pytest.raises(ValueError, match="time leakage"):
        _compare([row])


def test_late_claim_only_affects_scoring_and_frozen_feed_does_not_shift():
    rows = [_order(), _order(2)]
    today = (ESTIMATE - date(2026, 7, 1)).days
    feed = [("4", today - d, 0, 3) for d in range(4)]
    first = _compare(rows, feed=[*feed, ("4", today + 1, 5, 100)])
    old = first["days"]
    summary = old[str(ESTIMATE)]
    assert summary["feed"] == [list(v) for v in feed]
    assert summary["changed"]["lg_delay"] == 2
    for r in rows:
        r.first_confirmed = CAPTURE + DAY
        r.label = "full_loss" if r.k == 2 else "sale"
        r.actual = -32.0 if r.k == 2 else 35.0
    later = {
        "now": CAPTURE + 2 * DAY,
        "old": old,
        "after": {("4", 1): CLOSE + DAY, ("4", 2): CLOSE + DAY},
        "requests": {("4", 1): CLOSE - DAY, ("4", 2): CLOSE},
        "full": {("4", rows[0].born)},
        "feed": [("4", today, 3, 120)],
    }
    partial = _compare(rows, paid={("4", 1)}, **later)
    assert partial["panels"]["signed"]["known"] == 1
    assert partial["panels"]["signed"]["scored"] == 0
    assert partial["panels"]["signed"]["models"]["v15"]["bias"] is None
    paid = {("4", 1), ("4", 2)}
    settled = _compare(rows, paid=paid, **later)
    assert old == partial["days"] == settled["days"]
    risk = settled["panels"]["signed"]["risk"]
    assert risk["scored"] == 2
    assert risk["pending"]["positives"] == 1
    assert risk["loss"]["v15"]["brier"] == pytest.approx((0.01 + 0.81) / 2)
    later["requests"] = {}
    revised = _compare(rows, paid=paid, **later)
    assert revised["days"] == old
    assert revised["panels"]["signed"]["risk"]["pending"]["positives"] == 0


def test_day_mae_and_cumulative_bias_use_different_denominators():
    # Dec 21 and Dec 22 belong to the same calendar week and month.
    rows = [_order(1, born=ESTIMATE - 6 * DAY), _order(2)]
    old = _compare(rows)["days"]
    rows[0].actual, rows[1].actual = 25.0, 50.0
    settled = _compare(
        rows,
        old=old,
        now=CAPTURE + DAY,
        paid={("4", r.k) for r in rows},
        full={("4", r.born) for r in rows},
    )
    panel = settled["panels"]["all"]
    v = panel["models"]["v15"]
    assert v["bias"] == 5.0
    assert v["day_mae"] == 12.5
    assert v["month_mae"] == v["week_mae"] == 5.0
    assert panel["periods"]["week"]["2026-12-21"]["dates"] == 2
    for model in ("bl_even", "bl_month", "bl_guard"):
        assert panel["models"][model]["changed_scored"] == 2
        assert panel["models"][model]["month_mae"] == pytest.approx(
            abs(panel["models"][model]["bias"])
        )


def test_first_capture_excludes_closed_orders_and_keeps_actual_capture_time():
    rows = [_order(1, first_confirmed=CAPTURE), _order(2), _order(3)]
    later = CAPTURE + DAY
    result = _compare(rows, now=later, issued={("4", 2): later})
    day = result["days"][str(ESTIMATE)]
    assert day["captured"] == later.isoformat()
    assert day["excluded"] == {"closed": 2} and day["count"] == 1
    assert any("延迟入组" in msg for msg in result["alerts"])


def test_same_total_swap_and_missing_pair_block_scores_until_recovered():
    rows = [_order(1, pred=20.0), _order(2, pred=60.0)]
    saved = _compare(rows)
    old = saved["days"]
    rows[0].pred, rows[1].pred = 60.0, 20.0
    broken = _compare(rows, old=old)
    assert broken["broken"] and not broken["panels"]
    assert broken["days"][str(ESTIMATE)]["status"] == "drift"
    rows[0].pred, rows[1].pred = 20.0, 60.0
    rows[0].backfill = True
    unpaired = _compare(rows, old=old)
    assert unpaired["broken"] and unpaired["days"][str(ESTIMATE)]["status"] == "no_pair"
    rows[0].backfill = False
    assert _compare(list(reversed(rows)), old=old) == saved


def test_january_order_filter_follows_the_shared_daily_seal():
    day = date(2027, 1, 6)
    rows = [_order(1, day=day), _order(2, day=day, born=date(2026, 12, 31))]
    args = {"day": day, "now": CAPTURE + (day - ESTIMATE)}
    common = _compare(rows, **args)
    monthly = _compare(rows, monthly=True, old=common["days"], **args)
    assert monthly["days"] == common["days"]
    assert common["panels"]["all"]["orders"] == 2
    assert monthly["panels"]["all"]["orders"] == 1
    assert monthly["panels"]["first"]["orders"] == 1
