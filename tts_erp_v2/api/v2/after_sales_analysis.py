from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import caller_key_hash, get_session
from tts_erp_v2.reporting import after_sales_monitor as monitor
from tts_erp_v2.reporting.after_sales_alerts import load_v2
from tts_erp_v2.reporting.after_sales_cohorts import (
    COHORT_FACTS_SQL,
    QUALITY_SQL,
    compare,
    summarize,
    windows,
)
from tts_erp_v2.reporting.after_sales_events import rate_groups
from tts_erp_v2.reporting.after_sales_monitor import VN, context

router = APIRouter()
DB = Annotated[Session, Depends(get_session)]


@router.get("/shops")
def shops(db: DB, includeCohortStatus: bool = False):
    names, watermark = context(db)
    if includeCohortStatus:
        return {
            "shops": names,
            "readyShopPks": [
                row["shopPk"] for row in watermark["coverage"]["shops"] if row["state"] == "READY"
            ],
        }
    return names


@router.get("/cohorts")
@router.get("/cohorts/evidence")
def cohorts(
    db: DB,
    request: Request,
    scope: Literal["spu", "shop"] = "shop",
    days: int = 7,
    metric: Literal["size", "description", "either"] = "size",
    shopPk: int | None = None,
    spuPk: int | None = None,
    signedTo: date | None = None,
    onlyProblems: bool = False,
    spuIdSearch: str = "",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    period: Literal["current", "baseline"] = "current",
    allScope: bool = False,
    revision: str = "",
):
    db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    shops, wm = context(db, None if allScope else shopPk)
    if shopPk is not None and shopPk not in shops:
        raise HTTPException(404)
    through = wm["completeThrough"]
    if allScope and not request.url.path.endswith("/evidence"):
        raise HTTPException(422, "INVALID_SCOPE")
    if spuPk is not None and not db.scalar(
        text("SELECT 1 FROM commerce.products_spu WHERE id=:p AND shop_pk=ANY(:shops)"),
        {"p": spuPk, "shops": [shopPk] if shopPk else list(shops)},
    ):
        raise HTTPException(404)
    evidence = request.url.path.endswith("/evidence")
    if evidence and (not shopPk or not signedTo or not revision):
        raise HTTPException(422, "Missing scope")
    coverage = wm["coverage"]
    shops = {pk: shops[pk] for pk in coverage["includedShopPks"]}
    if evidence and shopPk not in shops:
        raise HTTPException(409, "SNAPSHOT_CHANGED")
    if not through:
        return JSONResponse(status_code=503, content=jsonable_encoder(
            {"detail": "MISSING_SOURCE_WATERMARK", "watermark": wm}
        ))
    last = through - timedelta(days=14)
    end = signedTo or last
    if days not in (7, 14, 28) or end > last:
        raise HTTPException(
            422, {"code": "INVALID_OR_IMMATURE_COHORT", "latest": last.isoformat()}
        )
    params = {
        "shop_pks": list(shops),
        "days": days,
        "end_day": end,
        "through_day": through,
    }
    facts = db.execute(text(COHORT_FACTS_SQL), params).mappings().all()
    wm["revision"] = hashlib.sha256(
        str(
            (
                wm["revision"],
                end,
                days,
                [
                    (
                        x["shop_pk"],
                        x["order_pk"],
                        x["spu_pk"],
                        x["signed_at"],
                        x["units"],
                        x["evidence"],
                    )
                    for x in facts
                ],
            )
        ).encode()
    ).hexdigest()
    if request.url.path.endswith("/evidence"):
        if not shopPk or not signedTo or not revision:
            raise HTTPException(422, "Missing scope")
        if revision != wm["revision"]:
            raise HTTPException(409, "SNAPSHOT_CHANGED")
        found = []
        for x in reversed(facts):
            if x["shop_pk"] != shopPk or x["period"] != period or x["spu_pk"] != spuPk:
                continue
            cases = [
                e
                for e in x["evidence"]
                if metric == "either"
                or (metric == "description") == (e["reason"] == "description")
            ]
            if cases:
                found.append(
                    {
                        "orderPk": x["order_pk"],
                        "signedAt": x["signed_at"],
                        "observedUntil": x["signed_at"] + timedelta(hours=336),
                        "cases": cases,
                    }
                )
        page = found[offset : offset + limit]
        ids = (
            dict(
                db.execute(
                    text(
                        "SELECT id,order_id FROM commerce.sales_orders WHERE id=ANY(:ids)"
                    ),
                    {"ids": [x["orderPk"] for x in page]},
                ).all()
            )
            if page
            else {}
        )
        return {
            "watermark": wm,
            "total": len(found),
            "limit": limit,
            "offset": offset,
            "items": [dict(x, orderId=ids[x["orderPk"]]) for x in page],
        }
    rows = summarize(facts, list(shops))
    items = [
        x
        for x in rows
        if x["scope"] == scope
        and (not spuPk or x["spuPk"] == spuPk)
        and spuIdSearch in (x["spuId"] or "")
        and (not onlyProblems or x["current"][metric])
    ]
    shop_rows = {x["shopPk"]: x for x in rows if x["scope"] == "shop"}
    for item in items:
        if item["spuPk"]:
            item["baselineShares"] = compare(
                item["baseline"],
                item["current"],
                shop_rows[item["shopPk"]]["baseline"],
                metric,
            )["shares"]
    items.sort(
        key=lambda x: (
            x["metrics"][metric]["signal"] != "REVIEW",
            -x["current"][metric],
            -x["current"]["orders"],
            x["shopPk"],
            x["spuPk"] or 0,
        )
    )
    warnings = [{"code": "STALE_SOURCE", "count": None}] if wm["stale"] else []
    excluded = coverage["authorizedCount"] - coverage["includedCount"]
    if excluded:
        warnings.append({"code": "PARTIAL_COVERAGE", "count": excluded})
    warnings.extend(
        {"code": k, "count": v} for k, v in db.execute(text(QUALITY_SQL), params) if v
    )
    invalid = len({x["order_pk"] for x in facts if x["units"] is None})
    if invalid:
        warnings.append({"code": "INVALID_UNITS", "count": invalid})
    return {
        "window": windows(end, days, through),
        "watermark": wm,
        "summary": rows[0],
        "shops": [x for x in rows if x["scope"] == "shop"],
        "items": items[offset : offset + limit],
        "total": len(items),
        "limit": limit,
        "offset": offset,
        "warnings": warnings,
    }


