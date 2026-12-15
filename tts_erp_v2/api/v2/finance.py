"""Session-only finance center reads."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.finance.queries import Scope, build
from tts_erp_v2.api.deps import SessionDep
from tts_erp_v2.commerce.shop_access import authorized_shop_clause

VN = timezone(timedelta(hours=7))
Coverage = Literal["NO_SHOPS", "NO_ROWS", "PARTIAL", "OBSERVED"]


class Shop(BaseModel):
    shopPk: str
    label: str


class Bootstrap(BaseModel):
    asOf: datetime
    today: date
    latestBillDay: date | None
    shops: list[Shop]
    currencies: list[str]
    coverage: Coverage


def require_finance(request: Request) -> None:
    grant = request.scope.get("access_grant")
    if not grant or not grant.user or "page:finance" not in grant.user.pages:
        raise HTTPException(403, "无财务权限")


router = APIRouter(
    prefix="/v2/finance", tags=["finance"], dependencies=[Depends(require_finance)]
)


def coverage(selected: int, observed: int, unverified: bool) -> Coverage:
    if not selected:
        return "NO_SHOPS"
    if not observed:
        return "NO_ROWS"
    if observed < selected or unverified:
        return "PARTIAL"
    return "OBSERVED"


def visible_shops(session: Session) -> list[Shop]:
    rows = session.execute(
        text(f"""
        SELECT s.id, coalesce(nullif(trim(s.shop_code),''),cast(s.id as text)) AS label
        FROM commerce.shops s
        WHERE s.platform='tiktok' AND {authorized_shop_clause("s")}
        ORDER BY s.id
    """)
    )
    return [Shop(shopPk=str(row.id), label=row.label) for row in rows]


@router.get("/bootstrap")
def bootstrap(request: Request, response: Response, session: SessionDep) -> Bootstrap:
    if request.query_params:
        raise HTTPException(422, "不支持查询参数")
    response.headers["Cache-Control"] = "private, no-store"
    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    now = (
        session.execute(text("SELECT transaction_timestamp()"))
        .scalar_one()
        .astimezone(UTC)
    )
    shops = visible_shops(session)
    result = Bootstrap(
        asOf=now,
        today=now.astimezone(VN).date(),
        shops=shops,
        currencies=[],
        latestBillDay=None,
        coverage="NO_SHOPS",
    )
    if not shops:
        return result
    scope = Scope(tuple(int(s.shopPk) for s in shops), as_of=now)
    payouts, params = build("payouts", scope)
    bills, bill_params = build("statements", scope)
    row = session.execute(
        text(f"""
        WITH facts AS (
            SELECT shop_pk, currency, settlement_currency, NULL::timestamptz AS bill_time,
                   false AS unverified FROM ({payouts}) p
            UNION ALL
            SELECT shop_pk, currency, NULL, statement_time, NOT details_verified FROM ({bills}) b
        )
        SELECT count(distinct shop_pk) AS observed, bool_or(unverified) AS pending,
               max(bill_time) AS latest, array_agg(distinct currency) AS currencies,
               array_agg(distinct settlement_currency) AS settlement
        FROM facts
    """),
        {**params, **bill_params},
    ).one()
    result.coverage = coverage(len(shops), row.observed, bool(row.pending))
    result.currencies = sorted(
        {c for group in (row.currencies, row.settlement) for c in group or [] if c}
    )
    if row.latest:
        result.latestBillDay = row.latest.astimezone(VN).date()
    return result
