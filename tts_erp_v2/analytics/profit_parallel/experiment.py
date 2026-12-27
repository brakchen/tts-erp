"""Score frozen candidates on a common population without publishing to the BI model."""

from datetime import date, timedelta
from zoneinfo import ZoneInfo

from .engine import LABELS, evaluate

# IDs correspond to the frozen local plans. Never mix different snapshots
# under a single ID or reassign a missing first observation retrospectively.
PLAN = "53a696439160e95118b950f5ea81b81ec4bd5411d40f973dfed54a5a78291f3c"
ORIGINAL = "66ee67aa6ad8"
MONTH = "2ed32fc4d6fb"
FROZEN = "2026-12-27 14:42:05.691966+07:00"
VN = ZoneInfo("Asia/Ho_Chi_Minh")
FIRST, LAST = date(2026, 12, 27), date(2027, 1, 10)
JAN, ORDER_END, STOP = date(2027, 1, 1), date(2027, 1, 31), date(2027, 2, 10)


class IncompleteSnapshot(ValueError):
    """The daily V15/V16 pair cannot yet be sealed safely."""


def _validate(result, labels, start, end, today):
    if result["broken"]:
        raise ValueError("A sealed vector has changed")
    expected = {
        str(start + timedelta(days=i))
        for i in range((min(today, end + timedelta(days=1)) - start).days)
    }
    if set(result["days"]) != expected:
        raise ValueError("Unexpected observation window")
    for ds, item in result["days"].items():
        if item["status"] != "locked":
            # Keep retrying a missing fresh batch. Older gaps remain explicitly
            # marked by the engine and do not prevent the next day's capture.
            if ds == str(today - timedelta(days=1)):
                raise IncompleteSnapshot
            continue
        if (
            set(item["predicted"]) != set(labels)
            or set(item["changed"]) != set(labels)
            or len(item["digest"]) != 64
            or item["changed"]["v15"] != 0
            or any(not 0 <= n <= item["count"] for n in item["changed"].values())
        ):
            raise ValueError("Invalid prediction vector")
    panels = result["panels"]
    for p in panels.values():
        if (
            not 0 <= p["scored"] <= p["known"] <= p["orders"]
            or not 0 <= p["complete"] <= p["cells"] <= p["orders"]
            or list(p["models"]) != list(labels)
        ):
            raise ValueError("Invalid scoring population")
        for m in p["models"].values():
            if p["scored"]:
                if abs(m["predicted"] - p["actual"] - m["bias"]) > 1e-4:
                    raise ValueError("Unbalanced scores")
            elif m["day_mae"] is not None or m["bias"] is not None:
                raise ValueError("Premature scoring")
    if (
        sum(panels[k]["orders"] for k in ("first", "second", "third"))
        != panels["all"]["orders"]
    ):
        raise ValueError("Duplicate enrollment")


def calculate(inputs, previous):
    """All arms see the same database snapshot, clock and first-capture evidence."""
    if not __debug__ or len(LABELS) != 29:
        raise RuntimeError("Expected all 29 models and enabled invariant checks")
    rows, headers, now, evidence = inputs
    today = now.astimezone(VN).date()
    seals = {}

    def score(start, end, run_id, *, original=False, monthly=False):
        labels = dict(list(LABELS.items())[:18]) if original else LABELS
        arm = "original" if original else "all"
        old = {ds: s[arm] for ds, s in previous.items() if str(start) <= ds <= str(end)}
        if monthly:
            # January 1–10 must reuse the same 29-way prediction vectors.
            old.update({ds: s["all"] for ds, s in seals.items() if ds >= str(JAN)})
        result = evaluate(
            rows,
            headers,
            now,
            start,
            end,
            *evidence,
            old,
            monthly=monthly,
            original=original,
        )
        _validate(result, labels, start, end, today)
        result.update(
            start=str(start), end=str(end), run_id=run_id, labels=labels, freeze=FROZEN
        )
        if monthly:
            result["order_end"] = str(ORDER_END)
        for ds, g in result["days"].items():
            if g["status"] != "locked":
                continue
            day = seals.setdefault(ds, {})
            if arm in day and day[arm] != g:
                raise ValueError("Conflicting overlap")
            day[arm] = g
        return result

    original = score(FIRST, LAST, ORIGINAL, original=True)
    full = score(FIRST, LAST, PLAN[:12])
    for ds, g in original["days"].items():
        v = full["days"][ds]
        if any(g.get(k) != v.get(k) for k in ("status", "captured", "feed", "count")):
            raise ValueError("Mismatched controls")
        if g["status"] == "locked" and any(
            g[field][k] != v[field][k]
            for field in ("predicted", "changed")
            for k in original["labels"]
        ):
            raise ValueError("Control prediction changed")
    for name, p in original["panels"].items():
        other = full["panels"][name]
        if any(
            other[k] != p[k]
            for k in ("orders", "known", "scored", "complete", "actual")
        ) or any(
            other["models"][model][key] != value
            for model, m in p["models"].items()
            for key, value in m.items()
        ):
            raise ValueError("Control scores changed")
    january = score(JAN, STOP, MONTH, monthly=True)
    for ds, g in january["days"].items():
        if ds <= str(LAST) and g != full["days"][ds]:
            raise ValueError("Mismatched January overlap")
    if any(seals.get(ds) != value for ds, value in previous.items()):
        raise ValueError("Historical lock changed")
    return {"original": original, "full": full, "january": january}, seals
