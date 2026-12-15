"""after_sales.reason_alert — SPU 售后原因命中飞书通知作业。

读取已发布的运行配置（``after_sales.reason_alert.v1``），把命中配置原因、
未处理且未通知的售后案例按 (店铺, SPU, 原因) 分组，达到阈值的组发送一条
飞书自定义机器人文本消息并落 ``after_sales.reason_alert_sends`` 台账。

飞书 webhook 渠道按固定通知类型从共享渠道键 ``notification.feishu.v1``
读取（``notify.feishu_channels``）。网络发送在数据库事务外进行；每条台账
独立事务落库。单组发送失败记 ``status='failed'`` 且不关联案例（下轮自动
重试），不影响其他组；配置缺失/未启用/渠道未配置时记 skipped 退出，
不算作业失败。
"""

from __future__ import annotations

import logging
import re
import time
from datetime import UTC, datetime

from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import ReasonAlertSend, ReasonAlertSendCase
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.jobs.runner import finish_job, start_job
from tts_erp_v2.notify.feishu_channels import ALLOWED_HOSTS as FEISHU_ALLOWED_HOSTS
from tts_erp_v2.notify.feishu_channels import load_feishu_channel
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
    ALERT_DAY_TIMEZONE,
    NOTIFY_TYPE,
    AlertCandidateGroup,
    ReasonAlertConfig,
    build_alert_message,
    decide_alert_groups,
    find_alert_candidates,
    load_alert_config,
    load_v2,
)
from tts_erp_v2.reporting.after_sales_events import evaluate
from tts_erp_v2.reporting.after_sales_reason_labels import load_reason_labels

log = logging.getLogger("tts_erp_v2.jobs.after_sales_reason_alert")

JOB_NAME = "after_sales.reason_alert"
# 单 tick 最多发送条数：防止阈值配置失误（如 hitThreshold=1）时轰炸群聊。
_MAX_SENDS_PER_TICK = 50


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
    scope = str(group.spu_pk) if group.spu_pk is not None else f"shop{group.shop_pk}"
    return f"asa:{scope}:{reason}:{group.cases[0].case_pk}-{group.cases[-1].case_pk}"


def _pending(session, audit_id, delivery):
    # The marker commits before I/O, then clears atomically with the receipt.
    changed = session.execute(
        update(SyncJob)
        .where(SyncJob.id == audit_id)
        .values(extra=SyncJob.extra.op("||")({"pending_delivery": delivery}))
    )
    if changed.rowcount != 1:
        raise RuntimeError("Missing delivery audit")


def _legacy_receipt(session, delivery, status, error):
    send = ReasonAlertSend(**delivery["group"], status=status, error=error)
    if "attempted_at" in delivery:
        send.sent_at = datetime.fromisoformat(delivery["attempted_at"])
    session.add(send)
    session.flush()
    if status == "sent":
        for case_id in delivery["cases"]:
            session.add(ReasonAlertSendCase(send_id=send.id, case_id=case_id))


def _record_send(session, *, delivery, status, error, audit_id):
    with session.begin():
        # Confirmed responses keep the original database receipt timestamp.
        _legacy_receipt(
            session,
            {"group": delivery["group"], "cases": delivery["cases"]},
            status,
            error,
        )
        if audit_id is not None:
            _pending(session, audit_id, None)


def reconcile_delivery(session, run_id, *, delivered):
    """Called only inside the locked administrator resolution transaction."""
    audit = session.scalar(
        select(SyncJob)
        .where(
            SyncJob.job_name == JOB_NAME,
            SyncJob.extra["queue_run_id"].as_string() == str(run_id),
        )
        .order_by(SyncJob.id.desc())
        .limit(1)
        .with_for_update()
    )
    if not audit:
        return True
    delivery = audit.extra.get("pending_delivery")
    if not delivery:
        return True
    if "tokens" in delivery:
        # Only the first reservation may have reached the network. Later
        # reservations were never attempted after the first ambiguous result.
        for index, token in enumerate(delivery["tokens"]):
            sent = delivered and index == 0
            result = session.execute(
                text("""
                UPDATE after_sales.monitor_outbox
                   SET status=:status,sent_at=CASE WHEN :sent THEN reserved_at ELSE NULL END
                 WHERE token=:token AND (status='sending' OR (status='unknown' AND :first))
            """),
                {
                    "status": "sent" if sent else "failed",
                    "sent": sent,
                    "token": token,
                    "first": index == 0,
                },
            )
            if result.rowcount != 1:
                return False
    else:
        _legacy_receipt(
            session,
            delivery,
            "sent" if delivered else "failed",
            None if delivered else "CONFIRMED_UNSENT",
        )
    _pending(session, audit.id, None)
    return True


