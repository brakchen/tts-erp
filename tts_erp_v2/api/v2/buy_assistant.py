"""/v2/buy-assistant/* — buy-assistant 插件（妙手 ERP 采购助手）接入。

「退款管理」tab 的后台留存：
- GET    /refunds                列表（按创建时间倒序）
- POST   /refunds                批量添加（按订单号幂等去重）
- PATCH  /refunds/{order_no}     勾选/取消「已退货」
- DELETE /refunds/{order_no}     删除一条记录

全站共享一份列表：ERP 数据查看页（cookie 会话）与插件（API key）读写
同一份台账，created_by 记录创建者（会话用户名或 key 哈希前缀）用于展示溯源。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2._common import audit_and_error as _audit_and_error
from tts_erp_v2.api.v2._common import key_prefix as _key_prefix
from tts_erp_v2.api.v2._common import log_event as _log_event
from tts_erp_v2.api.v2._common import ok_response as _ok_response
from tts_erp_v2.api.v2._common import request_id as _request_id
from tts_erp_v2.db.models.plugin import BuyAssistantRefund
from tts_erp_v2.plugin.buy_assistant import (
    RefundRecordIn,
    add_refunds,
    delete_refund,
    list_refunds,
    set_returned,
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
