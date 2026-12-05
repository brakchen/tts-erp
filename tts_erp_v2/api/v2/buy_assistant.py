"""/v2/buy-assistant/* — buy-assistant 插件（妙手 ERP 采购助手）接入。

「退款管理」tab 的后台留存：
- GET    /refunds                列表（按创建时间倒序）
- POST   /refunds                批量添加（按订单号幂等去重）
- PATCH  /refunds/{order_no}     勾选/取消「已退货」
- DELETE /refunds/{order_no}     删除一条记录

「支揽率」供应商台账（1688 图搜结果页）：
- GET    /suppliers              按店铺名批量查询（查到的直接展示，不再点按钮）
- POST   /suppliers              上报详情页 shopcard 数据，按稳定卖家身份 upsert
                                 （有数字 userId 用 user:<userId>，否则 member:<登录名>）；
                                 zhil_rate / shop_name / shop_data 变化时写日志

全站共享一份列表：ERP 数据查看页（cookie 会话）与插件（API key）读写
同一份台账，created_by 记录创建者（会话用户名或 key 哈希前缀）用于展示溯源。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2._common import audit_and_error as _audit_and_error
from tts_erp_v2.api.v2._common import key_prefix as _key_prefix
from tts_erp_v2.api.v2._common import log_event as _log_event
from tts_erp_v2.api.v2._common import ok_response as _ok_response
from tts_erp_v2.api.v2._common import request_id as _request_id
from tts_erp_v2.db.models.plugin import BuyAssistantRefund, BuyAssistantSupplier
from tts_erp_v2.plugin.buy_assistant import (
    RefundRecordIn,
    SupplierRecordIn,
    add_refunds,
    delete_refund,
    list_refunds,
    list_suppliers_by_names,
    set_returned,
    upsert_suppliers,
)

log = logging.getLogger("tts_erp_v2.buy_assistant")

router = APIRouter(prefix="/v2/buy-assistant", tags=["buy-assistant"])

MAX_RECORDS_PER_POST = 500
MAX_LIST_LIMIT = 5000


# ─── Pydantic Models ─────────────────────────────────────────────────


class RefundRecordInBody(BaseModel):
    order_no: str = Field(min_length=1, max_length=64, alias="orderNo")
    returned: bool = False
    source: Literal["hook", "manual"] = "manual"
    created_at: datetime | None = Field(default=None, alias="createdAt")

    @field_validator("order_no")
    @classmethod
    def _order_no_must_be_non_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("orderNo must be non-blank")
        return v

    @field_validator("created_at")
    @classmethod
    def _created_at_must_be_aware(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            raise ValueError(
                "createdAt must include a timezone (use ISO-8601 with 'Z' or '+00:00')"
            )
        return v


class RefundAddRequest(BaseModel):
    records: list[RefundRecordInBody] = Field(min_length=1, max_length=MAX_RECORDS_PER_POST)


class RefundPatchRequest(BaseModel):
    returned: bool


# ─── Helpers ─────────────────────────────────────────────────────────


def _created_by(request: Request) -> str:
    """创建者标识：cookie 会话取用户名，API key 取哈希前缀（信息性字段）。"""
    username = request.scope.get("username")
    if isinstance(username, str) and username:
        return f"user:{username}"
    prefix = _key_prefix(request)
    return f"key:{prefix}" if prefix else ""


def _record_out(row: BuyAssistantRefund) -> dict[str, Any]:
    return {
        "orderNo": row.order_no,
        "returned": row.returned,
        "source": row.source,
        "createdBy": row.created_by,
        "createdAt": row.created_at.isoformat(),
        "updatedAt": row.updated_at.isoformat(),
    }


def _commit_or_500(
    sess: Session, *, request_id: str, key_prefix: str | None, method: str, path: str
) -> JSONResponse | None:
    try:
        sess.commit()
    except SQLAlchemyError:
        log.exception("buy-assistant refunds persistence failed path=%s", path)
        return _audit_and_error(
            request_id=request_id,
            status=500,
            code="INTERNAL_ERROR",
            message="persistence failed",
            key_prefix=key_prefix,
            method=method,
            path=path,
            logger=log,
        )
    return None


# ─── Endpoints ───────────────────────────────────────────────────────


@router.get("/refunds")
def get_refunds(
    request: Request,
    limit: int = Query(default=1000, ge=1, le=MAX_LIST_LIMIT),
    sess: Session = Depends(get_session),  # noqa: B008
) -> JSONResponse:
    request_id = _request_id(request)
    rows = list_refunds(sess, limit=limit)
    return _ok_response(
        request_id=request_id,
        data={"records": [_record_out(r) for r in rows]},
    )


@router.post("/refunds")
def post_refunds(
    request: Request,
    body: RefundAddRequest,
    sess: Session = Depends(get_session),  # noqa: B008
) -> JSONResponse:
    """批量添加退款记录；已存在的订单号跳过且不覆盖其状态。"""
    request_id = _request_id(request)
    key_prefix = _key_prefix(request)
    path = "/v2/buy-assistant/refunds"

    result = add_refunds(
        sess,
        created_by=_created_by(request),
        records=[
            RefundRecordIn(
                order_no=r.order_no,
                returned=r.returned,
                source=r.source,
                created_at=r.created_at,
            )
            for r in body.records
        ],
    )
    err = _commit_or_500(sess, request_id=request_id, key_prefix=key_prefix, method="POST", path=path)
    if err is not None:
        return err

    _log_event(
        logger=log,
        level=logging.INFO,
        request_id=request_id,
        key_prefix=key_prefix,
        method="POST",
        path=path,
        status=200,
        records_in=len(body.records),
        records_ok=len(result.added),
        records_rej=len(result.existing),
    )
    return _ok_response(
        request_id=request_id,
        data={"added": result.added, "existing": result.existing},
    )


@router.patch("/refunds/{order_no}")
def patch_refund(
    order_no: str,
    request: Request,
    body: RefundPatchRequest,
    sess: Session = Depends(get_session),  # noqa: B008
) -> JSONResponse:
    request_id = _request_id(request)
    key_prefix = _key_prefix(request)
    path = f"/v2/buy-assistant/refunds/{order_no}"

    row = set_returned(sess, order_no=order_no, returned=body.returned)
    if row is None:
        return _audit_and_error(
            request_id=request_id,
            status=404,
            code="NOT_FOUND",
            message=f"refund record not found: {order_no}",
            key_prefix=key_prefix,
            method="PATCH",
            path=path,
            logger=log,
        )
    err = _commit_or_500(sess, request_id=request_id, key_prefix=key_prefix, method="PATCH", path=path)
    if err is not None:
        return err
    return _ok_response(request_id=request_id, data={"record": _record_out(row)})


@router.delete("/refunds/{order_no}")
def delete_refund_endpoint(
    order_no: str,
    request: Request,
    sess: Session = Depends(get_session),  # noqa: B008
) -> JSONResponse:
    request_id = _request_id(request)
    key_prefix = _key_prefix(request)
    path = f"/v2/buy-assistant/refunds/{order_no}"

    deleted = delete_refund(sess, order_no=order_no)
    if not deleted:
        return _audit_and_error(
            request_id=request_id,
            status=404,
            code="NOT_FOUND",
            message=f"refund record not found: {order_no}",
            key_prefix=key_prefix,
            method="DELETE",
            path=path,
            logger=log,
        )
    err = _commit_or_500(sess, request_id=request_id, key_prefix=key_prefix, method="DELETE", path=path)
    if err is not None:
        return err
    return _ok_response(request_id=request_id, data={"deleted": True})


# ─── 支揽率供应商台账 ────────────────────────────────────────────────

MAX_SUPPLIER_NAMES_PER_QUERY = 200


class SupplierRecordInBody(BaseModel):
    """一条供应商上报。

    稳定身份：有数字 sellerUserId 用 user:<userId>，否则用 member:<sellerMemberId>。
    sellerMemberId 是上报原始串（b2b-... 或店铺登录名），必填；sellerUserId 可空。
    老客户端只带 sellerUserId 时沿用它作为 sellerMemberId。
    """

    seller_user_id: str | None = Field(default=None, max_length=64, alias="sellerUserId")
    seller_member_id: str | None = Field(default=None, max_length=128, alias="sellerMemberId")
    shop_name: str = Field(min_length=1, max_length=128, alias="shopName")
    offer_id: str | None = Field(default=None, max_length=64, alias="offerId")
    zhil_rate: str = Field(min_length=1, max_length=32, alias="zhilRate")
    shop_data: list[dict[str, Any]] | None = Field(default=None, alias="shopData")

    @field_validator("seller_user_id")
    @classmethod
    def _user_id_must_be_digits(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if not v.isdigit():
            raise ValueError("sellerUserId must be digits")
        return v

    @model_validator(mode="after")
    def _identity_present(self) -> SupplierRecordInBody:
        member = (self.seller_member_id or "").strip()
        if member:
            self.seller_member_id = member
            return self
        if not self.seller_user_id:
            raise ValueError("sellerMemberId or sellerUserId is required")
        self.seller_member_id = self.seller_user_id
        return self

    @field_validator("shop_name")
    @classmethod
    def _shop_name_must_be_non_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("shopName must be non-blank")
        return v


class SupplierUpsertRequest(BaseModel):
    records: list[SupplierRecordInBody] = Field(min_length=1, max_length=MAX_RECORDS_PER_POST)


def _supplier_out(row: BuyAssistantSupplier) -> dict[str, Any]:
    return {
        "sellerUserId": row.seller_user_id,
        "sellerMemberId": row.seller_member_id,
        "shopName": row.shop_name,
        "lastOfferId": row.last_offer_id,
        "zhilRate": row.zhil_rate,
        "shopData": row.shop_data,
        "createdBy": row.created_by,
        "createdAt": row.created_at.isoformat(),
        "updatedAt": row.updated_at.isoformat(),
    }


@router.get("/suppliers")
def get_suppliers(
    request: Request,
    names: Annotated[
        list[str] | None, Query(max_length=MAX_SUPPLIER_NAMES_PER_QUERY)
    ] = None,
    sess: Session = Depends(get_session),  # noqa: B008
) -> JSONResponse:
    """按店铺名批量查询；插件图搜页查到的直接展示支揽率，不再点按钮。"""
    request_id = _request_id(request)
    deduped: list[str] = []
    seen: set[str] = set()
    for n in names or []:
        name = n.strip()
        if name and name not in seen:
            seen.add(name)
            deduped.append(name)
    rows = list_suppliers_by_names(sess, names=deduped)
    return _ok_response(
        request_id=request_id,
        data={"records": [_supplier_out(r) for r in rows]},
    )


@router.post("/suppliers")
def post_suppliers(
    request: Request,
    body: SupplierUpsertRequest,
    sess: Session = Depends(get_session),  # noqa: B008
) -> JSONResponse:
    """上报供应商 shopcard 数据；按稳定卖家身份 upsert，值变化写日志。

    结果列表元素为该记录的数字 sellerUserId；登录名身份没有数字 id，回退
    sellerMemberId。
    """
    request_id = _request_id(request)
    key_prefix = _key_prefix(request)
    path = "/v2/buy-assistant/suppliers"

    result = upsert_suppliers(
        sess,
        created_by=_created_by(request),
        records=[
            SupplierRecordIn(
                seller_user_id=r.seller_user_id,
                seller_member_id=r.seller_member_id or r.seller_user_id or "",
                shop_name=r.shop_name,
                offer_id=r.offer_id,
                zhil_rate=r.zhil_rate,
                shop_data=r.shop_data,
            )
            for r in body.records
        ],
    )
    err = _commit_or_500(sess, request_id=request_id, key_prefix=key_prefix, method="POST", path=path)
    if err is not None:
        return err

    _log_event(
        logger=log,
        level=logging.INFO,
        request_id=request_id,
        key_prefix=key_prefix,
        method="POST",
        path=path,
        status=200,
        records_in=len(body.records),
        records_ok=len(result.created) + len(result.updated),
    )
    return _ok_response(
        request_id=request_id,
        data={
            "created": result.created,
            "updated": result.updated,
            "unchanged": result.unchanged,
            "logged": result.logged,
        },
    )
