"""Recompute active evidence, maintain event cycles and reserve folded notifications."""

import hashlib
import json
from datetime import datetime, timedelta

from sqlalchemy import text

from .after_sales_cohorts import COHORT_FACTS_SQL, summarize
from .after_sales_monitor import _SHOPS, VN, context, groups, read_cases


def rate_groups(db, shop, through):
    end = through - timedelta(days=14)
    facts = (
        db.execute(
            text(COHORT_FACTS_SQL),
            {"shop_pks": [shop], "days": 7, "end_day": end, "through_day": through},
        )
        .mappings()
        .all()
    )
    for row in summarize(facts, [shop]):
        if row["scope"] == "all":
            continue
        for metric in ("size", "description"):
            if row["metrics"][metric]["signal"] != "REVIEW":
                continue
            p = row["spuPk"]
            evidence = [
                {
                    "pk": e["casePk"],
                    "ord": x["order_pk"],
                    "ts": datetime.fromisoformat(e["createdAt"]),
                    "signed_at": x["signed_at"],
                    "reason": e["reason"],
                }
                for x in facts
                if x["period"] == "current" and x["spu_pk"] == p
                for e in x["evidence"]
                if (metric == "description") == (e["reason"] == "description")
            ]
            yield {
                "groupKey": f"{shop}-{p or 0}-{metric}",
                "shopPk": shop,
                "spuPk": p,
                "spuId": row["spuId"],
                "reason": metric,
                "rules": ["RATE"],
                "facts": evidence,
                "signedTo": end,
                "comparison": row["metrics"][metric],
            }


def immediate(rules):
    return bool(
        set(rules) & {"BURST", "REOPENED", "RATE"}
        or {"FREQUENT", "CONCENTRATED"} <= set(rules)
    )


def record(db, g, config, now):
    key = g["groupKey"]
    ev = db.execute(
        text(
            "SELECT * FROM after_sales.monitor_events WHERE group_key=:key ORDER BY cycle DESC LIMIT 1 FOR UPDATE"
        ),
        {"key": key},
    ).first()
    facts = g["facts"]
    old = (
        set(
            db.execute(
                text(
                    "SELECT order_pk FROM after_sales.monitor_evidence WHERE event_id=:id"
                ),
                {"id": ev.id},
            ).scalars()
        )
        if ev
        else set()
    )
    if ev and ev.state == "CLOSED":
        facts = [x for x in facts if x["ts"] > ev.closed_at and x["ord"] not in old]
        if now <= ev.closed_at + timedelta(days=14):
            if len({x["ord"] for x in facts}) < 2:
                return None
            g["rules"].append("REOPENED")
        elif len({x["ord"] for x in facts}) < (3 if g["spuPk"] else 5):
            return None
        old = set()
    if not facts:
        return None
    g["facts"] = facts
    fresh = {x["ord"] for x in facts} - old
    if not ev or ev.state == "CLOSED":
        if not g["rules"]:
            return None
        eid = db.execute(
            text("""INSERT INTO after_sales.monitor_events(group_key,scope,shop_pk,spu_pk,reason_group,cycle,last_new_order_at,rule_version,owner,opened_at)
        VALUES(:key,:scope,:shop,:p,:reason,:cycle,:now,:v,:owner,:now) RETURNING id"""),
            {
                "key": key,
                "scope": "spu" if g["spuPk"] else "shop",
                "shop": g["shopPk"],
                "p": g["spuPk"],
                "reason": g["reason"],
                "cycle": ev.cycle + 1 if ev else 1,
                "now": now,
                "v": config["version"],
                "owner": config.get("owner"),
            },
        ).scalar_one()
    else:
        eid = ev.id
    if fresh or "RATE" in g["rules"]:
        db.execute(
            text(
                "UPDATE after_sales.monitor_events SET close_suggested=false,last_new_order_at=CASE WHEN :fresh THEN :now ELSE last_new_order_at END WHERE id=:id"
            ),
            {"id": eid, "fresh": bool(fresh), "now": now},
        )
    snapshot = {k: v for k, v in g.items() if k not in ("facts", "daily")}
    snapshot.update(version=config["version"], at=now)
    db.execute(
        text(
            "INSERT INTO after_sales.monitor_evidence(event_id,case_pk,order_pk,snapshot) VALUES(:id,:pk,:ord,CAST(:snapshot AS jsonb)) ON CONFLICT DO NOTHING"
        ),
        [
            {
                "id": eid,
                "pk": x["pk"],
                "ord": x["ord"],
                "snapshot": json.dumps(dict(snapshot, case=x), default=str),
            }
            for x in facts
        ],
    )
    return fresh


