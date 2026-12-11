"""HTTP wire adapter for the 售后管理 page (read-only).

Endpoints:
- GET  /v2/after-sales/cases      — filtered, paginated case list with lines
- GET  /v2/after-sales/statuses   — distinct statuses per case_type (filter hints)

Both are page-bound data APIs: access resolves to ``page:after-sales`` via
``accounts/pages.py required_page_permission`` (``/v2/after-sales*`` mapping).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.reporting.after_sales import (
    AfterSalesQuery,
    list_after_sales_cases,
    list_after_sales_statuses,
)

router = APIRouter(prefix="/v2/after-sales", tags=["after-sales"])


class _CamelModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class AfterSalesLineOut(_CamelModel):
    external_case_line_id: str | None = Field(alias="externalCaseLineId")
    quantity: Decimal | None
    refund_amount: Decimal | None = Field(alias="refundAmount")
    currency: str | None
    product_name: str | None = Field(alias="productName")
    variant_name: str | None = Field(alias="variantName")
    should_replenish_stock: bool | None = Field(alias="shouldReplenishStock")


class AfterSalesCaseOut(_CamelModel):
    case_pk: int = Field(alias="casePk")
    external_case_id: str = Field(alias="externalCaseId")
    shop_pk: int = Field(alias="shopPk")
    order_pk: int = Field(alias="orderPk")
    order_id: str = Field(alias="orderId")
    case_type: str = Field(alias="caseType")
    status: str | None
    reason_code: str | None = Field(alias="reasonCode")
    reason_text: str | None = Field(alias="reasonText")
    refund_amount: Decimal | None = Field(alias="refundAmount")
    currency: str | None
    created_at_source: datetime | None = Field(alias="createdAtSource")
    updated_at_source: datetime | None = Field(alias="updatedAtSource")
    lines: list[AfterSalesLineOut]


class AfterSalesPageOut(_CamelModel):
    items: list[AfterSalesCaseOut]
    total: int
    limit: int
    offset: int


class AfterSalesStatusesOut(_CamelModel):
    statuses_by_case_type: dict[str, list[str]] = Field(alias="statusesByCaseType")


def _iso_to_datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "INVALID_DATETIME", "message": f"invalid ISO datetime: {value}"},
        ) from exc


@router.get("/cases", response_model=AfterSalesPageOut)
def get_after_sales_cases(
    session: Session = Depends(get_session),  # noqa: B008
    shop_pk: int | None = Query(default=None, alias="shopPk", ge=1),
    case_type: str | None = Query(default=None, alias="caseType", max_length=30),
    status_: str | None = Query(default=None, alias="status", max_length=60),
    reason_search: str | None = Query(default=None, alias="reasonSearch", max_length=100),
    order_id_search: str | None = Query(default=None, alias="orderIdSearch", max_length=40),
    created_from: str | None = Query(default=None, alias="createdFrom", max_length=40),
    created_to: str | None = Query(default=None, alias="createdTo", max_length=40),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> AfterSalesPageOut:
    try:
        page = list_after_sales_cases(
            session,
            AfterSalesQuery(
                shop_pk=shop_pk,
                case_type=case_type,
                status=status_,
                reason_search=reason_search,
                order_id_search=order_id_search,
                created_from=_iso_to_datetime(created_from),
                created_to=_iso_to_datetime(created_to),
                limit=limit,
                offset=offset,
            ),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "INVALID_CASE_TYPE", "message": str(exc)},
        ) from exc
    return AfterSalesPageOut(
        items=[
            AfterSalesCaseOut(
                casePk=item.case_pk,
                externalCaseId=item.external_case_id,
                shopPk=item.shop_pk,
                orderPk=item.order_pk,
                orderId=item.order_id,
                caseType=item.case_type,
                status=item.status,
                reasonCode=item.reason_code,
                reasonText=item.reason_text,
                refundAmount=item.refund_amount,
                currency=item.currency,
                createdAtSource=item.created_at_source,
                updatedAtSource=item.updated_at_source,
                lines=[
                    AfterSalesLineOut(
                        externalCaseLineId=line.external_case_line_id,
                        quantity=line.quantity,
                        refundAmount=line.refund_amount,
                        currency=line.currency,
                        productName=line.product_name,
                        variantName=line.variant_name,
                        shouldReplenishStock=line.should_replenish_stock,
                    )
                    for line in item.lines
                ],
            )
            for item in page.items
        ],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/statuses", response_model=AfterSalesStatusesOut)
def get_after_sales_statuses(
    session: Session = Depends(get_session),  # noqa: B008
) -> AfterSalesStatusesOut:
    return AfterSalesStatusesOut(statusesByCaseType=list_after_sales_statuses(session))