def _finish(session: Session, job, *, status: str, result: dict) -> dict:
    with session.begin():
        session.add(job)
        session.refresh(job)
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
    ctx = session.info.get("system_queue")
    link = {k: ctx[k] for k in ("queue_run_id", "queue_attempt")} if ctx else None
    with session.begin():
        audit = start_job(session, job_name=JOB_NAME, extra=link)
        session.expunge(audit)
    try:
        return _run(session, audit, sender, now, bool(ctx))
    except Exception:
        if not ctx:
            raise
        session.rollback()
        return _finish(
            session,
            audit,
            status="failed",
            result={"status": "needs_review", "phase": "ledger", "failed": 1},
        )


def _rejected(exc):
    return isinstance(exc, NotificationError) and str(exc) in {
        "FEISHU_DESTINATION_REJECTED",
        "FEISHU_SIGNING_INPUT_INVALID",
        "FEISHU_SIGNATURE_REJECTED",
        "FEISHU_IP_REJECTED",
        "FEISHU_KEYWORD_REJECTED",
        "FEISHU_PAYLOAD_REJECTED",
        "FEISHU_BUSINESS_REJECTED",
        "FEISHU_RATE_LIMITED",
        "WEBHOOK_PAYLOAD_INVALID",
        "WEBHOOK_PAYLOAD_TOO_LARGE",
        "WEBHOOK_DESTINATION_REJECTED",
        "WEBHOOK_ADDRESS_REJECTED",
    }


