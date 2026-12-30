"""/v2/alibaba-sync/* — alibaba-collector 插件（1688 买家订单采集）接入。

插件从 1688 mtop 网关抓取的 HTTP 响应通过此端点写入后端：
- POST /has-data: 批量查业务表存在性（插件只对缺口发请求）
- POST /backfill-plan: 按账号与游标分页返回全量历史详情缺口
- POST /backfill-results: 逐单记录补采结果、设备元数据与失败退避
- POST /dumps: wire adapter → alibaba dump intake（解析 → 幂等 upsert）

domain 语义：
- has-data: orders | order_details | refunds
- dumps:    order_list（一页订单）| order_detail（单个详情）| refund_list（一页退款单）
- 请求头：`X-Device-Id` / `X-Plugin-Instance-Id` / `X-Plugin-Version`
  分别标识逻辑设备、插件实例和当前版本，仅用于接入日志与运维识别。

接口逆向分析见 miaoshou 仓库 docs/1688-order-api.md。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import (
    AliasChoices,
    BaseModel,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2._common import audit_and_error as _audit_and_error
from tts_erp_v2.api.v2._common import collector_metadata
from tts_erp_v2.api.v2._common import key_prefix as _key_prefix
from tts_erp_v2.api.v2._common import log_event as _log_event
from tts_erp_v2.api.v2._common import ok_response as _ok_response
from tts_erp_v2.api.v2._common import request_id as _request_id
from tts_erp_v2.plugin.alibaba import (
    DumpDomain,
    DumpIntakeRequest,
    IntakeStatus,
    intake_dump,
)
from tts_erp_v2.plugin.alibaba.backfill import (
    BackfillDetailMissingError,
    backfill_plan,
    record_backfill_results,
)
from tts_erp_v2.plugin.alibaba.detail_plan import detail_plan
from tts_erp_v2.plugin.alibaba.repository import has_data_bulk

log = logging.getLogger("tts_erp_v2.alibaba_sync.ingest")

router = APIRouter(prefix="/v2/alibaba-sync", tags=["alibaba-sync"])

MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_IDS = 500
HAS_DATA_DOMAINS = {"orders", "order_details", "refunds"}
DUMP_DOMAINS = {domain.value for domain in DumpDomain}

_PATH_HAS_DATA = "/v2/alibaba-sync/has-data"
_PATH_BACKFILL_PLAN = "/v2/alibaba-sync/backfill-plan"
_PATH_BACKFILL_RESULTS = "/v2/alibaba-sync/backfill-results"
_PATH_DUMPS = "/v2/alibaba-sync/dumps"


# ─── Pydantic Models ─────────────────────────────────────────────────


class ScopeIn(BaseModel):
    accountId: str = Field(min_length=1, max_length=128)


class HasDataRequest(BaseModel):
    scope: ScopeIn
    domain: str = Field(min_length=1, max_length=32)
    ids: list[str] = Field(min_length=1, max_length=MAX_IDS)
    includeRefreshPlan: bool = False

    @field_validator("domain")
    @classmethod
    def _domain_must_be_valid(cls, v: str) -> str:
        if v not in HAS_DATA_DOMAINS:
            raise ValueError(f"domain must be one of {sorted(HAS_DATA_DOMAINS)}")
        return v

    @field_validator("ids")
    @classmethod
    def _ids_must_be_non_blank(cls, values: list[str]) -> list[str]:
        if any(not isinstance(v, str) or not v.strip() for v in values):
            raise ValueError("ids must contain non-blank strings")
        return values


class BackfillPlanRequest(BaseModel):
    scope: ScopeIn
    cursor: str = Field(default="", max_length=128)
    limit: int = Field(default=30, ge=1, le=100)


class BackfillResultIn(BaseModel):
    orderId: str = Field(min_length=1, max_length=128, pattern=r"\S")
    success: bool
    errorClass: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{0,63}$")
    message: str | None = Field(default=None, max_length=500)
    attempt: int = Field(default=1, ge=1, le=1000)

    @model_validator(mode="after")
    def _failure_has_error(self):
        if not self.success and not self.errorClass:
            raise ValueError("errorClass is required for failed backfill")
        return self


class BackfillResultsRequest(BaseModel):
    scope: ScopeIn
    results: list[BackfillResultIn] = Field(min_length=1, max_length=200)


class DumpRequestIn(BaseModel):
    params: dict[str, Any] | None = None
    body: dict[str, Any] | None = None


class DumpResponseIn(BaseModel):
    status: int
    body: dict[str, Any] | None = None


class DumpBodyIn(BaseModel):
    domain: str = Field(min_length=1, max_length=32)
    mainOrderId: str | None = Field(default=None, max_length=128)
    endpoint: str = Field(min_length=1, max_length=512)
    method: str = Field(min_length=1, max_length=16)
    request: DumpRequestIn
    response: DumpResponseIn
    createdAt: datetime = Field(
        validation_alias=AliasChoices("createdAt", "capturedAt"),
    )

    @field_validator("domain")
    @classmethod
    def _domain_must_be_valid(cls, v: str) -> str:
        if v not in DUMP_DOMAINS:
            raise ValueError(f"domain must be one of {sorted(DUMP_DOMAINS)}")
        return v

    @field_validator("createdAt")
    @classmethod
    def _created_at_must_be_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError(
                "createdAt must include a timezone (use ISO-8601 with 'Z' or '+00:00')"
            )
        return v


class DumpRequest(BaseModel):
    protocolVersion: Literal[1]
    includeWriteResult: bool = False
    requestId: str | None = Field(default=None, min_length=1, max_length=128)
    scope: ScopeIn
    dump: DumpBodyIn


# ─── Helpers ──────────────────────────────────────────────────────────


async def _raw_body(request: Request) -> bytes:
    return await request.body()


# ─── has-data endpoint ───────────────────────────────────────────────


@router.post("/has-data")
def post_has_data(
    request: Request,
    body_bytes: bytes = Depends(_raw_body),
    sess: Session = Depends(get_session),  # noqa: B008
) -> JSONResponse:
    """批量查业务表存在性：id → bool。"""
    request_id = _request_id(request)
    key_prefix = _key_prefix(request)

    if len(body_bytes) > MAX_BODY_BYTES:
        return _audit_and_error(
            request_id=request_id,
            status=413,
            code="PAYLOAD_TOO_LARGE",
            message=f"body size {len(body_bytes)} exceeds maximum {MAX_BODY_BYTES}",
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_HAS_DATA,
            logger=log,
        )

    try:
        payload = HasDataRequest.model_validate_json(body_bytes)
    except ValidationError as exc:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message=str(exc),
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_HAS_DATA,
            logger=log,
        )

    covered = has_data_bulk(
        sess,
        account_id=payload.scope.accountId,
        domain=payload.domain,
        ids=payload.ids,
    )

    _log_event(
        logger=log,
        level=logging.INFO,
        request_id=request_id,
        key_prefix=key_prefix,
        method="POST",
        path=_PATH_HAS_DATA,
        status=200,
        records_in=len(payload.ids),
        records_ok=sum(1 for v in covered.values() if v),
    )

    data: dict[str, Any] = {"domain": payload.domain, "covered": covered}
    if payload.includeRefreshPlan and payload.domain == "order_details":
        data.update(detail_plan(sess, payload.scope.accountId, payload.ids))
    return _ok_response(request_id=request_id, data=data)


# ─── account-wide backfill endpoint ──────────────────────────────────


@router.post("/backfill-plan")
def post_backfill_plan(
    request: Request,
    body_bytes: bytes = Depends(_raw_body),
    sess: Session = Depends(get_session),  # noqa: B008
) -> JSONResponse:
    """分页返回账号全部缺详情订单，游标只推进本次分页。"""
    request_id = _request_id(request)
    key_prefix = _key_prefix(request)
    if len(body_bytes) > MAX_BODY_BYTES:
        return _audit_and_error(
            request_id=request_id,
            status=413,
            code="PAYLOAD_TOO_LARGE",
            message=f"body size {len(body_bytes)} exceeds maximum {MAX_BODY_BYTES}",
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_BACKFILL_PLAN,
            logger=log,
        )
    try:
        payload = BackfillPlanRequest.model_validate_json(body_bytes)
    except ValidationError as exc:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message=str(exc),
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_BACKFILL_PLAN,
            logger=log,
        )
    data = backfill_plan(
        sess,
        account_id=payload.scope.accountId,
        cursor=payload.cursor,
        limit=payload.limit,
    )
    _log_event(
        logger=log,
        level=logging.INFO,
        request_id=request_id,
        key_prefix=key_prefix,
        method="POST",
        path=_PATH_BACKFILL_PLAN,
        status=200,
        records_in=1,
        records_ok=len(data["tasks"]),
    )
    return _ok_response(request_id=request_id, data=data)


@router.post("/backfill-results")
def post_backfill_results(
    request: Request,
    body_bytes: bytes = Depends(_raw_body),
    sess: Session = Depends(get_session),  # noqa: B008
) -> JSONResponse:
    """逐单记录补采结果；成功回执必须已有持久化详情。"""
    request_id = _request_id(request)
    key_prefix = _key_prefix(request)
    if len(body_bytes) > MAX_BODY_BYTES:
        return _audit_and_error(
            request_id=request_id,
            status=413,
            code="PAYLOAD_TOO_LARGE",
            message=f"body size {len(body_bytes)} exceeds maximum {MAX_BODY_BYTES}",
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_BACKFILL_RESULTS,
            logger=log,
        )
    try:
        payload = BackfillResultsRequest.model_validate_json(body_bytes)
    except ValidationError as exc:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message=str(exc),
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_BACKFILL_RESULTS,
            logger=log,
        )
    try:
        with sess.begin():
            received = record_backfill_results(
                sess,
                account_id=payload.scope.accountId,
                results=payload.results,
                collector=collector_metadata(request, include_device=True),
            )
    except BackfillDetailMissingError:
        return _audit_and_error(
            request_id=request_id,
            status=422,
            code="DETAIL_NOT_PERSISTED",
            message="detail must be persisted before reporting backfill success",
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_BACKFILL_RESULTS,
            logger=log,
        )
    except SQLAlchemyError:
        log.exception("backfill result persistence failed account_id=%s", payload.scope.accountId)
        return _audit_and_error(
            request_id=request_id,
            status=500,
            code="INTERNAL_ERROR",
            message="backfill result persistence failed",
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_BACKFILL_RESULTS,
            logger=log,
        )
    _log_event(
        logger=log,
        level=logging.INFO,
        request_id=request_id,
        key_prefix=key_prefix,
        method="POST",
        path=_PATH_BACKFILL_RESULTS,
        status=200,
        records_in=len(payload.results),
        records_ok=received,
    )
    return _ok_response(request_id=request_id, data={"received": received})


# ─── dumps endpoint ──────────────────────────────────────────────────


@router.post("/dumps")
def post_dumps(
    request: Request,
    body_bytes: bytes = Depends(_raw_body),
    sess: Session = Depends(get_session),  # noqa: B008
) -> JSONResponse:
    """接收 dump → 解析 → 幂等 upsert，并记录 plugin_logs 健康日志。"""
    request_id = _request_id(request)
    key_prefix = _key_prefix(request)

    if len(body_bytes) > MAX_BODY_BYTES:
        return _audit_and_error(
            request_id=request_id,
            status=413,
            code="PAYLOAD_TOO_LARGE",
            message=f"body size {len(body_bytes)} exceeds maximum {MAX_BODY_BYTES}",
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_DUMPS,
            logger=log,
        )

    try:
        body = json.loads(body_bytes)
    except json.JSONDecodeError as exc:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="MALFORMED_JSON",
            message=f"JSON parse error: {exc.msg}",
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_DUMPS,
            logger=log,
        )

    try:
        payload = DumpRequest.model_validate(body)
    except ValidationError as exc:
        return _audit_and_error(
            request_id=request_id,
            status=400,
            code="SCHEMA_INVALID",
            message=str(exc),
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_DUMPS,
            logger=log,
        )

    trade_status: str | None = None
    if payload.dump.request.params is not None:
        raw_status = payload.dump.request.params.get("tradeStatus")
        if isinstance(raw_status, str) and raw_status:
            trade_status = raw_status

    intake_request = DumpIntakeRequest(
        domain=DumpDomain(payload.dump.domain),
        account_id=payload.scope.accountId,
        endpoint=payload.dump.endpoint,
        captured_at=payload.dump.createdAt,
        response_body=payload.dump.response.body,
        main_order_id=payload.dump.mainOrderId,
        trade_status=trade_status,
        collector=collector_metadata(request, include_device=True),
    )
    try:
        outcome = intake_dump(sess, request=intake_request)
    except SQLAlchemyError:
        log.exception(
            "alibaba dump intake persistence failed domain=%s account_id=%s",
            intake_request.domain.value,
            intake_request.account_id,
        )
        return _audit_and_error(
            request_id=request_id,
            status=500,
            code="INTERNAL_ERROR",
            message="dump intake persistence failed",
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_DUMPS,
            logger=log,
        )

    if outcome.status is IntakeStatus.REJECTED:
        failure = outcome.failure
        if failure is None:
            raise AssertionError("rejected dump intake outcome must include failure")
        return _audit_and_error(
            request_id=request_id,
            status=422,
            code=failure.code.value,
            message=failure.message,
            key_prefix=key_prefix,
            method="POST",
            path=_PATH_DUMPS,
            logger=log,
        )

    _log_event(
        logger=log,
        level=logging.INFO,
        request_id=request_id,
        key_prefix=key_prefix,
        method="POST",
        path=_PATH_DUMPS,
        status=200,
        records_in=1,
        records_ok=outcome.rows_written,
    )

    data: dict[str, Any] = {}
    if outcome.recheck_order_ids:
        data["recheckOrderIds"] = list(outcome.recheck_order_ids)
    if intake_request.domain is DumpDomain.ORDER_DETAIL and payload.includeWriteResult:
        data["detailWritten"] = outcome.rows_written == 1
    return _ok_response(request_id=request_id, data=data)
