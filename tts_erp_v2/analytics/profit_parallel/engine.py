"""Compare estimates on one shared, time-bounded cohort.

A daily seal is reproduced from the original prediction inputs, independently
of new settlement evidence. Never export individual order identifiers.
"""

import hashlib
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from .frozen_models import LAG_KEYS, predict_row

# This order defines the serialised prediction vector used in the daily seal.
LABELS = {
    "v15": "V15 正式基线",
    "v16": "V16 同期对照",
    "last": "签收回款与海外在途",
    "mature42": "全损风险成熟期差额",
    "m42_last": "签收与在途加成熟期修正",
    "prior_joint": "组合 · 21 天售后记录",
    "prior14": "组合 · 14 天售后记录",
    "prior28": "组合 · 28 天售后记录",
    "gate": "单独校正售后同步",
    "support": "本店历史样本校正",
    "speed": "结算速度加权",
    "rate_main": "近期成交回款校正",
    "fail": "仅调派送失败",
    "repeat": "仅调重复派送",
    "split": "派送失败与重复分开估计",
    "joint_split": "21 天组合加派送分组",
    "sign_lag": "仅按签收天数校正",
    "sign_lag_joint": "21 天组合加签收天数",
    "lg_delay": "申请延迟 · 跨店估计",
    "lg_local": "申请延迟 · 分店估计",
    "lg_age": "签收日龄 · 跨店估计",
    "lg_age_local": "签收日龄 · 分店估计",
    "lg_mix": "签收日龄与申请延迟联合",
    "lg_mix_half": "日龄与延迟联合 · 半幅",
    "bl_even": "日周月偏差均衡",
    "bl_month": "月累计偏差优先",
    "bl_guard": "周月偏差双重约束",
    "xs_pool": "跨店参照 · 六店训练",
    "xs_other": "跨店验证 · 仅其余五店训练",
}


def summarize_panel(entries, keys, paid_ok, valid_full):
    by = defaultdict(list)
    known = 0
    for r, v in entries:
        ready = (r.shop, r.k) in paid_ok and r.actual is not None
        known += int(ready)
        by[r.shop, r.born].append((r, v, ready))
    groups = [g for tag, g in by.items() if tag in valid_full and all(t[2] for t in g)]
    done = [(r, v) for g in groups for r, v, ok in g]
    if len(entries) != len({(r.shop, r.k) for r, v in entries}):
        raise ValueError("Duplicate cohort member")
    if not 0 <= len(done) <= known <= len(entries):
        raise ValueError("Bad settlement counts")
    actual = sum(float(r.actual) for r, v in done) if done else None
    out = {}
    for key in keys:

        def changes(g, key=key):
            return sum(abs(v[key] - v["v15"]) > 1e-6 for r, v in g)

        a = {
            "changes": changes(entries),
            "changed_scored": changes(done),
            "predicted": None,
            "day_mae": None,
            "cell_mae": None,
            "order_mae": None,
            "bias": None,
            "day_gain": None,
            "cell_gain": None,
        }
        if done:
            cell = defaultdict(float)
            day = defaultdict(float)
            order = 0.0
            total = 0.0
            for r, v in done:
                diff = v[key] - float(r.actual)
                cell[r.shop, r.born] += diff
                day[r.born] += diff
                order += abs(diff)
                total += v[key]
            a.update(
                predicted=total,
                day_mae=sum(map(abs, day.values())) / len(day),
                cell_mae=sum(map(abs, cell.values())) / len(cell),
                order_mae=order / len(done),
                bias=total - actual,
            )
            if not abs(sum(cell.values()) - a["bias"]) < 1e-4:
                raise ValueError("Inconsistent scored cell totals")
            if key == "v15":
                ref = a
            for m in ("day", "cell"):
                base = ref[m + "_mae"]
                a[m + "_gain"] = (
                    100 * (1 - a[m + "_mae"] / base) if base > 1e-9 else None
                )
        out[key] = a
    return {
        "orders": len(entries),
        "known": known,
        "cells": len(by),
        "complete": len(groups),
        "scored": len(done),
        "actual": actual,
        "models": out,
    }


