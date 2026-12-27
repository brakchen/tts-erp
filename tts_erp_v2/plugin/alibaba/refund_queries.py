"""Read-only projections of the latest collector snapshots."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import (
    DateTime,
    and_,
    case,
    cast,
    distinct,
    func,
    or_,
    select,
    true,
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.plugin import AlibabaOrder as O
from tts_erp_v2.db.models.plugin import AlibabaOrderDetail as D
from tts_erp_v2.db.models.plugin import AlibabaRefund as R
from tts_erp_v2.db.models.plugin import PluginLog as L
from tts_erp_v2.plugin.alibaba.refund_reconciliation import reconcile_order, refund_ids
from tts_erp_v2.plugin.alibaba.refund_values import SH, number, obj, stamp, string

CLOCK = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"


def pickup(value: Any) -> dict | None:
    p = obj(value)
    day = string(p.get("date")) or ""
    start, end = (string(p.get(k)) or "" for k in ("gmtAcceptStart", "gmtAcceptEnd"))
    if (
        p.get("type") != "pickup"
        or not re.fullmatch(CLOCK, start)
        or not re.fullmatch(CLOCK, end)
        or start > end
    ):
        return None
    try:
        if date.fromisoformat(day).isoformat() != day:
            return None
    except ValueError:
        return None
    return {"date": day, "start": start, "end": end}


def link(value: str | None) -> str | None:
    if not value or re.search(r"[\s\\\x00-\x1f]", value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.netloc.lower() in (
            "dispute.1688.com",
            "dispute.1688.com:443",
        ):
            return value
    except ValueError:
        pass
    return None


def record(row: R, count: int) -> dict:
    payload = obj(row.raw_payload)
    goods = obj(payload.get("refundGoodsDetail"))
    return {
        "accountId": row.account_id,
        "refundId": row.refund_id,
        "orderId": row.order_id or None,
        "titleType": string(row.title_type),
        "capturedAt": stamp(row.captured_at),
        "createdAt": stamp(row.created_at),
        "updatedAt": stamp(row.updated_at),
        "productTitle": string(goods.get("auctionTitle")),
        "sellerName": string(goods.get("sellerName")),
        "imageUrl": None,
        "itemCount": number(goods.get("items")),
        "kindCount": number(goods.get("kinds")),
        "pickup": pickup(payload.get("options")),
        "sameOrderCount": count,
    }


def snapshot(session: Session) -> None:
    session.connection(
        execution_options={
            "isolation_level": "REPEATABLE READ",
            "postgresql_readonly": True,
        }
    )


def listing(
    session: Session,
    now: datetime,
    account: str | None,
    scope: str,
    q: str,
    title: str | None,
    multiple: bool,
    day: date | None,
    offset: int,
    limit: int,
) -> dict:
    snapshot(session)
    midnight = (
        now.astimezone(SH)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .astimezone(UTC)
    )
    today = R.captured_at.between(midnight, now)
    older = R.captured_at < midnight
    base = [] if account is None else [R.account_id == account]
    count = func.count()
    a, b, total, last, created, statuses = session.execute(
        select(
            count.filter(today),
            count.filter(older),
            count,
            func.max(R.captured_at).filter(R.captured_at <= now),
            func.max(R.created_at),
            func.array_agg(distinct(R.title_type)),
        ).where(*base)
    ).one()
    accounts = session.scalars(
        select(R.account_id).distinct().order_by(R.account_id)
    ).all()
    same = case(
        (
            func.nullif(R.order_id, "").is_not(None),
            count.over(partition_by=(R.account_id, R.order_id)),
        ),
        else_=0,
    )
    enriched = select(R.id, same.label("n")).where(*base).cte()
    filters = []
    if scope != "all":
        filters.append(today if scope == "today" else older)
    if title is not None:
        filters.append(R.title_type == title)
    if multiple:
        filters.append(enriched.c.n >= 2)
    if q:
        g = R.raw_payload["refundGoodsDetail"]
        filters.append(
            or_(
                *(
                    field.icontains(q, autoescape=True)
                    for field in (
                        R.refund_id,
                        R.order_id,
                        g["auctionTitle"].astext,
                        g["sellerName"].astext,
                    )
                )
            )
        )
    if day:
        p = R.raw_payload["options"]
        start, end = p["gmtAcceptStart"].astext, p["gmtAcceptEnd"].astext
        filters.extend(
            [
                p["type"].astext == "pickup",
                p["date"].astext == day.isoformat(),
                start.op("~")(CLOCK),
                end.op("~")(CLOCK),
                start <= end,
            ]
        )
    filtered = (
        select(
            R.id, R.account_id, R.order_id, R.title_type, R.captured_at, enriched.c.n
        )
        .join(enriched, enriched.c.id == R.id)
        .where(*filters)
        .cte()
    )
    c = filtered.c
    totals = (
        select(
            count.label("hits"),
            func.count(distinct(tuple_(c.account_id, c.order_id)))
            .filter(func.nullif(c.order_id, "").is_not(None))
            .label("orders"),
        )
        .select_from(filtered)
        .cte()
    )
    priority = case((c.title_type == "商家拒绝退款待修改", 0), else_=1)
    page = (
        select(c.id, c.n, priority.label("priority"))
        .order_by(priority, c.captured_at.desc().nulls_last(), c.id.desc())
        .limit(limit)
        .offset(offset)
        .cte()
    )

    rows = session.execute(
        select(totals.c.hits, totals.c.orders, R, page.c.n)
        .select_from(totals)
        .outerjoin(page, true())
        .outerjoin(R, R.id == page.c.id)
        .order_by(page.c.priority, R.captured_at.desc().nulls_last(), R.id.desc())
    ).all()
    return {
        "asOf": stamp(now),
        "accounts": list(accounts),
        "statusOptions": sorted(x for x in statuses or [] if string(x)),
        "summary": {
            "today": a,
            "older": b,
            "unknown": total - a - b,
            "all": total,
            "lastCapturedAt": stamp(last),
            "lastCreatedAt": stamp(created),
        },
        "total": rows[0][0],
        "orderTotal": rows[0][1],
        "offset": offset,
        "limit": limit,
        "records": [record(r, n) for _, _, r, n in rows if r is not None],
    }


def reconciliation(
    session: Session,
    now: datetime,
    account: str | None,
    order: str | None,
    offset: int,
    limit: int,
) -> dict:
    """Page order keys first, then fetch evidence only for that page."""
    snapshot(session)
    sources = []
    for model in (O, D, R):
        query = select(model.account_id, model.order_id, model.captured_at).where(
            model.order_id.op("~")(r"\S")
        )
        if account is not None:
            query = query.where(model.account_id == account)
        if order is not None:
            query = query.where(model.order_id == order)
        sources.append(query)
    evidence = union_all(*sources).subquery().c
    keys = (
        select(
            evidence.account_id,
            evidence.order_id,
            func.max(evidence.captured_at).label("latest"),
        )
        .group_by(evidence.account_id, evidence.order_id)
        .cte()
    )
    total = session.scalar(select(func.count()).select_from(keys))
    page = (
        select(keys)
        .order_by(keys.c.latest.desc().nulls_last(), keys.c.account_id, keys.c.order_id)
        .offset(offset)
        .limit(limit)
        .subquery()
    )
    key = tuple_(page.c.account_id, page.c.order_id)
    rows = session.execute(
        select(
            page.c.account_id,
            page.c.order_id,
            O.order_entries,
            O.captured_at,
            D.raw_payload["orderEntries"],
            D.captured_at,
        )
        .select_from(page)
        .outerjoin(O, tuple_(O.account_id, O.order_id) == key)
        .outerjoin(D, tuple_(D.account_id, D.order_id) == key)
        .order_by(page.c.latest.desc().nulls_last(), page.c.account_id, page.c.order_id)
    ).all()
    cards: dict[tuple[str, str], list[tuple[str, str | None, datetime | None]]] = {
        (a, o): [] for a, o, *_ in rows
    }
    # 同号卡片若缺少订单号或挂在另一张采购单，只提示关联异常，不混用其状态。
    claims: dict[tuple[str, str], set[str]] = defaultdict(set)
    issues: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
    for a, o, entries, *_ in rows:
        for rid in refund_ids(entries):
            claims[a, rid].add(o)
    if cards:
        for a, o, refund_id, title, at in session.execute(
            select(R.account_id, R.order_id, R.refund_id, R.title_type, R.captured_at)
            .where(
                or_(
                    tuple_(R.account_id, R.order_id).in_(list(cards)),
                    tuple_(R.account_id, R.refund_id).in_(list(claims)),
                )
            )
            .order_by(R.captured_at.desc().nulls_last(), R.refund_id)
        ):
            if (a, o) in cards:
                cards[a, o].append((refund_id, title, at))
            for claimed in claims.get((a, refund_id), ()):
                if claimed != o:
                    issues[a, claimed][refund_id] = (
                        "card_order_conflict" if string(o) else "missing_card_order_id"
                    )
    return {
        "asOf": stamp(now),
        "total": total,
        "offset": offset,
        "limit": limit,
        "records": [
            {
                "accountId": a,
                "orderId": o,
                **reconcile_order(
                    order_entries=entries,
                    order_captured_at=order_at,
                    detail_payload={"orderEntries": details}
                    if details is not None
                    else None,
                    detail_captured_at=detail_at,
                    cards=cards[a, o],
                    card_order_issues=issues.get((a, o)),
                ),
            }
            for a, o, entries, order_at, details, detail_at in rows
        ],
    }


def detail(session: Session, account: str, refund: str) -> dict | None:
    snapshot(session)
    row = session.execute(
        select(R, O.status_label, O.gmt_create, O.id, D.id)
        .outerjoin(
            O,
            and_(
                O.account_id == R.account_id, O.order_id == R.order_id, R.order_id != ""
            ),
        )
        .outerjoin(
            D,
            and_(
                D.account_id == R.account_id, D.order_id == R.order_id, R.order_id != ""
            ),
        )
        .where(R.account_id == account, R.refund_id == refund)
    ).one_or_none()
    if not row:
        return None
    r, status, ordered, header, details = row
    related = []
    if r.order_id:
        related = [
            {"refundId": i, "titleType": t, "capturedAt": stamp(at)}
            for i, t, at in session.execute(
                select(R.refund_id, R.title_type, R.captured_at)
                .where(R.account_id == account, R.order_id == r.order_id, R.id != r.id)
                .order_by(R.captured_at.desc().nulls_last(), R.id.desc())
            )
        ]
    return {
        "record": {
            **record(r, len(related) + 1 if r.order_id else 0),
            "detailUrl": link(r.detail_url),
        },
        "order": {
            "statusLabel": status,
            "orderedAt": stamp(ordered),
            "hasDetail": details is not None,
        }
        if header is not None or details is not None
        else None,
        "related": related,
    }


def logs(session: Session, now: datetime, account: str | None, limit: int) -> dict:
    ctx = L.context
    raw = ctx["server_received_at"].astext
    received = case(
        (
            and_(
                raw.op("~")(r"^[0-9]{4}-.*(Z|[+-][0-9]{2}:[0-9]{2})$"),
                func.pg_input_is_valid(raw, "timestamptz"),
            ),
            cast(raw, DateTime(timezone=True)),
        ),
        else_=None,
    )
    stmt = select(
        L.seller_id,
        L.occurred_at,
        received,
        ctx["rows_written"].astext,
        ctx["parse_error_class"].astext,
    ).where(L.plugin_name == "alibaba-sync", ctx["domain"].astext == "refund_list")
    if account is not None:
        stmt = stmt.where(L.seller_id == account)
    events = []
    for seller, captured, at, written, error in session.execute(
        stmt.order_by(received.desc().nulls_last(), L.id.desc()).limit(limit)
    ):
        n = number(written)
        result = (
            "parseError"
            if error
            else "unknown"
            if n is None
            else "processed"
            if n
            else "empty"
        )
        events.append(
            {
                "accountId": seller,
                "capturedAt": stamp(captured),
                "receivedAt": stamp(at),
                "rowsWritten": n,
                "result": result,
            }
        )
    return {"asOf": stamp(now), "events": events}
