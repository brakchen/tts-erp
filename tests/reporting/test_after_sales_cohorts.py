"""Local calculations only. Run python -B test_reference.py inside this directory."""

import unittest
from datetime import date

from tts_erp_v2.reporting.after_sales_cohorts import compare, summarize, windows


def fact(o, p=None, hits=(), q=1, shop=101, period="current"):
    return dict(
        shop_pk=shop,
        order_pk=o,
        spu_pk=p,
        spu_id="TEST_" + str(p) if p else None,
        period=period,
        units=q,
        **{r: r in hits for r in ("wrong", "fit", "description")},
    )


class Reference(unittest.TestCase):
    def test_boundary(self):
        w = windows(date(2026, 11, 30), 7, date(2026, 12, 14))
        self.assertEqual(
            [w[k] for k in ("signedFrom", "baselineFrom", "baselineTo")],
            ["2026-11-24", "2026-10-27", "2026-11-23"],
        )
        with self.assertRaises(ValueError):
            windows(date(2026, 12, 1), 7, date(2026, 12, 14))

    def test_scope_and_union(self):
        rows = [
            fact(1, hits=["wrong", "fit", "description"], q=3),
            fact(1, 7, ["fit", "wrong"], 2),
            fact(1, 8, ["description"]),
            fact(2, q=2),
            fact(2, 7, q=2),
        ]
        a, s, x, y = summarize(rows, [101])
        self.assertEqual(
            a["current"],
            {
                "orders": 2,
                "units": 5,
                "wrong": 1,
                "fit": 1,
                "size": 1,
                "description": 1,
                "either": 1,
            },
        )
        self.assertEqual(x["metrics"]["size"]["shares"]["units"], 0.8)
        self.assertEqual(x["metrics"]["size"]["shares"]["problemMinusUnitsPp"], 20)
        self.assertEqual(s["metrics"]["size"]["rate"], 0.5)
        self.assertEqual(y["metrics"]["description"]["rate"], 1)
        self.assertEqual(y["metrics"]["size"]["rate"], 0)

    def test_alert_gates(self):
        def pair(n, m, a, b, k="size"):
            return compare(dict(orders=n, **{k: m}), dict(orders=a, **{k: b}), None, k)

        self.assertEqual(pair(0, 0, 100, 1)["rate"], None)
        self.assertEqual(pair(49, 10, 100, 1)["signal"], "LOW_SAMPLE")
        self.assertEqual(pair(50, 4, 99, 2)["signal"], "LOW_BASE")
        self.assertEqual(pair(50, 3, 100, 0)["signal"], "ZERO_BASE")
        self.assertIsNone(pair(50, 3, 100, 0)["multiple"])
        self.assertEqual(pair(150, 3, 100, 1)["signal"], "REVIEW")
        self.assertEqual(pair(150, 3, 100, 1, "either")["signal"], "CHECK_PARTS")
        self.assertEqual(pair(151, 3, 100, 1)["signal"], "NORMAL")
        self.assertEqual(pair(200, 2, 1000, 1)["signal"], "NORMAL")
        self.assertEqual(pair(600, 3, 1000, 1)["signal"], "NORMAL")

    def test_data_defects(self):
        x = summarize([fact(1, q=None), fact(1, 71)], [101])[-1]["metrics"]["size"]
        self.assertIsNone(x["shares"]["units"])
        self.assertIsNone(x["shares"]["problem"])
        self.assertIsNone(x["shares"]["problemMinusUnitsPp"])
        self.assertEqual(x["shares"]["orders"], 1)
        for rows, shops in [
            ([fact(1), fact(1)], [101]),
            ([fact(1, shop=102)], [101]),
            ([], []),
        ]:
            with self.assertRaises(ValueError):
                summarize(rows, shops)

    def test_baseline_only(self):
        g = summarize(
            [fact(1, period="baseline"), fact(1, 71, period="baseline")], [101, 102]
        )
        self.assertEqual(g[-1]["metrics"]["size"]["signal"], "NO_DELIVERIES")
        self.assertIsNone(g[-1]["metrics"]["size"]["rate"])
        self.assertEqual(g[-1]["metrics"]["size"]["baselineRate"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)


def test_comparison_fixture():
    rows = [
        fact(i, hits=["description"] if i < 6 else [], q=1 if i else 49)
        for i in range(218)
    ]
    rows.extend(
        fact(i + 300, hits=["description"] if i < 3 else [], period="baseline")
        for i in range(240)
    )
    rows.extend(
        fact(i, 71, hits=["description"] if i < 3 else [], q=6 if i == 0 else 1)
        for i in list(range(3)) + list(range(6, 32))
    )
    _, shop, product = summarize(rows, [101])
    m = shop["metrics"]["description"]
    assert (
        m["signal"] == "REVIEW"
        and round(m["deltaPp"], 2) == 1.5
        and round(m["multiple"], 2) == 2.2
    )
    p = product["metrics"]["description"]
    assert p["signal"] == "LOW_SAMPLE" and p["shares"]["problem"] == 0.5
    assert round(p["shares"]["problemMinusUnitsPp"], 2) == 37.22


def test_monitor_dedup_and_windows():
    from datetime import datetime, timedelta

    from tts_erp_v2.reporting.after_sales_monitor import VN, groups

    now = datetime.now(VN)
    day = now.date()

    def row(i, o, p, ago=0):
        return {
            "pk": i,
            "ord": o,
            "valid": True,
            "reason": "fit",
            "shop": 1,
            "spu": p,
            "spu_id": str(p),
            "day": day - timedelta(days=ago),
            "ts": now,
        }

    rows = [row(i, 1, p) for i in range(4) for p in [1, 2]]
    result = groups(rows, day - timedelta(days=29), day)
    assert len(result) == 3 and all(
        x["cases"] == 4 and x["orders"] == 1 and not x["rules"] for x in result
    )
    rows.extend([row(4, 2, 1, 1), row(5, 3, 1, 1), row(6, 4, 1, 9)])
    x = next(g for g in groups(rows, day - timedelta(days=29), day) if g["spuPk"] == 1)
    assert x["peak2in7"] == 3 and set(x["rules"]) == {
        "BURST",
        "FREQUENT",
        "RECURRING",
        "CONCENTRATED",
    }


def test_signed_baseline_and_product_shares():
    rows = [fact(i, hits=["wrong","fit","description"] if i == 0 else
                 ["description"] if i == 1 else []) for i in range(10)]
    rows += [fact(i+10, hits=["wrong"] if i == 0 else [], period="baseline")
             for i in range(20)]
    total = summarize(rows, [101])[0]
    assert total["current"]["size"] == 1
    assert total["current"]["description"] == total["current"]["either"] == 2
    metric = total["metrics"]["size"]
    assert (metric["rate"], metric["baselineRate"], metric["deltaPp"], metric["multiple"]) == (
        0.1, 0.05, 5, 2
    )
    rows = [fact(i, hits=["wrong"] if i < 10 else [], q=2 if i < 20 else 1)
            for i in range(100)]
    rows += [fact(i, 7, hits=["wrong"] if i < 4 else [], q=2 if i < 10 else 1)
             for i in range(20)]
    shares = summarize(rows, [101])[-1]["metrics"]["size"]["shares"]
    assert shares == {"problem": 0.4, "units": 0.25, "orders": 0.2,
                      "problemMinusUnitsPp": 15, "problemMinusOrdersPp": 20}


def test_source_health_boundaries():
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from tts_erp_v2.reporting.after_sales_monitor import source_health

    now = datetime(2026, 1, 1, tzinfo=UTC)
    ms = int(now.timestamp()*1000)
    rows = [SimpleNamespace(key=k, ms=ms, audit=None, started=None, status=None,
                            rows_failed=0, interrupted=False, updating=True)
            for k in ("orders", "after_sales", "logistics")]
    for row in rows:
        for invalid in (None, 0, ms+1):
            row.ms = invalid
            assert source_health(101, rows, now)["missingSources"] == [row.key]
        row.ms = ms-1800000
        assert source_health(101, rows, now)["state"] == "READY"
        row.ms -= 1000
        assert source_health(101, rows, now)["state"] == "STALE"
        row.ms = ms-100
        row.status, row.started = "failed", ms-50
        assert source_health(101, rows, now)["failedSources"] == [row.key]
        row.ms = ms
        assert source_health(101, rows, now)["state"] == "READY"
        row.interrupted = True
        assert source_health(101, rows, now)["state"] == "STALE"
        row.interrupted = False


def test_shop_options_only_offer_ready_shops(monkeypatch):
    from tts_erp_v2.api.v2 import after_sales_analysis as api

    names = {1: "TEST_A", 2: "TEST_B", 3: "TEST_C"}
    health = [{"shopPk": i, "state": state}
              for i, state in enumerate(["READY", "STALE", "MISSING"], 1)]
    monkeypatch.setattr(api, "context", lambda db: (names, {"coverage": {"shops": health}}))
    assert api.shops(None) == names
    assert api.shops(None, True) == {"shops": names, "readyShopPks": [1]}