def period_scores(group, done, keys):
    # Date is the original shop order day in VN, not payment date or forecast run.
    records = {}
    for scope in ("week", "month"):
        rows = defaultdict(list)
        for r, v in group:
            start = (
                r.born - timedelta(days=r.born.weekday())
                if scope == "week"
                else r.born.replace(day=1)
            )
            rows[start.isoformat()].append((r, v))
        out = {}
        for stamp, items in sorted(rows.items()):
            scored = [(r, v) for r, v in items if (r.shop, r.k) in done]
            actual = sum(float(r.actual) for r, v in scored) if scored else None
            out[stamp] = {
                "orders": len(items),
                "scored": len(scored),
                "dates": len({r.born for r, v in items}),
                "scored_dates": len({r.born for r, v in scored}),
                "actual": actual,
                "bias": {
                    k: (
                        sum(v[k] - float(r.actual) for r, v in scored)
                        if scored
                        else None
                    )
                    for k in keys
                },
            }
        records[scope] = out
    return records


def risk_scores(eligible, done, requested):
    sub = [(r, v) for r, v in eligible if v.risk]
    scored = [(r, v) for r, v in sub if (r.shop, r.k) in done]
    t = len(scored)

    # Only scoring sees the true platform request date of the first case subsequently received.
    def late(r):
        created = requested.get((r.shop, r.k))
        return bool(created is not None and created < r.cutoff)

    def metrics(points, fn, get):
        if not points:
            return {"pred": None, "actual": None, "brier": None, "positives": None}
        y = [int(fn(r)) for r, v in points]
        p = [float(get(v)) for r, v in points]
        return {
            "pred": sum(p) / len(p),
            "actual": sum(y) / len(y),
            "positives": sum(y),
            "brier": sum((i - j) ** 2 for i, j in zip(y, p)) / len(y),
        }

    return {
        "orders": len(sub),
        "scored": t,
        "pending": metrics(scored, late, lambda v: v.pending),
        "loss": {
            k: metrics(
                scored, lambda r: r.label == "full_loss", lambda v, k=k: v.risk[k]
            )
            for k in ("v15", *LAG_KEYS)
        },
    }


def four_summary(entries, keys, paid_ok, valid_full, seen_requests):
    q = summarize_panel(entries, keys, paid_ok, valid_full)
    bad = {
        (r.shop, r.born)
        for r, v in entries
        if (r.shop, r.k) not in paid_ok or r.actual is None
    }
    ok = valid_full - bad
    done = {(r.shop, r.k) for r, v in entries if (r.shop, r.born) in ok}
    if len(done) != q["scored"]:
        raise ValueError("Inconsistent order score count")
    q["periods"] = period_scores(entries, done, keys)
    q["risk"] = risk_scores(entries, done, seen_requests)
    for name, periods in q["periods"].items():
        for k in keys:
            vals = [g["bias"][k] for g in periods.values() if g["scored"]]
            if vals and not abs(sum(vals) - q["models"][k]["bias"]) < 1e-4:
                raise ValueError("Inconsistent scored period totals")
            mae = sum(map(abs, vals)) / len(vals) if vals else None
            q["models"][k][name + "_mae"] = mae
            baseline = q["models"]["v15"][name + "_mae"]
            q["models"][k][name + "_gain"] = (
                100 * (1 - mae / baseline) if baseline else None
            )
    return q


