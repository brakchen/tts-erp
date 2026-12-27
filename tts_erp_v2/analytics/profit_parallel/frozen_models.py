"""Forecast-time features and the fixed 29-way model comparison.

All amounts returned to the caller are CNY. Keep arithmetic order and
six-decimal rounding stable: sealed forecasts are checked on every run.
"""

import math
from collections import Counter
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .frozen_weights import (
    BL_WEIGHTS,
    DISPATCH,
    LAG,
    OVERSEAS,
    RATES,
    REMAINING_RISK,
    SIGNED_CASH_SHIFT,
    SIGNED_RISK,
    SPEED,
    SUPPORT,
    XS_BANK,
)

FORWARD_KEYS = (
    "last",
    "mature42",
    "m42_last",
    "prior_joint",
    "prior14",
    "prior28",
    "gate",
    "support",
    "speed",
    "rate_main",
)
LAG_KEYS = ("lg_delay", "lg_local", "lg_age", "lg_age_local", "lg_mix", "lg_mix_half")


def derive(r):
    first = {}
    for record in r.signals or []:
        code = record["code"]
        if not code.startswith("tracking."):
            continue
        k = int(code.split(".")[1])
        if k not in (30201, 38301, 40601, 40801, 41001, 41101, 41801, 41901):
            continue
        t = datetime.fromisoformat(record["first_seen_at"])
        h = datetime.fromisoformat(record["happened_at"])
        if not h <= t < r.cutoff:
            raise ValueError("time leakage")
        first[k] = min(first.get(k, t), t)
    signs = {
        "FAIL": {40601, 41001},
        "REPEAT": {40801, 41101, 41801, 41901},
        "OVER": {38301},
    }
    event = min(
        (v for k, v in first.items() if k in signs.get(r.stage, ())), default=None
    )
    if (r.stage in signs and event is None) or (r.stage == "DOM" and not first):
        return None

    def elapsed(t):
        return (
            min(
                3,
                max(0, (r.d - t.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()).days),
            )
            if t
            else 0
        )

    return [
        r.stage,
        elapsed(event),
        elapsed(max(first.values(), default=None)),
        int(bool(set(first) & signs["FAIL"])),
    ]


def dispatch_delta(stage, elapsed, gmv):
    """Compare a pooled estimate with route-specific cash, costs and elapsed risk."""
    n, loss, sales, fees, x, y = DISPATCH[""]
    p = loss / n
    rate = y / x
    fee = fees / loss
    n, loss, sales, fees, x, y = DISPATCH.get(stage, [0.0] * 6)
    route_p = (loss + p * 20.0) / (n + 20.0) if n > 0 else p
    route_rate = (
        ((sales * y / x if x else 0) + rate * 12.0) / (sales + 12.0)
        if sales > 0
        else rate
    )
    route_fee = (fees + fee * 12.0) / (loss + 12.0) if loss > 0 else fee
    n, loss, *_ = DISPATCH.get(f"{stage},lag,{int(elapsed > 0)}", [0.0] * 6)
    lag_p = (loss + route_p * 20.0) / (n + 20.0) if n > 0 else route_p
    return (
        (1 - lag_p) * (route_rate * gmv)
        + lag_p * route_fee
        - (1 - p) * (rate * gmv)
        - p * fee
    )


def signed_terms(age, lag, seen, gmv, fx, cost, base):
    n, loss, total, loss_gross, net, loss_net = SIGNED_RISK["all"]
    p = loss / n
    rate = (net - loss_net) / (total - loss_gross)
    good = rate * gmv
    bad = loss_net / loss

    def smooth(key, prior, weight):
        count, failures, *_ = SIGNED_RISK.get(key, [0.0, 0.0])
        return (failures + weight * prior) / (count + weight) if count else prior

    anchor = smooth("imported", p, 5.0) if seen else p
    flag = int(seen)
    group = smooth((flag,), anchor, 20.0)
    before = smooth((flag, "d", age), group, 30.0)
    delay = smooth((flag, "s", min(3, lag)), group, 30.0)
    risk = (before + delay) / 2
    centered = base + (risk - p) * (bad - good) / fx
    repriced = ((1 - risk) * good + risk * bad) / fx - cost
    denom = bad - gmv * (net - loss_net) / (total - loss_gross)
    cash_risk = max(0.0, min(1.0, p + (centered - base) * fx / denom)) if denom else p
    adjusted = centered + (1 - cash_risk) * (SIGNED_CASH_SHIFT * gmv / fx)
    return (base + repriced + adjusted - centered) / 2, rate, bad


