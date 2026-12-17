"""Session-only finance center reads."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.finance.queries import Scope, build
from tts_erp_v2.api.deps import SessionDep
from tts_erp_v2.commerce.shop_access import authorized_shop_clause

from . import finance_models as models
from .finance_models import Shop

VN = timezone(timedelta(hours=7))
Coverage = Literal["NO_SHOPS", "NO_ROWS", "PARTIAL", "OBSERVED"]


class Bootstrap(BaseModel):
    fxSnapshotId: str | None = None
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
        SELECT s.id, coalesce(nullif(trim(s.shop_alias),''),nullif(trim(s.account_name),''),
            nullif(trim(s.shop_code),''),cast(s.id as text)) AS label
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
    from sqlalchemy import select

    from tts_erp_v2.db.models import ExchangeRateSnapshot
    from tts_erp_v2.fx.rates import DEFAULT_BASE_CODE

    snapshot_id = session.scalar(
        select(ExchangeRateSnapshot.id)
        .where(ExchangeRateSnapshot.base_code == DEFAULT_BASE_CODE)
        .order_by(ExchangeRateSnapshot.id.desc())
        .limit(1)
    )
    result.fxSnapshotId = str(snapshot_id) if snapshot_id else None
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
               max(bill_time) AS latest, array_agg(distinct cast(currency as text)) AS currencies,
               array_agg(distinct cast(settlement_currency as text)) AS settlement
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


@router.get("/overview", response_model=models.Overview)
def overview(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.OverviewParams, Query()],
) -> dict:
    return read("overview", request, response, session, params)


@router.get("/payouts", response_model=models.PayoutList)
def payouts(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.PayoutsParams, Query()],
) -> dict:
    return read("payouts", request, response, session, params)


@router.get("/statements", response_model=models.StatementList)
def statements(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.StatementsParams, Query()],
) -> dict:
    return read("statements", request, response, session, params)


@router.get("/payout", response_model=models.PayoutDetail)
def payout(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.PayoutParams, Query()],
) -> dict:
    return read("payout", request, response, session, params)


@router.get("/statement", response_model=models.StatementDetail)
def statement(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.StatementParams, Query()],
) -> dict:
    return read("statement", request, response, session, params)


@router.get("/transaction", response_model=models.TransactionDetail)
def transaction(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.TransactionParams, Query()],
) -> dict:
    return read("transaction", request, response, session, params)


@router.get("/lookup", response_model=models.HitList)
def lookup(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.LookupParams, Query()],
) -> dict:
    return read("lookup", request, response, session, params)


@router.get("/orders", response_model=models.OrderList)
def orders(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.OrdersParams, Query()],
) -> dict:
    return read("orders", request, response, session, params)


@router.get("/order", response_model=models.OrderDetail)
def order(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.OrderParams, Query()],
) -> dict:
    return read("order", request, response, session, params)


@router.get("/transactions", response_model=models.TransactionList)
def transactions(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.TransactionsParams, Query()],
) -> dict:
    return read("transactions", request, response, session, params)


@router.get("/components", response_model=models.ComponentList)
def components(
    request: Request,
    response: Response,
    session: SessionDep,
    params: Annotated[models.ComponentsParams, Query()],
) -> dict:
    return read("components", request, response, session, params)


def read(
    resource: str,
    request: Request,
    response: Response,
    session: Session,
    params: BaseModel,
) -> dict:
    from tts_erp_v2.analytics.finance.center import DEFAULT, Reader

    response.headers["Cache-Control"] = "private, no-store"
    q = params.model_dump(exclude_none=True)
    q["resource"] = resource
    if any(len(request.query_params.getlist(k)) != 1 for k in request.query_params):
        raise HTTPException(422, "重复参数")
    parents = {"payout_id", "statement_id"}.intersection(q)
    if parents:
        if "shop_pk" not in q:
            raise HTTPException(422, "父级筛选必须指定店铺")
        if len(parents) > 1:
            raise HTTPException(422, "打款和账单筛选不能同时使用")
    if isinstance(params, models.WindowParams):
        if params.all_time:
            if "start" in q or "end" in q:
                raise HTTPException(422, "全部日期不能同时指定起止日期")
        elif "start" not in q or "end" not in q:
            raise HTTPException(422, "请选择起止日期或全部")
    if "start" in q:
        if not 0 <= (q["end"] - q["start"]).days < 93 or q["end"] == date.max:
            raise HTTPException(422, "日期范围须为 1–93 天")
        q["lo"] = datetime.combine(q["start"], datetime.min.time(), VN)
        q["hi"] = datetime.combine(
            q["end"] + timedelta(days=1), datetime.min.time(), VN
        )
    if (
        resource == "transactions"
        and "component_code" not in q
        and ("nonzero" in q or q.get("sort") == "selectedAmount")
    ):
        raise HTTPException(422, "请指定金额项")
    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    if (
        not q["as_of"].tzinfo
        or q["as_of"]
        > session.execute(text("SELECT transaction_timestamp()")).scalar_one()
    ):
        raise HTTPException(422, "无效截点")
    shops = {int(s.shopPk): s for s in visible_shops(session)}
    if "shop_pk" in q:
        pk = int(q["shop_pk"])
        if pk > 9223372036854775807:
            raise HTTPException(422, "无效店铺")
        if pk not in shops:
            raise HTTPException(404, "记录不可见")
        shops = {pk: shops[pk]}
    if not shops:
        raise HTTPException(404, "暂无可用店铺")
    reader = Reader(session, shops, q, request.scope["access_grant"].user.user_id)
    meta, pending = reader.metadata()
    meta["coverage"] = coverage(len(shops), meta["observedShops"], pending)
    if resource == "overview":
        result = reader.overview()
    elif resource == "lookup":
        result = reader.lookup()
    elif resource in DEFAULT:
        result = reader.listing(resource)
    else:
        result = reader.detail(resource)
        meta["currency"] = (
            result["item"].get("settlementCurrency") or result["item"]["currency"]
        )
    if q.get("display_currency") == "CNY":
        from tts_erp_v2.analytics.finance.display import display_cny
        from tts_erp_v2.fx.rates import load_rate_map

        snapshot = q.get("fx_snapshot_id")
        rates = load_rate_map(session, snapshot_id=snapshot) if snapshot != 0 else None
        display_cny(result, meta, rates)
    return dict(meta=meta, **result)
