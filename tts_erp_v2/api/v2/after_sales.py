"""HTTP wire adapter for the 售后管理 page.

Endpoints:
- GET  /v2/after-sales/cases                    — filtered, paginated case list
- GET  /v2/after-sales/statuses                 — distinct statuses (filter hints)
- POST /v2/after-sales/cases/{casePk}/handled   — human handled annotation

All are page-bound data APIs: access resolves to ``page:after-sales`` via
``accounts/pages.py required_page_permission`` (``/v2/after-sales*`` mapping);
the POST additionally requires the readwrite role (``access/_policy.py``).
The handled annotation touches only ``handled_at``/``handled_by`` — never the
synced source facts.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import caller_key_hash, get_session
from tts_erp_v2.api.v2.after_sales_analysis import router as analysis_router
from tts_erp_v2.api.v2.commerce import _resolve_mirror_url
from tts_erp_v2.db.models import Case
from tts_erp_v2.reporting.after_sales import (
    AfterSalesQuery,
    list_after_sales_cases,
    list_after_sales_statuses,
    set_case_handled,
)
from tts_erp_v2.reporting.after_sales_reason_labels import load_reason_labels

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
    spu_id: str | None = Field(alias="spuId")
    # Renderable product image: MinIO mirror URL when the mirror job has
    # covered the SPU, else the order-line CDN snapshot. None when neither
    # exists (frontend shows a fallback).
    image_url: str | None = Field(alias="imageUrl")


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
    # 中文转译标签（运行配置 after_sales.reason_labels.v1，按 reasonCode 精确
    # 匹配）；未收录时为 None，前端回退展示英文原文。
    reason_label_zh: str | None = Field(alias="reasonLabelZh")
    refund_amount: Decimal | None = Field(alias="refundAmount")
    currency: str | None
    created_at_source: datetime | None = Field(alias="createdAtSource")
    updated_at_source: datetime | None = Field(alias="updatedAtSource")
    handled_at: datetime | None = Field(alias="handledAt")
    handled_by: str | None = Field(alias="handledBy")
    lines: list[AfterSalesLineOut]


class AfterSalesPageOut(_CamelModel):
    items: list[AfterSalesCaseOut]
    total: int
    limit: int
    offset: int


class AfterSalesStatusesOut(_CamelModel):
    statuses_by_case_type: dict[str, list[str]] = Field(alias="statusesByCaseType")


class CaseHandledIn(_CamelModel):
    handled: bool


class CaseHandledOut(_CamelModel):
    case_pk: int = Field(alias="casePk")
    handled: bool
    handled_at: datetime | None = Field(alias="handledAt")
    handled_by: str | None = Field(alias="handledBy")


def _iso_to_datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "INVALID_DATETIME",
                "message": f"invalid ISO datetime: {value}",
            },
        ) from exc


@router.get("/cases", response_model=AfterSalesPageOut)
def get_after_sales_cases(
    session: Session = Depends(get_session),  # noqa: B008
    shop_pk: int | None = Query(default=None, alias="shopPk", ge=1),
    case_type: str | None = Query(default=None, alias="caseType", max_length=30),
    status_: str | None = Query(default=None, alias="status", max_length=60),
    spu_pk: int | None = Query(None, alias="spuPk", ge=1),
    sku: str | None = Query(None, alias="spuIdSearch"),
    case_no: str | None = Query(None, alias="externalCaseId"),
    group_key: str | None = Query(None, alias="reasonGroup"),
    reason_search: str | None = Query(
        default=None, alias="reasonSearch", max_length=100
    ),
    order_id_search: str | None = Query(
        default=None, alias="orderIdSearch", max_length=40
    ),
    created_from: str | None = Query(default=None, alias="createdFrom", max_length=40),
    created_to: str | None = Query(default=None, alias="createdTo", max_length=40),
    handled: bool | None = Query(default=None, alias="handled"),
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
                spu_pk=spu_pk,
                spu_search=sku,
                case_no=case_no,
                reason_group=group_key,
                reason_search=reason_search,
                order_id_search=order_id_search,
                created_from=_iso_to_datetime(created_from),
                created_to=_iso_to_datetime(created_to),
                handled=handled,
                limit=limit,
                offset=offset,
            ),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "INVALID_CASE_TYPE", "message": str(exc)},
        ) from exc
    reason_labels = load_reason_labels(session)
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
                reasonLabelZh=reason_labels.get(item.reason_code)
                if item.reason_code
                else None,
                refundAmount=item.refund_amount,
                currency=item.currency,
                createdAtSource=item.created_at_source,
                updatedAtSource=item.updated_at_source,
                handledAt=item.handled_at,
                handledBy=item.handled_by,
                lines=[
                    AfterSalesLineOut(
                        externalCaseLineId=line.external_case_line_id,
                        quantity=line.quantity,
                        refundAmount=line.refund_amount,
                        currency=line.currency,
                        productName=line.product_name,
                        variantName=line.variant_name,
                        shouldReplenishStock=line.should_replenish_stock,
                        spuId=line.spu_id,
                        imageUrl=_resolve_mirror_url(line.mirror_object_key)
                        or line.image_url_snapshot,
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


@router.post("/cases/{case_pk}/handled", response_model=CaseHandledOut)
def post_case_handled(
    case_pk: int,
    body: CaseHandledIn,
    session: Session = Depends(get_session),  # noqa: B008
    key_hash: str | None = Depends(caller_key_hash),
) -> CaseHandledOut:
    """人工标注案例已处理/未处理；已处理案例退出原因告警命中。"""
    actor = f"api_key:{key_hash[:16]}" if key_hash else "browser-session"
    found = set_case_handled(
        session, case_pk=case_pk, handled=body.handled, actor=actor
    )
    if not found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "CASE_NOT_FOUND", "message": f"case {case_pk} not found"},
        )
    session.commit()
    case = session.get(Case, case_pk)
    return CaseHandledOut(
        casePk=case_pk,
        handled=body.handled,
        handledAt=case.handled_at if case else None,
        handledBy=case.handled_by if case else None,
    )


router.include_router(analysis_router)