def overseas_terms(lag):
    n, loss, fees, _, gross, net = OVERSEAS["stage"]
    p, rate, bad = loss / n, net / gross, fees / loss
    n, loss, fees, sales, gross, net = OVERSEAS.get(
        "lag" + str(min(3, int(lag))), [0.0] * 6
    )
    return (
        (loss + 20 * p) / (n + 20),
        ((sales * net / gross if gross > 0 else 0) + 12 * rate) / (sales + 12),
        (fees + 12 * bad) / (loss + 12),
    )


def quality(feed, shop, cut, window):
    counts = Counter()
    fast = late = 0
    for store, day, lag, count in feed:
        if shop != store or not cut - window <= day < cut:
            continue
        if lag < 0:
            raise ValueError("Invalid return request lag")
        counts[day] += count
        fast += count * int(lag == 0)
        late += count * int(lag > 1)
    n = sum(counts.values())
    reliable = (
        n >= 8
        and len(counts) >= 3
        and cut - max(counts) <= 4
        and max(counts.values()) <= 0.5 * n
        and late <= 0.25 * n
    )
    return fast / (n + 8) if reliable else 0.0


def forward_predict(r, ev, seen, feed):
    """Signed and overseas variants for day 5–10. Other rows retain V15."""
    base = float(r.pred)
    age = (r.d - r.born).days
    shop = str(r.shop)
    if (
        r.bucket != "unbilled"
        or not 5 <= age <= 10
        or shop not in tuple("345678")
        or r.stage not in ("SIGNED", "OVER")
        or (r.stage == "OVER" and not ev)
    ):
        return dict.fromkeys(FORWARD_KEYS, base)
    fx = float(r.fx0)
    gm = float(r.gmv * r.fx0)
    cost = float(r.fixed_cost)
    if fx <= 0 or gm <= 0:
        return dict.fromkeys(FORWARD_KEYS, base)
    if r.stage == "SIGNED":
        lag = int(r.age)
        if lag < 0 or lag > age:
            return dict.fromkeys(FORWARD_KEYS, base)
        prev, rate, bad = signed_terms(age, lag, seen, gm, fx, cost, base)
        p = float(r.prob)
        tag = ("S", int(seen))
    else:
        lag = int(ev[1])
        if lag < 0 or ev[0] != "OVER":
            return dict.fromkeys(FORWARD_KEYS, base)
        p, rate, bad = overseas_terms(lag)
        prev = ((1 - p) * rate * gm + p * bad) / fx - cost
        tag = ("O", min(3, lag))

    slope, fixed, deltas = SPEED[tag, shop]
    unit = (fixed - slope * gm) / fx
    delta = (base + deltas["mature42"] * unit) - base
    unseen = r.stage == "SIGNED" and not seen
    n = SUPPORT[shop]
    support = 0.75 * n / (n + 10) * p * (rate * gm - bad) / fx if unseen else 0.0

    def gate(window):
        if not unseen:
            return base
        cut = (r.d - date(2026, 7, 1)).days + 1
        shift = (REMAINING_RISK[min(3, lag)] - p) * ((bad - rate * gm) / fx)
        return base + shift * quality(feed, shop, cut, window)

    def combined(estimate):
        diff = estimate - base
        return prev + (0.5 * diff if abs(diff) > 1e-9 else delta)

    m = RATES[r.stage]
    gate21 = gate(21)
    return {
        "last": prev,
        "mature42": base + delta,
        "m42_last": prev + delta,
        "prior_joint": combined(gate21),
        "prior14": combined(gate(14)),
        "prior28": combined(gate(28)),
        "gate": gate21,
        "support": base + support,
        "speed": base + deltas["speed"] * unit,
        "rate_main": base + (1 - p) * gm / fx * m["diff"] * m["weight"]
        if m["z"] >= 2
        else base,
    }


