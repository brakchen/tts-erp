from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2._common import error_response, ok_response, request_id
from tts_erp_v2.plugin.alibaba import refund_queries as queries
from tts_erp_v2.plugin.alibaba.procurement_coverage import PROCUREMENT_CATEGORIES
from tts_erp_v2.plugin.alibaba.procurement_coverage import (
    procurement_coverage as procurement_coverage_query,
)


def require_session(request: Request) -> None:
    scope = request.scope
    if (
        scope.get("auth_method") != "cookie"
        or not scope.get("user_id")
        or "page:alibaba-refunds" not in (scope.get("user_pages") or ())
    ):
        raise HTTPException(403, "需要 1688 退款核对页面权限")


router = APIRouter(
    prefix="/v2/alibaba/refunds",
    tags=["alibaba-refunds"],
    dependencies=[Depends(require_session)],
)
Db = Annotated[Session, Depends(get_session)]
Account = Annotated[
    str | None, Query(alias="accountId", min_length=1, max_length=128, pattern=r"\S")
]


def clock() -> datetime:
    return datetime.now(UTC)


@router.get("")
def listing(
    request: Request,
    session: Db,
    account: Account = None,
    scope: Literal["today", "older", "all"] = "today",
    q: str = "",
    title: Annotated[str | None, Query(alias="titleType", max_length=100)] = None,
    multiple: Annotated[bool, Query(alias="multipleOnly")] = False,
    pickup: Annotated[
        str | None, Query(alias="pickupDate", pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    ] = None,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> JSONResponse:
    try:
        day = date.fromisoformat(pickup) if pickup else None
        if len(q.strip()) > 100:
            raise ValueError
    except ValueError:
        return error_response(
            status=422,
            code="INVALID_FILTER",
            message="关键词或取件日期无效",
            request_id=request_id(request),
        )
    return ok_response(
        request_id=request_id(request),
        data=queries.listing(
            session,
            clock(),
            account,
            scope,
            q.strip(),
            title,
            multiple,
            day,
            offset,
            limit,
        ),
    )


@router.get("/reconciliation")
def reconciliation(
    request: Request,
    session: Db,
    account: Account = None,
    order: Annotated[
        str | None, Query(alias="orderId", min_length=1, max_length=128, pattern=r"\S")
    ] = None,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> JSONResponse:
    """按采购账号和订单核对商品行、详情退款件数及售后卡片。"""
    return ok_response(
        request_id=request_id(request),
        data=queries.reconciliation(session, clock(), account, order, offset, limit),
    )


@router.get("/procurement-coverage")
def procurement_coverage_view(
    request: Request,
    session: Db,
    shop_pk: Annotated[int | None, Query(alias="shopPk", gt=0)] = None,
    category: Annotated[str | None, Query(max_length=64)] = None,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> JSONResponse:
    """按平台与履约事实分类目标订单的采购覆盖。"""
    if category is not None and category not in PROCUREMENT_CATEGORIES:
        return error_response(
            status=422,
            code="INVALID_CATEGORY",
            message="采购覆盖分类无效",
            request_id=request_id(request),
        )
    return ok_response(
        request_id=request_id(request),
        data=procurement_coverage_query(
            session,
            clock(),
            shop_pk=shop_pk,
            category=category,
            offset=offset,
            limit=limit,
        ),
    )


@router.get("/detail")
def detail(
    request: Request,
    session: Db,
    account: Annotated[
        str, Query(alias="accountId", min_length=1, max_length=128, pattern=r"\S")
    ],
    refund: Annotated[
        str, Query(alias="refundId", min_length=1, max_length=128, pattern=r"\S")
    ],
) -> JSONResponse:
    as_of = clock()
    data = queries.detail(session, account, refund)
    if data is None:
        return error_response(
            status=404,
            code="NOT_FOUND",
            message="未找到退款记录",
            request_id=request_id(request),
        )
    response = ok_response(request_id=request_id(request), data=data)
    response.headers["X-Refund-As-Of"] = as_of.isoformat()
    return response


@router.get("/logs")
def logs(
    request: Request,
    session: Db,
    account: Account = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> JSONResponse:
    return ok_response(
        request_id=request_id(request),
        data=queries.logs(session, clock(), account, limit),
    )