def evaluate(
    rows,
    headers,
    now,
    start,
    end,
    after,
    feed,
    paid_ok,
    valid_full,
    issued_visible,
    seen_requests,
    old,
    *,
    monthly=False,
    original=False,
):
    """Return the daily seals and scored, settlement-complete shop/day groups.

    old holds the locked days for the selected arm. The January arm uses
    the same 29-version seals as the 15-day arm for the overlapping dates.
    original=True preserves the exact 18-version control digest and reports.
    """
    if monthly and original:
        raise ValueError("The original comparison has no order-month arm")
    keys = tuple(LABELS)[:18] if original else tuple(LABELS)
    # Use daily snapshots and re-create a sealed order vector in memory.
    # All identifiers stay on the server. A changed vector is rejected prior to scoring.
    days = {}
    alerts = []
    by = defaultdict(list)
    tz = ZoneInfo("Asia/Ho_Chi_Minh")
    collection = {
        k: {}
        for k in (
            "all",
            "focus",
            "shop4",
            "signed",
            "over",
            "exceptions",
            "first",
            "second",
            "third",
            "signed0",
            "signed1",
            "signed2",
            "signed3",
        )
    }
    for r in rows:
        if start <= r.d <= end:
            by[r.d].append(r)
    d = start
    while d <= end and d < now.astimezone(tz).date():
        current = d
        d += timedelta(days=1)
        ds = str(current)
        h = headers.get(ds)
        g = by[current]
        prior = old.get(ds, {})
        log = {
            "status": "missing",
            "count": 0,
            "changed": {k: 0 for k in keys},
            "predicted": {k: None for k in keys},
            "captured": None,
        }
        days[ds] = log
        if not h or not g:
            alerts.append(ds + " 尚未取得正式日末快照，不计分")
            continue
        if (
            h["batches"] != 1
            or h["orders"] != len(g)
            or len({(r.shop, r.k) for r in g}) != len(g)
            or any(r.n != len(g) for r in g)
        ):
            log["status"] = "invalid"
            alerts.append(ds + " 正式批次重复或笔数不符，暂停该日")
            continue
        if any(
            r.shadow_pub is None or r.v16 is None or not r.route or r.backfill
            for r in g
        ):
            log["status"] = "no_pair"
            alerts.append(ds + " 缺少同期 V16 或包含补算，不混入前瞻评分")
            continue
        t = datetime.fromisoformat(prior["captured"]) if prior else now
        if t > now or any(
            max(r.published, r.shadow_pub) > t or r.cutoff > t for r in g
        ):
            log["status"] = "invalid"
            alerts.append(ds + " 批次时钟异常，暂停该日")
            continue
        if t.astimezone(tz).date() > d:
            alerts.append(ds + " 延迟入组，仅保留实际采集时仍未出账且未确认的快照")
        group = []
        ignored = Counter()
        sig = hashlib.sha256()
        cutoff_index = (current - date(2026, 7, 1)).days
        # Freeze the 28 daily aggregate input cells per shop, never order or case details.
        timeline = prior.get("feed") if prior else None
        if timeline is None:
            timeline = [
                list(x) for x in feed if cutoff_index - 28 < x[1] <= cutoff_index
            ]
        if not all(cutoff_index - 28 < x[1] <= cutoff_index for x in timeline):
            raise ValueError("Refund feed outside the frozen window")
        if not prior and any(ds < date_key for date_key in old):
            log["status"] = "invalid"
            alerts.append(ds + " 此前缺批，保留后续已锁定的首次入组日，不追加入组")
            continue
        for r in sorted(g, key=lambda x: (x.shop, str(x.k))):
            if r.bucket != "unbilled":
                continue
            ident = r.shop, r.k
            if (r.first_confirmed and r.first_confirmed <= t) or (
                ident in issued_visible and issued_visible[ident] <= t
            ):
                ignored["closed"] += 1
                continue
            if (
                r.shop not in ("3", "4", "5", "6", "7", "8")
                or r.born is None
                or r.fx0 is None
                or r.fx0 <= 0
            ):
                ignored["invalid"] += 1
                continue
            if r.cutoff.astimezone(tz).date() != d:
                raise ValueError("Unexpected V15 close date")
            seen = r.stage == "SIGNED" and ident in after and after[ident] < r.cutoff
            # No mutable ledger or result attributes are available to the predictors.
            fields = (
                "shop",
                "d",
                "cutoff",
                "born",
                "stage",
                "age",
                "bucket",
                "fixed_cost",
                "signals",
                "gmv",
                "pred",
                "prob",
                "v16",
                "fx0",
            )
            x = SimpleNamespace(**{k: getattr(r, k) for k in fields})
            v = predict_row(x, seen, timeline, original=original)
            if set(v) != set(keys):
                raise ValueError("Incomplete forecast vector")
            token = (
                r.shop,
                str(r.k),
                str(r.born),
                str(r.cutoff),
                str(r.published),
                str(r.shadow_pub),
                r.stage,
                r.age,
                seen,
                [v[k] for k in keys],
            )
            sig.update(
                json.dumps(token, allow_nan=False, separators=(",", ":")).encode()
                + b"\n"
            )
            if not original:
                sig.update(
                    json.dumps(
                        [v.risk, v.pending], sort_keys=True, allow_nan=False
                    ).encode()
                )
            group.append((r, v, seen))
        sets = defaultdict(list)
        for k in keys:
            sets[tuple(v[k] for r, v, q in group)].append(k)
        log.update(
            captured=t.isoformat(),
            status="locked",
            count=len(group),
            digest=sig.hexdigest(),
            feed=timeline,
            same_vectors=[vs for vs in sets.values() if len(vs) > 1] if group else [],
            variants=len(sets) if group else 0,
            changed={
                k: sum(abs(v[k] - v["v15"]) > 1e-6 for r, v, q in group) for k in keys
            },
            predicted={k: round(sum(v[k] for r, v, q in group), 6) for k in keys},
            excluded=dict(ignored),
            batch_count=len(g),
        )
        if prior and (
            prior["digest"] != log["digest"] or prior["count"] != log["count"]
        ):
            log.update(status="drift")
            alerts.append(ds + " 历史预测或样本指纹变化，已停用当日评分")
            continue
        if not group:
            alerts.append(ds + " 没有符合前瞻条件的未出账订单")
        if ignored["invalid"]:
            alerts.append(ds + " 部分快照缺少必要字段，已排除")
        for r, v, seen in group:
            # The order-month cohort shares the exact daily seal. Restrict
            # eligibility only after recording the full forecast vector.
            if monthly and (r.born.year, r.born.month) != (2027, 1):
                continue
            ident = r.shop, r.k
            signup = (r, v)
            if ident not in collection["all"]:
                collection["all"][ident] = signup
                segment = (
                    min(2, (r.born.day - 1) // 10)
                    if monthly
                    else (current - start).days // 5
                )
                collection[("first", "second", "third")[segment]][ident] = signup
            if not 5 <= (r.d - r.born).days <= 10:
                continue
            collection["focus"].setdefault(ident, signup)
            if r.shop == "4":
                collection["shop4"].setdefault(ident, signup)
            if r.stage == "SIGNED" and not seen:
                collection["signed"].setdefault(ident, signup)
                collection["signed" + str(max(0, min(3, int(r.age))))].setdefault(
                    ident, signup
                )
            if r.stage == "OVER":
                collection["over"].setdefault(ident, signup)
            if r.stage in ("FAIL", "REPEAT"):
                collection["exceptions"].setdefault(ident, signup)
    # The entire comparative table is withheld on a broken seal. Never silently reassign first dates.
    broken = any(k not in days or days[k]["status"] != "locked" for k in old)
    if broken:
        alerts.append("原已锁定批次未通过核对，保留上次有效评分，需复核。")
        return {
            "days": days,
            "alerts": alerts,
            "broken": True,
            "stamp": now.isoformat(),
            "panels": {},
        }
    if original:
        panels = {
            k: summarize_panel(list(v.values()), keys, paid_ok, valid_full)
            for k, v in collection.items()
        }
    else:
        for shop in "345678":
            collection["target" + shop] = {
                u: item for u, item in collection["focus"].items() if u[0] == shop
            }
        collection["peer4"] = {
            u: item for u, item in collection["focus"].items() if u[0] != "4"
        }
        collection["signed4"] = {
            u: item for u, item in collection["signed"].items() if u[0] == "4"
        }
        collection["signed_peers"] = {
            u: item for u, item in collection["signed"].items() if u[0] != "4"
        }
        panels = {
            k: four_summary(list(v.values()), keys, paid_ok, valid_full, seen_requests)
            for k, v in collection.items()
        }
    return {
        "stamp": now.isoformat(),
        "days": days,
        "alerts": alerts,
        "broken": False,
        "panels": panels,
    }