def lag_prob(bank, r, seen, feed):
    a = (r.d - r.born).days
    if (
        r.bucket != "unbilled"
        or r.stage != "SIGNED"
        or seen
        or not 5 <= a <= 10
        or r.age is None
        or not 0 <= r.age <= a
        or float(r.gmv) <= 0
        or float(r.fx0) <= 0
        or r.prob is None
    ):
        return {}, None
    shop = str(r.shop)
    age = min(3, int(r.age))
    p = float(r.prob)
    if not 0 <= p <= 1:
        raise ValueError("Invalid baseline probability")
    # A delay is observed only after an arrival; the last 28 days are an arrival window.
    today = (r.d - date(2026, 7, 1)).days
    pooled = {}
    local = {}
    for s, d, lag, n in feed:
        if not today - 28 < d <= today:
            continue
        pooled[lag] = pooled.get(lag, 0) + n
        if str(s) == shop:
            local[lag] = local.get(lag, 0) + n
    n = sum(local.values())
    m = sum(pooled.values())

    def late(e, localize):
        # Estimated probability of not yet knowing a request submitted e days earlier.
        tail = sum(v for k, v in pooled.items() if k > e)
        parent = (tail + 0.5) / (m + 1.0)
        if not localize:
            return parent
        return (sum(v for k, v in local.items() if k > e) + 8.0 * parent) / (n + 8.0)

    def cell(s, k):
        return bank["cells"].get(
            (s, k), {"n": 0, "bad": 0, "reg": 0, "regbad": 0, "arrival": {}}
        )

    def partition(s, k, loc):
        c = cell(s, k)
        none = float(c["n"])
        bad = float(c["bad"])
        pending = 0.0
        sent = 0
        for elapsed, (count, loss) in sorted(c["arrival"].items()):
            q = late(elapsed, loc)
            none -= count * (1 - q)
            bad -= loss * (1 - q)
            pending += count * q
            sent += count
        return none, bad, pending, sent

    def delay(k, loc):
        n0, l0, h0, rep = partition("*", k, loc)
        prob = (l0 + 40 * p) / (n0 + 40)
        hidden = h0 / n0 if n0 else 0.0
        if loc:
            nt, lt, ht, _ = partition(shop, k, True)
            prob = (lt + 80 * prob) / (nt + 80)
            hidden = (ht + 80 * hidden) / (nt + 80)
        # Avoid changing the reference if no mature arrival history was available.
        weight = rep / (rep + 15.0) * (n / (n + 6.0) if loc else m / (m + 18.0))
        return p + weight * (prob - p), hidden

    def observed(k, loc):
        v = cell("*", k)
        parent = (v["regbad"] + 40 * p) / (v["reg"] + 40)
        if loc:
            u = cell(shop, k)
            return (u["regbad"] + 60 * parent) / (u["reg"] + 60)
        return parent

    pooled_p = delay(-1, False)[0]
    store_p = delay(-1, True)[0]
    empirical = observed(age, False)
    within = observed(age, True)
    per_age, latent = delay(age, True)
    mix = (per_age + within) / 2.0
    return {
        "lg_delay": pooled_p,
        "lg_local": store_p,
        "lg_age": empirical,
        "lg_age_local": within,
        "lg_mix": mix,
        "lg_mix_half": (mix + p) / 2.0,
    }, latent


