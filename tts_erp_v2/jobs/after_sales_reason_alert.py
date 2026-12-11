"""after_sales.reason_alert — SPU 售后原因命中飞书通知作业。

读取已发布的运行配置（``after_sales.reason_alert.v1``），把命中配置原因、
未处理且未通知的售后案例按 (店铺, SPU, 原因) 分组，达到阈值的组发送一条
飞书自定义机器人文本消息并落 ``after_sales.reason_alert_sends`` 台账。

网络发送在数据库事务外进行；每条台账独立事务落库。单组发送失败记
``status='failed'`` 且不关联案例（下轮自动重试），不影响其他组；配置
缺失/未启用/webhook 未配置时记 skipped 退出，不算作业失败。
"""

from __future__ import annotations

import logging
import re
import time
from datetime import UTC, datetime

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import ReasonAlertSend, ReasonAlertSendCase
from tts_erp_v2.db.models.config import RuntimeConfigSecret
from tts_erp_v2.jobs.runner import finish_job, start_job
from tts_erp_v2.proxy.token_service import decrypt
from tts_erp_v2.publishing.daily.feishu_notification import (
    MAX_PAYLOAD_BYTES,
    check_receipt,
    signature,
    validate_destination,
)
from tts_erp_v2.publishing.daily.notification_transport import (
    NotificationError,
    post_json_https,
)
from tts_erp_v2.reporting.after_sales_alerts import (
    AlertCandidateGroup,
    ReasonAlertConfig,
    build_alert_message,
    decide_alert_groups,
    find_alert_candidates,
    load_alert_config,
)

log = logging.getLogger("tts_erp_v2.jobs.after_sales_reason_alert")

JOB_NAME = "after_sales.reason_alert"
FEISHU_ALLOWED_HOSTS = ["open.feishu.cn"]
# 单 tick 最多发送条数：防止阈值配置失误（如 hitThreshold=1）时轰炸群聊。
_MAX_SENDS_PER_TICK = 50


def _resolve_secret(session: Session, reference: str) -> str:
    row = session.get(RuntimeConfigSecret, reference.removeprefix("secret://"))
    if row is None or row.retired_at is not None:
        raise NotificationError("NOTIFICATION_SECRET_UNAVAILABLE")
    try:
        value = decrypt(row.encrypted_value)
    except Exception:  # noqa: BLE001 — never leak cipher/secret material
        raise NotificationError("NOTIFICATION_SECRET_UNAVAILABLE") from None
    if not isinstance(value, str) or not value:
        raise NotificationError("NOTIFICATION_SECRET_UNAVAILABLE")
    return value


def send_feishu_text(
    url: str, signing_secret: str | None, text: str, event_id: str
) -> int:
    """Send one plain-text message to a Feishu custom bot webhook."""
    validate_destination(url, FEISHU_ALLOWED_HOSTS)
    payload: dict = {"msg_type": "text", "content": {"text": text}}
    if signing_secret is not None:
        stamp = int(time.time())
        payload.update(timestamp=str(stamp), sign=signature(stamp, signing_secret))
    status, body = post_json_https(
        url,
        None,
        payload,
        event_id,
        FEISHU_ALLOWED_HOSTS,
        max_payload_bytes=MAX_PAYLOAD_BYTES,
        read_response=True,
    )
    check_receipt(status, body)
    return status


def _event_id(group: AlertCandidateGroup) -> str:
    reason = re.sub(r"[^A-Za-z0-9_.-]", "_", group.reason_code)[:60]
    return (
        f"asa:{group.spu_pk}:{reason}:"
        f"{group.cases[0].case_pk}-{group.cases[-1].case_pk}"
    )


def _record_send(
    session: Session,
    *,
    group: AlertCandidateGroup,
    config: ReasonAlertConfig,
    status: str,
    error: str | None,
) -> None:
    with session.begin():
        send = ReasonAlertSend(
            shop_pk=group.shop_pk,
            spu_pk=group.spu_pk,
            reason_code=group.reason_code,
            hit_count=group.hit_count,
            status=status,
            error=error,
            config_version=config.version,
        )
        session.add(send)
        session.flush()
        if status == "sent":
            for fact in group.cases:
                session.add(ReasonAlertSendCase(send_id=send.id, case_id=fact.case_pk))