def reserve(db, shop, name, reason, level, orders, now, config):
    args = {"shop": shop, "reason": reason}
    rows = db.execute(
        text(
            "SELECT * FROM after_sales.monitor_outbox WHERE shop_pk=:shop AND reason=:reason ORDER BY reserved_at DESC LIMIT 3"
        ),
        args,
    ).all()
    day = now.astimezone(VN).date()
    if rows:
        last = rows[0]
        if last.status not in ("sent", "baseline"):
            # Age alone cannot prove that the recipient did not receive the message.
            if last.status != "failed":
                return None
            db.execute(
                text(
                    "UPDATE after_sales.monitor_outbox SET status='sending',reserved_at=:now WHERE token=:token"
                ),
                {"now": now, "token": last.token},
            )
            return last.token, last.message
        if sum(
            x.sent_at.astimezone(VN).date() == day
            for x in rows
            if x.status == "sent" and x.sent_at
        ) >= min(2, config.get("dailyLimit", 2)):
            return None
        if last.status == "baseline" and not orders - set(last.orders):
            return None
        if level <= last.level and (
            not orders - set(last.orders)
            or now - last.sent_at < timedelta(hours=24)
            and len(orders - set(last.orders)) < 3
        ):
            return None
    token = hashlib.sha256(
        str((shop, reason, level, sorted(orders), day)).encode()
    ).hexdigest()
    message = f"售后{'即时核查' if level == 2 else '日报'} · {name} · {reason} · {len(orders)} 笔去重订单 · 越南时间 {now.astimezone(VN):%F %R}，请进入售后管理核查。"
    ok = db.execute(
        text("""INSERT INTO after_sales.monitor_outbox(token,shop_pk,reason,level,orders,status,reserved_at,message)
        VALUES(:token,:shop,:reason,:level,:orders,'sending',:now,:message) ON CONFLICT DO NOTHING RETURNING token"""),
        dict(
            args,
            token=token,
            level=level,
            orders=sorted(orders),
            now=now,
            message=message,
        ),
    ).scalar()
    if ok:
        return token, message
    return None


def evaluate(db, config, now, channel):
    pending = []
    today = now.astimezone(VN).date()
    for shop in db.execute(_SHOPS).all():
        names, wm = context(db, shop.id)
        if wm["stale"]:
            continue
        start = today - timedelta(days=29)
        options = (config.get("freqSpu", 3), config.get("freqShop", 5))
        rows = read_cases(db, names, start - timedelta(days=1), today)
        active = groups([x for x in rows if x["day"] >= start], start, today, *options)
        rates = list(rate_groups(db, shop.id, wm["completeThrough"]))
        if config.get("previewOnly", True):
            continue
        tick = db.execute(
            text(
                "SELECT * FROM after_sales.monitor_ticks WHERE shop_pk=:shop FOR UPDATE"
            ),
            {"shop": shop.id},
        ).first()
        unchanged = (
            tick.unchanged + 1 if tick and tick.watermark == wm["revision"] else 0
        )
        db.execute(
            text("""INSERT INTO after_sales.monitor_ticks(shop_pk,version,watermark,unchanged,updated_at) VALUES(:shop,:version,:revision,:unchanged,:now)
          ON CONFLICT(shop_pk) DO UPDATE SET version=excluded.version,watermark=excluded.watermark,unchanged=excluded.unchanged,updated_at=excluded.updated_at"""),
            {
                "shop": shop.id,
                "version": config["version"],
                "revision": wm["revision"],
                "unchanged": unchanged,
                "now": now,
            },
        )
        if unchanged >= 2:
            continue
        db.execute(
            text(
                "UPDATE after_sales.monitor_events SET close_suggested=true WHERE shop_pk=:shop AND state!='CLOSED' AND (last_new_order_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date<:cutoff"
            ),
            {"shop": shop.id, "cutoff": today - timedelta(days=7)},
        )
        folded = {}
        if (
            now.astimezone(VN).hour == 9
            or not tick
            or tick.version != config["version"]
        ):
            for g in groups(
                [x for x in rows if x["day"] < today],
                start - timedelta(days=1),
                today - timedelta(days=1),
                *options,
            ):
                if g["rules"] and g["orders7"] and not immediate(g["rules"]):
                    folded.setdefault(g["reason"], (1, set()))[1].update(
                        x["ord"] for x in g["facts"]
                    )
        for g in active + rates:
            reason = g["reason"]
            if reason not in config.get("reasons", [reason]):
                continue
            if not g.get("orders7", 1) and "RATE" not in g["rules"]:
                continue
            fresh = record(db, g, config, now)
            if fresh is None or not immediate(g["rules"]):
                continue
            if reason not in folded or folded[reason][0] < 2:
                folded[reason] = (2, folded.get(reason, (1, set()))[1])
            folded[reason][1].update(x["ord"] for x in g["facts"])
        first = not tick or tick.version != config["version"]
        for reason, (level, orders) in folded.items():
            if (
                (not channel and not first)
                or reason not in config.get("reasons", [reason])
                or len(pending) >= 50
            ):
                continue
            task = reserve(
                db, shop.id, names[shop.id], reason, level, orders, now, config
            )
            if task and first:
                db.execute(
                    text(
                        "UPDATE after_sales.monitor_outbox SET status='baseline',sent_at=:now WHERE token=:token"
                    ),
                    {"now": now, "token": task[0]},
                )
            elif task:
                pending.append(task)
    return pending
