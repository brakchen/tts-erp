"""1688 dump intake：事务归属 + 健康日志，模式对齐 plugin.orders.intake。

预期内的解析失败回滚业务写入、只提交一条健康日志；数据库异常
回滚并向上抛，HTTP 层返回可重试的 5xx，避免把基础设施故障误分类
为 PARSE_ERROR。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tts_erp_v2.plugin.alibaba.order_refresh import OrderWriteReport
from tts_erp_v2.plugin.alibaba.parser import (
    parse_order_detail_payload,
    parse_order_list_payload,
    parse_refund_list_payload,
)
from tts_erp_v2.plugin.alibaba.repository import (
    record_dump_health,
    upsert_order_detail,
    upsert_orders,
    upsert_refunds,
)

log = logging.getLogger("tts_erp_v2.plugin.alibaba.intake")


class DumpDomain(StrEnum):
    ORDER_LIST = "order_list"
    ORDER_DETAIL = "order_detail"
    REFUND_LIST = "refund_list"


class IntakeStatus(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class IntakeFailureCode(StrEnum):
    EMPTY_RESPONSE_BODY = "EMPTY_RESPONSE_BODY"
    PARSE_ERROR = "PARSE_ERROR"


class IntakeTransactionConflict(RuntimeError):
    """Raised when intake cannot own the caller's transaction."""


@dataclass(frozen=True, slots=True)
class DumpIntakeRequest:
    domain: DumpDomain
    account_id: str
    endpoint: str
    captured_at: datetime
    response_body: dict[str, Any] | None
    main_order_id: str | None = None
    trade_status: str | None = None
    collector: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class IntakeFailure:
    code: IntakeFailureCode
    message: str


@dataclass(frozen=True, slots=True)
class DumpIntakeOutcome:
    status: IntakeStatus
    rows_written: int
    failure: IntakeFailure | None = None
    recheck_order_ids: tuple[str, ...] = ()

    @classmethod
    def accepted(
        cls, *, rows_written: int, recheck_order_ids: tuple[str, ...] = ()
    ) -> DumpIntakeOutcome:
        return cls(
            status=IntakeStatus.ACCEPTED,
            rows_written=rows_written,
            recheck_order_ids=recheck_order_ids,
        )

    @classmethod
    def rejected(cls, *, code: IntakeFailureCode, message: str) -> DumpIntakeOutcome:
        return cls(
            status=IntakeStatus.REJECTED,
            rows_written=0,
            failure=IntakeFailure(code=code, message=message),
        )


def _dispatch_dump(
    session: Session, request: DumpIntakeRequest, report: OrderWriteReport | None
) -> int:
    body = request.response_body
    if body is None:
        raise AssertionError("response body must be checked before dispatch")

    if request.domain is DumpDomain.ORDER_LIST:
        orders = parse_order_list_payload(body, report=report)
        return upsert_orders(
            session,
            account_id=request.account_id,
            trade_status=request.trade_status,
            orders=orders,
            report=report,
            captured_at=request.captured_at,
        )
    if request.domain is DumpDomain.ORDER_DETAIL:
        detail = parse_order_detail_payload(body)
        if request.main_order_id and detail.order_id != request.main_order_id:
            raise ValueError(
                f"order_detail: model.id {detail.order_id} != mainOrderId {request.main_order_id}"
            )
        return upsert_order_detail(
            session,
            account_id=request.account_id,
            detail=detail,
            captured_at=request.captured_at,
        )
    if request.domain is DumpDomain.REFUND_LIST:
        refunds = parse_refund_list_payload(body)
        return upsert_refunds(
            session,
            account_id=request.account_id,
            refunds=refunds,
            captured_at=request.captured_at,
        )
    raise AssertionError(f"unhandled dump domain: {request.domain}")


def _record_health(
    session: Session,
    *,
    request: DumpIntakeRequest,
    rows_written: int,
    parse_error: str | None,
    report: OrderWriteReport | None = None,
) -> None:
    record_dump_health(
        session,
        shop_id=request.account_id,
        domain=request.domain.value,
        endpoint=request.endpoint,
        rows_written=rows_written,
        parse_error_class=parse_error,
        report=report,
        captured_at=request.captured_at,
        collector=request.collector,
    )


def _sanitize_parse_error(exc: Exception) -> str:
    message = f"{type(exc).__name__}: {exc}"
    return " ".join(message.split())[:500]


def _run_owned_transaction(
    session: Session,
    *,
    request: DumpIntakeRequest,
) -> DumpIntakeOutcome:
    if request.response_body is None:
        _record_health(
            session,
            request=request,
            rows_written=0,
            parse_error=IntakeFailureCode.EMPTY_RESPONSE_BODY.value,
        )
        session.commit()
        return DumpIntakeOutcome.rejected(
            code=IntakeFailureCode.EMPTY_RESPONSE_BODY,
            message="dump.response.body is null; plugin must not advance progress",
        )

    report = OrderWriteReport() if request.domain is DumpDomain.ORDER_LIST else None
    rows_written = 0
    parse_error: str | None = None
    try:
        with session.begin_nested():
            rows_written = _dispatch_dump(session, request, report)
    except SQLAlchemyError:
        raise
    except Exception as exc:
        parse_error = _sanitize_parse_error(exc)
        log.exception(
            "parse error for domain=%s account_id=%s",
            request.domain.value,
            request.account_id,
        )

    _record_health(
        session,
        request=request,
        rows_written=rows_written,
        parse_error=parse_error,
        report=report,
    )
    session.commit()

    if parse_error is not None:
        return DumpIntakeOutcome.rejected(
            code=IntakeFailureCode.PARSE_ERROR,
            message=parse_error,
        )
    return DumpIntakeOutcome.accepted(
        rows_written=rows_written,
        recheck_order_ids=tuple(sorted(report.recheck)) if report else (),
    )


def intake_dump(
    session: Session,
    *,
    request: DumpIntakeRequest,
) -> DumpIntakeOutcome:
    """Interpret and atomically persist one validated 1688 dump.

    Expected payload failures roll back business writes while committing one health
    record. Database failures roll back and propagate so the HTTP layer can return a
    retryable 5xx instead of misclassifying infrastructure failure as
    ``PARSE_ERROR``.
    """

    if session.in_transaction():
        raise IntakeTransactionConflict(
            "alibaba dump intake requires a fresh session transaction"
        )

    try:
        return _run_owned_transaction(session, request=request)
    except SQLAlchemyError:
        log.exception(
            "database failure for domain=%s account_id=%s",
            request.domain.value,
            request.account_id,
        )
        try:
            session.rollback()
        except SQLAlchemyError:
            log.exception(
                "rollback failed for domain=%s account_id=%s",
                request.domain.value,
                request.account_id,
            )
        raise