@router.get("/monitor/overview")
@router.get("/monitor/groups")
@router.get("/monitor/groups/{groupKey}/evidence")
def monitor_data(
    db: DB,
    request: Request,
    groupKey: str | None = None,
    scope: Literal["shop", "spu"] = "spu",
    shopPk: int | None = None,
    spuPk: int | None = None,
    spuIdSearch: str = "",
    reason: str = "",
    view: Literal["recent", "history", "all", "followed"] = "recent",
    start: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    revision: str = "",
    freqSpu: Annotated[int | None, Query(ge=1)] = None,
    freqShop: Annotated[int | None, Query(ge=1)] = None,
):
    overview = request.url.path.endswith("/overview")
    db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    shops, wm = context(db, None if overview else shopPk)
    if shopPk is not None and shopPk not in shops:
        raise HTTPException(404)
    if spuPk is not None and not db.scalar(
        text("SELECT 1 FROM commerce.products_spu WHERE id=:p AND shop_pk=ANY(:shops)"),
        {"p": spuPk, "shops": [shopPk] if shopPk else list(shops)},
    ):
        raise HTTPException(404)
    end = to or datetime.now(VN).date()
    start = start or end - timedelta(days=29)
    if not 0 <= (end - start).days < 90 or reason and reason not in monitor.CODES:
        raise HTTPException(422, "INVALID_FILTER")
    rows = monitor.read_cases(db, shops, start, end)
    if overview:
        if shopPk is not None:
            _, wm = context(db, shopPk)
        return dict(
            watermark=wm,
            **monitor.overview(rows, shops, shopPk, reason, spuPk, spuIdSearch),
        )
    config = load_v2(db) or {}
    freqSpu = freqSpu or config.get("freqSpu", 3)
    freqShop = freqShop or config.get("freqShop", 5)
    wm["revision"] = hashlib.sha256(
        str(
            (wm["revision"], start, end, rows, config.get("version"), freqSpu, freqShop)
        ).encode()
    ).hexdigest()
    signals = monitor.groups(rows, start, end, freqSpu, freqShop)
    events = {
        x.group_key: x
        for x in db.execute(
            text(
                "SELECT DISTINCT ON (group_key) * FROM after_sales.monitor_events WHERE shop_pk=ANY(:shops) ORDER BY group_key,cycle DESC"
            ),
            {"shops": list(shops)},
        )
    }
    reviews = []
    ready = {h["shopPk"]: h["completeThrough"] for h in wm["coverage"]["shops"]
             if h["state"] == "READY"}
    if not groupKey:
        for shop, through in ready.items():
            for rate in rate_groups(db, shop, through):
                rate.pop("facts")
                ev = events.get(rate["groupKey"])
                if ev:
                    rate.update(eventId=str(ev.id), version=ev.version, state=ev.state)
                if (
                    bool(rate["spuPk"]) == (scope == "spu")
                    and (
                        not reason
                        or reason == rate["reason"]
                        or reason in ("wrong", "fit")
                        and rate["reason"] == "size"
                    )
                    and (not spuPk or rate["spuPk"] == spuPk)
                    and spuIdSearch in (rate["spuId"] or "")
                ):
                    reviews.append(rate)
    if view == "followed":
        known = {g["groupKey"] for g in signals}
        products = dict(
            db.execute(
                text(
                    "SELECT id,spu_id FROM commerce.products_spu WHERE shop_pk=ANY(:shops) AND id=ANY(:ids)"
                ),
                {
                    "shops": list(shops),
                    "ids": [e.spu_pk for e in events.values() if e.spu_pk],
                },
            ).all()
        )
        for key, e in events.items():
            if key in known:
                continue
            signals.append(
                {
                    "groupKey": key,
                    "shopPk": e.shop_pk,
                    "spuPk": e.spu_pk,
                    "spuId": products.get(e.spu_pk),
                    "reason": e.reason_group,
                    "rules": [],
                    "facts": [],
                    "daily": [],
                    "latestAt": e.last_new_order_at,
                    "orders": 0,
                    "orders7": 0,
                    "orders30": 0,
                    "cases": 0,
                    "days": 0,
                    "days30": 0,
                    "peak2in7": 0,
                    "shopOrders7": 0,
                    "shopOrders30": 0,
                    "history": False,
                }
            )
    items = []
    for g in signals:
        if (
            bool(g["spuPk"]) != (scope == "spu")
            or reason
            and g["reason"] != reason
            or spuPk
            and g["spuPk"] != spuPk
            or spuIdSearch not in (g["spuId"] or "")
        ):
            continue
        facts = g.pop("facts")
        ev = events.get(g["groupKey"])
        if ev:
            g.update(
                eventId=str(ev.id),
                state=ev.state,
                version=ev.version,
                owner=ev.owner,
                reviewOn=ev.review_on,
                closeSuggested=ev.close_suggested and ev.shop_pk in ready,
            )
        if groupKey == g["groupKey"]:
            if revision != wm["revision"]:
                raise HTTPException(409, "SNAPSHOT_CHANGED")
            orders = {}
            for x in facts:
                orders.setdefault(
                    x["ord"],
                    {"orderId": x["order_id"], "orderPk": x["ord"], "cases": []},
                )["cases"].append(
                    {
                        "casePk": x["pk"],
                        "createdAt": x["ts"],
                        "reason": x["reason"],
                        "reasonCode": x["reason_code"],
                        "handledAt": x["handled_at"],
                    }
                )
            contributors = [
                {"spuId": h["spuId"], "orders": h["orders"]}
                for h in signals
                if h["shopPk"] == g["shopPk"]
                and h["reason"] == g["reason"]
                and h["spuPk"]
            ]
            return {
                "group": g,
                "archiveTotal": db.scalar(
                    text("""SELECT count(*) FROM after_sales.monitor_events e
                   JOIN after_sales.monitor_evidence ev ON ev.event_id=e.id
                   JOIN commerce.sales_orders o ON o.id=ev.order_pk AND o.shop_pk=e.shop_pk
                   WHERE e.shop_pk=:shop AND e.group_key=:key"""),
                    {"shop": ev.shop_pk, "key": ev.group_key},
                )
                if ev
                else 0,
                "archive": [
                    dict(x)
                    for x in db.execute(
                        text("""SELECT e.cycle, ev.case_pk AS "casePk",o.order_id AS "orderId",ev.snapshot->'case'->>'reason_code' AS "reasonCode",ev.snapshot->'rules' AS rules
                  FROM after_sales.monitor_events e JOIN after_sales.monitor_evidence ev ON ev.event_id=e.id
                  JOIN commerce.sales_orders o ON o.id=ev.order_pk AND o.shop_pk=e.shop_pk
                  WHERE e.shop_pk=:shop AND e.group_key=:key ORDER BY e.cycle DESC,ev.case_pk DESC LIMIT :n OFFSET :off"""),
                        {
                            "shop": ev.shop_pk,
                            "key": ev.group_key,
                            "n": limit,
                            "off": offset,
                        },
                    ).mappings()
                ]
                if ev
                else [],
                "changes": [
                    dict(x)
                    for x in db.execute(
                        text(
                            "SELECT c.actor,c.payload,c.created_at,e.cycle FROM after_sales.monitor_changes c JOIN after_sales.monitor_events e ON e.id=c.event_id WHERE e.shop_pk=:shop AND e.group_key=:key ORDER BY c.id DESC"
                        ),
                        {"shop": ev.shop_pk, "key": ev.group_key},
                    ).mappings()
                ]
                if ev
                else [],
                "contributors": contributors,
                "items": list(orders.values())[offset : offset + limit],
                "total": len(orders),
                "limit": limit,
                "offset": offset,
                "watermark": wm,
            }
        if (
            view == "recent"
            and not (g["orders7"] and g["rules"])
            or view == "history"
            and not g["history"]
            or view == "followed"
            and not ev
        ):
            continue
        items.append(g)
    if groupKey:
        raise HTTPException(404)
    return {
        "settings": {
            "version": config.get("version"),
            "sender": "v1" if config.get("previewOnly", True) else "v2",
            "freqSpu": freqSpu,
            "freqShop": freqShop,
        },
        "reviewTotal": len(reviews),
        "reviews": reviews[offset : offset + limit],
        "items": items[offset : offset + limit],
        "watermark": wm,
        "total": len(items),
        "limit": limit,
        "offset": offset,
    }