def lag_values(bank, r, risks):
    base = float(r.pred)
    out = dict.fromkeys(LAG_KEYS, base)
    if risks:
        delta = bank["loss"] / float(r.fx0) - bank["normal"] * float(r.gmv)
        for k, p in risks.items():
            out[k] = base + (p - float(r.prob)) * delta
    return out


def balance_predict(r, v):
    b = float(v["v15"])
    diff = float(v["prior_joint"]) - b
    if (
        r.bucket != "unbilled"
        or not 5 <= (r.d - r.born).days <= 10
        or r.stage not in ("SIGNED", "OVER")
    ):
        diff = 0.0
    return {
        k: b + diff * (up if diff > 0 else down) for k, (up, down) in BL_WEIGHTS.items()
    }


def xs_params(r, ev, seen, bank):
    a = (r.d - r.born).days
    if not 5 <= a <= 10 or r.bucket != "unbilled":
        return None
    if r.stage == "SIGNED":
        t = ("S", int(seen))
    elif r.stage == "OVER" and ev:
        t = ("O", min(3, int(ev[1])))
    else:
        return None
    lhs = bank["all"].get(t)
    rhs = bank[r.shop].get(t)
    return (lhs, rhs) if lhs and rhs else None


def xs_predict(r, ev, seen):
    base = float(r.pred)
    pair = xs_params(r, ev, seen, XS_BANK)
    if pair is None:
        return {"xs_pool": base, "xs_other": base}

    def val(x):
        p, ratio, bad = x
        return ((1 - p) * ratio * float(r.gmv * r.fx0) + p * bad) / float(
            r.fx0
        ) - float(r.fixed_cost)

    return {"xs_pool": val(pair[0]), "xs_other": val(pair[1])}


class Values(dict):
    """One forecast vector, plus probabilities reserved for calibration."""

    pending = None

    def __init__(self):
        super().__init__()
        self.risk = {}


def predict_row(r, seen, feed, *, original=False):
    """r contains only the attributes known at the relevant close."""
    base = float(r.pred)
    v = Values()
    v.update(v15=base, v16=float(r.v16))
    age = (r.d - r.born).days
    ev = derive(r) if r.stage in ("FAIL", "REPEAT", "OVER") else None
    v.update(forward_predict(r, ev, seen, feed))
    delta = 0.0
    if 5 <= age <= 10 and r.stage in ("FAIL", "REPEAT") and ev:
        delta = dispatch_delta(r.stage, ev[1], float(r.fx0 * r.gmv)) / float(r.fx0)
    v.update(
        fail=base + (delta if r.stage == "FAIL" else 0.0),
        repeat=base + (delta if r.stage == "REPEAT" else 0.0),
        split=base + delta,
        joint_split=v["prior_joint"] + delta,
    )
    signed = 5 <= age <= 10 and r.stage == "SIGNED" and not seen
    damp = (0.0, 0.25, 0.50, 0.75)[max(0, min(3, int(r.age)))] if signed else 0.0
    move = v["gate"] - base if signed else 0.0
    v.update(
        sign_lag=base + damp * move,
        sign_lag_joint=v["prior_joint"] + (damp - 0.5) * move,
    )
    for k, value in v.items():
        v[k] = round(float(value), 6)
    if not original:
        # Bias corrections use the six-decimal controls already archived by
        # the 18-way comparison. Do not round the signed probabilities.
        risks, pending = lag_prob(LAG, r, seen, feed)
        if risks:
            v.risk = {"v15": float(r.prob), **risks}
            v.pending = float(pending)
            if not all(0 <= p <= 1 for p in [*v.risk.values(), v.pending]):
                raise ValueError("Invalid receipt probability")
        for extra in (
            lag_values(LAG, r, risks),
            balance_predict(r, v),
            xs_predict(r, ev, seen),
        ):
            v.update({k: round(float(x), 6) for k, x in extra.items()})
    if not all(math.isfinite(x) for x in v.values()):
        raise ValueError("Non-finite estimate")
    return v