def _run(session, audit, sender, now, queued):

    # 读阶段（配置 + 渠道 + 候选 + 决策）放进一个事务块：autobegin 的读
    # 事务若挂在 session 上，后续 session.begin() 会直接报错。
    tick_now = now or datetime.now(UTC)
    try:
        with session.begin():
            v2 = load_v2(session)
            if v2:
                locked = session.scalar(
                    text(
                        "SELECT pg_try_advisory_xact_lock(hashtext('after_sales.reason_alert.v2'))"
                    )
                )
                channel = (
                    load_feishu_channel(session, NOTIFY_TYPE)
                    if not v2.get("previewOnly", True)
                    else None
                )
                pending = evaluate(session, v2, tick_now, channel) if locked else []
                if queued and pending and not v2.get("previewOnly", True):
                    remaining = [token for token, _ in pending]
                    _pending(session, audit.id, {"tokens": remaining})
                destination = (channel.url, channel.sign_key) if channel else None
    except Exception:  # noqa: BLE001
        log.error("After-sales v2 evaluation failed")
        return _finish(
            session,
            audit,
            status="failed",
            result={"status": "failed", "phase": "v2_evaluation"},
        )
    if v2 and not v2.get("previewOnly", True):
        sent = 0
        uncertain = False
        if queued and not pending:
            reason = (
                "busy"
                if not locked
                else "channel_missing"
                if not channel
                else "no_delivery"
            )
            return _finish(
                session,
                audit,
                status="skipped",
                result={"status": "skipped", "reason": reason},
            )
        for token, message in pending:
            assert destination
            try:
                sender(*destination, message, token)
                success = True
                sent += 1
            except Exception as exc:  # noqa: BLE001
                success = False
                unknown = queued and not _rejected(exc)
                uncertain |= unknown
            with session.begin():
                write = session.execute(
                    text(
                        """UPDATE after_sales.monitor_outbox SET status=:status,sent_at=:at WHERE token=:token AND status='sending'"""
                    ),
                    {
                        "status": "sent"
                        if success
                        else "unknown"
                        if unknown
                        else "failed",
                        "at": tick_now if success else None,
                        "token": token,
                    },
                )
                if queued and write.rowcount != 1:
                    uncertain = True
                if queued and not uncertain:
                    remaining.pop(0)
                    _pending(
                        session, audit.id, {"tokens": remaining} if remaining else None
                    )
            if uncertain:
                break
        outcome = (
            "failed" if queued and (uncertain or sent < len(pending)) else "succeeded"
        )
        return _finish(
            session,
            audit,
            status=outcome,
            result={
                "status": "needs_review" if uncertain else outcome,
                "configVersion": v2["version"],
                "candidateGroups": len(pending),
                "sent": sent,
                "failed": len(pending) - sent,
            },
        )
    skip: str | None = None
    config: ReasonAlertConfig | None = None
    webhook_url: str | None = None
    signing_secret: str | None = None
    candidates: list[AlertCandidateGroup] = []
    due: list[AlertCandidateGroup] = []
    reason_labels: dict[str, str] = {}
    try:
        with session.begin():
            config = load_alert_config(session)
            if config is None:
                skip = "config_missing"
            elif not config.enabled:
                skip = "disabled"
            else:
                channel = load_feishu_channel(session, NOTIFY_TYPE)
                if channel is None:
                    skip = "channel_missing"
                else:
                    webhook_url = channel.url
                    signing_secret = channel.sign_key
            if skip is None and config is not None:
                candidates = find_alert_candidates(session, config)
                due = decide_alert_groups(session, config, candidates, now=tick_now)
                # 告警匹配不区分大小写，转译查找键统一小写化
                reason_labels = {
                    code.lower(): label
                    for code, label in load_reason_labels(session).items()
                }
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
                extra={
                    "status": "failed",
                    "phase": "read",
                    "errorType": type(exc).__name__,
                },
            )
        return {"status": "failed", "phase": "read"}

    if queued and skip and skip.startswith("config_invalid"):
        return _finish(
            session,
            audit,
            status="failed",
            result={"status": "failed", "phase": "config"},
        )
    if queued and (skip or not due):
        skip = "preview" if v2 and v2.get("previewOnly", True) else skip or "no_hits"
    if skip is not None:
        return _finish(
            session,
            audit,
            status="skipped",
            result={
                "status": "skipped",
                "reason": skip,
                "candidateGroups": 0,
                "sent": 0,
                "failed": 0,
            },
        )
    assert config is not None and webhook_url is not None  # skip 已覆盖

    sent = 0
    failed = 0
    for group in due[:_MAX_SENDS_PER_TICK]:
        delivery = {
            "group": {
                "shop_pk": group.shop_pk,
                "spu_pk": group.spu_pk,
                "reason_code": group.reason_code,
                "hit_count": group.hit_count,
                "config_version": config.version,
            },
            "cases": [fact.case_pk for fact in group.cases],
        }
        if queued:
            delivery["attempted_at"] = (now or datetime.now(UTC)).isoformat()
        audit_id = audit.id if queued else None
        if queued:
            with session.begin():
                _pending(session, audit_id, delivery)
            # Do not use yesterday's quota decision after a slow reservation.
            send_day = (now or datetime.now(UTC)).astimezone(ALERT_DAY_TIMEZONE).date()
            if send_day != tick_now.astimezone(ALERT_DAY_TIMEZONE).date():
                with session.begin():
                    _pending(session, audit_id, None)
                if not sent and not failed:
                    return _finish(
                        session,
                        audit,
                        status="skipped",
                        result={"status": "skipped", "reason": "no_delivery"},
                    )
                break
        # 发送在事务外： webhook I/O 不持有任何数据库锁；台账独立落库。
        try:
            sender(
                webhook_url,
                signing_secret,
                build_alert_message(group, config, reason_labels),
                _event_id(group),
            )
        except Exception as exc:  # noqa: BLE001 — single group must not break the tick
            if queued and not _rejected(exc):
                return _finish(
                    session,
                    audit,
                    status="failed",
                    result={
                        "status": "needs_review",
                        "sent": sent,
                        "failed": failed + 1,
                    },
                )
            error = (
                str(exc)
                if isinstance(exc, NotificationError)
                else "WEBHOOK_TRANSPORT_FAILED"
            )
            log.warning(
                "after_sales reason alert send failed spu=%s reason=%s: %s",
                group.spu_pk,
                group.reason_code,
                error,
            )
            _record_send(
                session,
                delivery=delivery,
                audit_id=audit_id,
                status="failed",
                error=error,
            )
            failed += 1
            continue
        _record_send(
            session, delivery=delivery, audit_id=audit_id, status="sent", error=None
        )
        sent += 1

    outcome = "failed" if queued and failed else "succeeded"
    return _finish(
        session,
        audit,
        status=outcome,
        result={
            "status": outcome,
            "candidateGroups": len(candidates),
            "dueGroups": len(due),
            "sent": sent,
            "failed": failed,
            "configVersion": config.version,
        },
    )


__all__ = ["JOB_NAME", "run_scheduled", "send_feishu_text"]