def _finish(
    session: Session, job, *, status: str, result: dict
) -> dict:
    with session.begin():
        session.add(job)
        finish_job(
            session,
            job,
            status=status,
            rows_total=result.get("candidateGroups", 0),
            rows_inserted=result.get("sent", 0),
            rows_failed=result.get("failed", 0),
            extra=result,
        )
    return result


def run_scheduled(
    session: Session,
    *,
    sender=send_feishu_text,
    now: datetime | None = None,
) -> dict:
    with session.begin():
        audit = start_job(session, job_name=JOB_NAME)
        session.expunge(audit)

    # 读阶段（配置 + secret + 候选 + 决策）放进一个事务块：autobegin 的读
    # 事务若挂在 session 上，后续 session.begin() 会直接报错。
    tick_now = now or datetime.now(UTC)
    skip: str | None = None
    config: ReasonAlertConfig | None = None
    webhook_url: str | None = None
    signing_secret: str | None = None
    candidates: list[AlertCandidateGroup] = []
    due: list[AlertCandidateGroup] = []
    try:
        with session.begin():
            config = load_alert_config(session)
            if config is None:
                skip = "config_missing"
            elif not config.enabled:
                skip = "disabled"
            elif not config.webhook_url_ref:
                skip = "webhook_missing"
            else:
                try:
                    webhook_url = _resolve_secret(session, config.webhook_url_ref)
                    signing_secret = (
                        _resolve_secret(session, config.signing_secret_ref)
                        if config.signing_secret_ref
                        else None
                    )
                except NotificationError as exc:
                    skip = str(exc)
            if skip is None and config is not None:
                candidates = find_alert_candidates(session, config)
                due = decide_alert_groups(session, config, candidates, now=tick_now)
    except (TypeError, ValueError) as exc:
        skip = f"config_invalid:{exc}"
        log.warning("after_sales reason alert config invalid: %s", exc)
    except SQLAlchemyError as exc:
        log.error("after_sales reason alert read failed: %s", type(exc).__name__)
        with session.begin():
            session.add(audit)
            finish_job(
                session,
                audit,
                status="failed",
                rows_failed=1,
                extra={"status": "failed", "phase": "read",
                       "errorType": type(exc).__name__},
            )
        return {"status": "failed", "phase": "read"}

    if skip is not None:
        return _finish(
            session,
            audit,
            status="skipped",
            result={"status": "skipped", "reason": skip,
                    "candidateGroups": 0, "sent": 0, "failed": 0},
        )
    assert config is not None and webhook_url is not None  # skip 已覆盖

    sent = 0
    failed = 0
    for group in due[:_MAX_SENDS_PER_TICK]:
        # 发送在事务外： webhook I/O 不持有任何数据库锁；台账独立落库。
        try:
            sender(
                webhook_url,
                signing_secret,
                build_alert_message(group, config),
                _event_id(group),
            )
        except Exception as exc:  # noqa: BLE001 — single group must not break the tick
            error = (
                str(exc) if isinstance(exc, NotificationError)
                else "WEBHOOK_TRANSPORT_FAILED"
            )
            log.warning(
                "after_sales reason alert send failed spu=%s reason=%s: %s",
                group.spu_pk,
                group.reason_code,
                error,
            )
            _record_send(
                session, group=group, config=config, status="failed", error=error
            )
            failed += 1
            continue
        _record_send(session, group=group, config=config, status="sent", error=None)
        sent += 1

    return _finish(
        session,
        audit,
        status="succeeded",
        result={
            "status": "succeeded",
            "candidateGroups": len(candidates),
            "dueGroups": len(due),
            "sent": sent,
            "failed": failed,
            "configVersion": config.version,
        },
    )


__all__ = ["JOB_NAME", "run_scheduled", "send_feishu_text"]