class Change(BaseModel):
    state: Literal["IN_PROGRESS", "OBSERVING", "CLOSED"]
    expectedVersion: int
    owner: str = ""
    note: str = ""
    subtype: str = ""
    reviewOn: date | None = None


@router.post("/events/{eventId}/follow")
def follow(
    request: Request,
    db: DB,
    eventId: int,
    body: Change,
    key: Annotated[str | None, Depends(caller_key_hash)],
):
    ev = db.execute(
        text("SELECT * FROM after_sales.monitor_events WHERE id=:id FOR UPDATE"),
        {"id": eventId},
    ).first()
    if not ev:
        raise HTTPException(404)
    context(db, ev.shop_pk)
    actor = (
        "user:" + str(request.scope["user_id"])
        if request.scope.get("user_id")
        else "api_key:" + key[:16]
        if key
        else "browser-session"
    )
    payload = body.model_dump_json()
    if (
        ev.version == body.expectedVersion + 1
        and ev.last_change == payload
        and actor == ev.actor
    ):
        return {"version": ev.version, "updatedAt": ev.updated_at}
    if (
        ev.version != body.expectedVersion
        or {
            "OPEN": "IN_PROGRESS",
            "IN_PROGRESS": "OBSERVING",
            "OBSERVING": "CLOSED",
        }.get(ev.state)
        != body.state
    ):
        raise HTTPException(409, "STATE_CONFLICT")
    params = dict(body.model_dump(), id=eventId, actor=actor, payload=payload)
    row = db.execute(
        text(
            """UPDATE after_sales.monitor_events SET state=:state,owner=coalesce(nullif(:owner,''),owner),note=coalesce(nullif(:note,''),note),subtype=coalesce(nullif(:subtype,''),subtype),review_on=coalesce(:reviewOn,review_on),version=version+1,actor=:actor,last_change=:payload,updated_at=now(),closed_at=CASE WHEN :state='CLOSED' THEN now() END WHERE id=:id RETURNING version,updated_at"""
        ),
        params,
    ).one()
    db.execute(
        text(
            "INSERT INTO after_sales.monitor_changes(event_id,actor,payload) VALUES(:id,:actor,cast(:payload as jsonb))"
        ),
        params,
    )
    result = {"version": row.version, "updatedAt": row.updated_at}
    db.commit()
    return result
