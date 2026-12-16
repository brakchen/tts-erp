"""Durable human notifications, independent of executor/model lifetime.

Delivery is at least once. Generic receivers deduplicate X-Event-Id; Feishu
does not promise this, so retries can duplicate messages. Neither delivery nor
a human acknowledgement releases the physical-device hold.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from tts_erp_v2.db.models.config import RuntimeConfigItem, RuntimeConfigSecret
from tts_erp_v2.db.models.publishing_daily import (
    DailyEvent,
    DailyHold,
    DailyNotification,
)
from tts_erp_v2.proxy.token_service import decrypt
from tts_erp_v2.publishing.daily.feishu_notification import send_feishu
from tts_erp_v2.publishing.daily.notification_transport import (
    NotificationError,
    incident_link,
    public_base_url,
    send_https,
    valid_host,
)
from tts_erp_v2.publishing.daily.repository import (
    add_event,
    advisory_lock,
    lock_event_stream,
)
from tts_erp_v2.runtime_config.repository import published_revision
from tts_erp_v2.runtime_config.validation import is_secret_reference

CONFIG_KEY = "publishing.daily_notifications.v1"
EVENTS = {"captcha.required", "captcha.resolved", "captcha.reminder"}


def config(session):
    item = session.get(RuntimeConfigItem, CONFIG_KEY)
    if not item or item.retired_at or item.published_version is None:
        return None
    revision = published_revision(session, item)
    validate_config(revision.payload)
    return revision


def validate_config(payload):
    if not isinstance(payload, dict) or type(payload.get("enabled")) is not bool:
        raise NotificationError("NOTIFICATION_CONFIG_INVALID")
    if payload["enabled"] or payload.get("publicBaseUrl") is not None:
        public_base_url(payload.get("publicBaseUrl"))
    channels = payload.get("channels")
    if not isinstance(channels, list) or len(channels) > 20:
        raise NotificationError("NOTIFICATION_CONFIG_INVALID")
    ids = set()
    for channel in channels:
        if not isinstance(channel, dict):
            raise NotificationError("NOTIFICATION_CONFIG_INVALID")
        cid = channel.get("id")
        hosts = channel.get("allowedHosts")
        if (not isinstance(cid, str) or not cid or len(cid) > 80 or cid in ids
            or type(channel.get("enabled")) is not bool
            or not is_secret_reference(channel.get("urlRef"))
            or (channel.get("authRef") is not None and not is_secret_reference(channel["authRef"]))
            or channel.get("format", "generic") not in ("generic", "feishu")
            or (channel.get("signingSecretRef") is not None and not is_secret_reference(channel["signingSecretRef"]))
            or "signingSecret" in channel
            or not isinstance(hosts, list) or not hosts or not all(valid_host(h) for h in hosts)
            or not isinstance(channel.get("events", []), list)
            or not all(isinstance(event, str) for event in channel.get("events", []))
            or not set(channel.get("events", [])) <= EVENTS
            or type(channel.get("maxAttempts", 6)) is not int or not 1 <= channel.get("maxAttempts", 6) <= 12
            or type(channel.get("reminderSeconds", 1800)) is not int or not 300 <= channel.get("reminderSeconds", 1800) <= 86400
            or not isinstance(channel.get("deviceSerials", []), list)
            or not all(isinstance(s, str) for s in channel.get("deviceSerials", []))):
            raise NotificationError("NOTIFICATION_CONFIG_INVALID")
        if channel.get("format", "generic") == "feishu":
            if hosts != ["open.feishu.cn"] or channel.get("authRef") is not None:
                raise NotificationError("NOTIFICATION_CONFIG_INVALID")
        elif channel.get("signingSecretRef") is not None:
            raise NotificationError("NOTIFICATION_CONFIG_INVALID")
        ids.add(cid)


def _secret_row(session, reference):
    if not is_secret_reference(reference):
        raise NotificationError("SECRET_REFERENCE_REQUIRED")
    row = session.get(RuntimeConfigSecret, reference.removeprefix("secret://"))
    if not row or row.retired_at:
        raise NotificationError("NOTIFICATION_SECRET_UNAVAILABLE")
    return row


def _fingerprints(session, channel):
    return {key: _secret_row(session, channel[key]).fingerprint
            for key in ("urlRef", "authRef", "signingSecretRef") if channel.get(key)}


def _payload(event, hold, channel, fingerprints, public_base):
    # No screenshots, captions, filesystem paths, endpoint URLs or session tokens.
    reason = (event.payload or {}).get("reasonCode")
    if event.kind == "captcha.resolved":
        message = "验证码复查通过。"
    elif reason == "ACCOUNT_LOGGED_OUT":
        message = "手机上的账号已退出登录，请人工重新登录；处理后在每日发布页面点击‘已处理，请检查’。"
    else:
        message = "请人工处理手机验证码；处理后在每日发布页面点击‘已处理，请检查’。"
    return {"event": {"eventId": str(event.id), "incidentId": str(hold.id),
        "batchId": str(hold.batch_id) if hold.batch_id else None, "kind": event.kind,
        "device": "…" + hold.scope_key[-4:], "status": hold.status,
        "message": message,
        **incident_link(public_base, hold.id)},
        "channel": channel, "secretFingerprints": fingerprints}


def expand_pending(session, *, limit=50):
    """Claim event rows and fan out in the same transaction; never send here."""
    try:
        revision = config(session)
    except NotificationError:
        revision = None
    now = session.scalar(select(func.clock_timestamp()))
    rows = list(session.scalars(select(DailyEvent).where(
        DailyEvent.notification_state.in_(["pending", "unconfigured"]),
        or_(DailyEvent.notification_retry_at.is_(None), DailyEvent.notification_retry_at <= now),
    ).order_by(DailyEvent.notification_retry_at.asc().nullsfirst(), DailyEvent.id)
      .with_for_update(skip_locked=True).limit(limit)))
    count = 0
    for event in rows:
        hold = session.get(DailyHold, event.incident_id)
        if not hold:
            event.notification_state = "unconfigured"
            event.notification_retry_at = now + timedelta(seconds=60)
            continue
        if event.kind == "captcha.required" and hold.status == "resolved":
            event.notification_state = "suppressed"
            continue
        if event.kind == "captcha.reminder" and (hold.status != "awaiting_human" or hold.acknowledged_by):
            event.notification_state = "suppressed"
            continue
        channels = revision.payload["channels"] if revision and revision.payload["enabled"] else []
        matched = 0
        unavailable = False
        for channel in channels:
            if not channel["enabled"] or event.kind not in channel.get("events", ["captcha.required", "captcha.resolved"]):
                continue
            if event.kind == "captcha.reminder" and event.payload.get("channelId") != channel["id"]:
                continue
            scope = channel.get("deviceSerials", [])
            if scope and hold.scope_key.removeprefix("device:") not in scope:
                continue
            try:
                fingerprints = _fingerprints(session, channel)
            except NotificationError:
                unavailable = True
                continue
            session.execute(insert(DailyNotification).values(id=uuid4(), event_id=event.id,
                incident_id=hold.id, channel_id=channel["id"], config_version=str(revision.version),
                dedupe_key=f"{event.id}:{channel['id']}", status="pending", attempt_count=0,
                payload=_payload(event, hold, channel, fingerprints, revision.payload["publicBaseUrl"])).on_conflict_do_nothing(
                    index_elements=[DailyNotification.dedupe_key]))
            matched += 1
            count += 1
        event.notification_state = "expanded" if matched and not unavailable else "unconfigured"
        event.notification_retry_at = now + timedelta(seconds=60) if event.notification_state == "unconfigured" else None
    return count


def schedule_reminders(session, *, limit=50):
    lock_event_stream(session)
    try:
        revision = config(session)
    except NotificationError:
        return
    if not revision or not revision.payload["enabled"]:
        return
    now = session.scalar(select(func.clock_timestamp()))
    channels = [c for c in revision.payload["channels"] if c["enabled"] and "captcha.reminder" in c.get("events", [])]
    if not channels:
        return
    for hold in session.scalars(select(DailyHold).where(DailyHold.kind == "captcha",
        DailyHold.status == "awaiting_human", DailyHold.acknowledged_by.is_(None),
        DailyHold.created_at <= now - timedelta(seconds=300)).limit(limit)):
        for channel in channels:
            interval = channel.get("reminderSeconds", 1800)
            scope = channel.get("deviceSerials", [])
            if scope and hold.scope_key.removeprefix("device:") not in scope:
                continue
            bucket = int((now - hold.created_at).total_seconds()) // interval
            if bucket < 1:
                continue
            event_key = f"captcha-reminder:{hold.id}:{channel['id']}:{bucket}"
            if session.scalar(select(DailyEvent.id).where(DailyEvent.event_key == event_key)) is None:
                add_event(session, batch_id=hold.batch_id, incident_id=hold.id,
                    event_key=event_key, kind="captcha.reminder", actor="notification-worker",
                    payload={"channelId": channel["id"]}, notify=True)



def deliver_one(session_factory, *, sender=send_https, feishu_sender=send_feishu, owner=None, counters=None):
    def counted(status):
        if counters is not None:
            counters[status] = counters.get(status, 0) + 1
        return True

    owner = owner or str(uuid4())
    with session_factory() as session, session.begin():
        now = session.scalar(select(func.clock_timestamp()))
        row = session.scalar(select(DailyNotification).where(or_(
            and_(DailyNotification.status == "pending", or_(DailyNotification.next_attempt_at.is_(None), DailyNotification.next_attempt_at <= now)),
            and_(DailyNotification.status == "sending", or_(DailyNotification.lease_expires_at.is_(None), DailyNotification.lease_expires_at <= now))
        )).order_by(DailyNotification.created_at).with_for_update(skip_locked=True).limit(1))
        if row is None:
            return False
        hold = session.get(DailyHold, row.incident_id)
        channel = row.payload["channel"]
        try:
            current = config(session)
            enabled = bool(current and current.payload["enabled"] and any(
                c["id"] == row.channel_id and c["enabled"] for c in current.payload["channels"]))
            kind = row.payload["event"]["kind"]
            if (not enabled or (kind != "captcha.resolved" and hold.status == "resolved")
                or (kind == "captcha.reminder" and (hold.acknowledged_by or hold.status != "awaiting_human"))):
                row.status = "suppressed"
                row.updated_at = now
                return counted("suppressed")
            if _fingerprints(session, channel) != row.payload["secretFingerprints"]:
                raise NotificationError("NOTIFICATION_SECRET_CHANGED")
            url = decrypt(_secret_row(session, channel["urlRef"]).encrypted_value)
            auth = decrypt(_secret_row(session, channel["authRef"]).encrypted_value) if channel.get("authRef") else None
            signing_secret = decrypt(_secret_row(session, channel["signingSecretRef"]).encrypted_value) if channel.get("signingSecretRef") else None
        except Exception as error:  # noqa: BLE001
            row.status = "failed"
            row.last_error = str(error) if isinstance(error, NotificationError) else "NOTIFICATION_SECRET_UNAVAILABLE"
            row.updated_at = now
            return counted("failed")
        if row.attempt_count >= channel.get("maxAttempts", 6):
            row.status = "failed"
            row.last_error = "NOTIFICATION_ATTEMPTS_EXHAUSTED"
            row.lease_owner, row.lease_expires_at = None, None
            row.updated_at = now
            return counted("failed")
        if channel.get("format", "generic") == "feishu":
            # Same destination (even through different secret references or
            # channels) shares one database admission clock across workers.
            # The transaction ends before any DNS/network I/O below.
            fingerprint = row.payload["secretFingerprints"]["urlRef"]
            advisory_lock(session, "notification-feishu:" + fingerprint)
            now = session.scalar(select(func.clock_timestamp()))
            latest = session.scalar(select(func.max(DailyNotification.last_attempt_at)).where(
                DailyNotification.payload["channel"]["format"].astext == "feishu",
                DailyNotification.payload["secretFingerprints"]["urlRef"].astext == fingerprint,
            ))
            if latest is not None and now < latest + timedelta(milliseconds=650):
                row.status = "pending"
                row.next_attempt_at = latest + timedelta(milliseconds=650)
                row.lease_owner, row.lease_expires_at = None, None
                row.updated_at = now
                return True  # Deferred admission does not spend an attempt.
        row.status, row.lease_owner = "sending", owner
        row.lease_expires_at = now + timedelta(seconds=60)
        row.attempt_count += 1
        row.last_attempt_at = now
        row.updated_at = now
        delivery_id, event_payload, dedupe_key = row.id, row.payload["event"], row.dedupe_key
    failure = None
    try:
        if counters is not None:
            counters["attempted"] = counters.get("attempted", 0) + 1
        if channel.get("format", "generic") == "feishu":
            status = feishu_sender(url, signing_secret, event_payload, dedupe_key, channel["allowedHosts"])
        else:
            status = sender(url, auth, event_payload, dedupe_key, channel["allowedHosts"])
        if type(status) is not int or not 100 <= status <= 599:
            failure = "WEBHOOK_RESPONSE_INVALID"
        elif not 200 <= status < 300:
            failure = f"WEBHOOK_HTTP_{int(status)}"
    except Exception as error:  # noqa: BLE001
        failure = str(error) if isinstance(error, NotificationError) else "WEBHOOK_TRANSPORT_FAILED"
    with session_factory() as session, session.begin():
        # Plain read: the SKIP LOCKED claim above guarantees a single owner
        # for this row, so at most one finalize writes it (replaces FOR UPDATE).
        row = session.scalar(select(DailyNotification).where(DailyNotification.id == delivery_id))
        if row.lease_owner != owner or row.status != "sending":
            return True
        now = session.scalar(select(func.clock_timestamp()))
        row.lease_owner, row.lease_expires_at = None, None
        row.updated_at, row.last_error = now, failure
        if failure is None:
            row.status, row.delivered_at = "delivered", now
        elif row.attempt_count >= channel.get("maxAttempts", 6):
            row.status = "failed"
        else:
            row.status = "pending"
            row.next_attempt_at = now + timedelta(seconds=min(3600, 15 * 2 ** (row.attempt_count - 1)))
        outcome = row.status
    return counted(outcome)


def inventory_summary(session, actor, business_date=None):
    """Allowlisted monitoring projection. Never include raw event payloads."""
    from .inventory_read import overview

    view = overview(session, actor, business_date)
    report = {k: view[k] for k in ("businessDate", "batchId", "knownExpected", "unscanned")}
    report["shops"] = []
    report["alerts"] = []
    for row in view["shops"]:
        item = {k: row[k] for k in ("shopPk", "expected", "confirmed", "pendingVerification",
                                    "unsent", "workState", "closeout")}
        report["shops"].append(item)
        reasons = set()
        if row["primaryReason"]:
            reasons.add(row["primaryReason"]["code"])
        if item["expected"] is None:
            reasons.add("UNSCANNED")
        elif item["expected"] != sum(item[k] for k in ("confirmed", "pendingVerification", "unsent")):
            reasons.add("COUNT_MISMATCH")
        if item["pendingVerification"]:
            reasons.add("PENDING_VERIFICATION")
        if item["closeout"]["failed"]:
            reasons.add("CLOSEOUT_FAILED")
        if item["workState"] == "waiting_devices":
            reasons.add("WAITING_DEVICES")
        item["reasons"] = sorted(reasons)
        for reason in item["reasons"]:
            serials = row["waitingSerials"] if reason == "ORIGINAL_DEVICE_OFFLINE" else []
            for serial in serials or [None]:
                report["alerts"].append({"shopPk": item["shopPk"], "deviceSerial": serial,
                                             "reasonCode": reason, "version": row["eventVersion"]})
    return report


def inventory_alerts(session, report, fake_sender=None):
    """Run in an independent monitoring transaction. No configured external sink."""
    from hashlib import sha256
    from uuid import UUID

    from tts_erp_v2.db.models.publishing_daily import DailyEventOutbox

    if fake_sender is None:
        return 0
    sent = 0
    for alert in report["alerts"]:
        payload = dict(alert, businessDate=report["businessDate"])
        key = "inventory:" + sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        with session.begin_nested() as savepoint:
            inserted = session.scalar(insert(DailyEventOutbox).values(
                event_key=key, actor="system", kind="inventory.reminder", payload=payload,
                batch_id=UUID(report["batchId"]) if report["batchId"] else None,
            ).on_conflict_do_nothing(index_elements=["event_key"]).returning(DailyEventOutbox.id))
            if inserted is None:
                continue
            try:
                fake_sender(dict(payload, key=key))
            except Exception:  # noqa: BLE001 - isolate notification callbacks
                savepoint.rollback()
                continue
            sent += 1
    return sent


def notification_status(session):
    """Read-only, secret-free operational facts for CLI/API monitoring.

    Historical failures remain in counts. failedActiveCount concerns unhandled
    human incidents, not general channel health: acknowledgement, recheck or
    resolution retires that alert, as does a newer delivered/suppressed event
    for the same incident and channel. It never changes the delivery ledger.
    """
    now = session.scalar(select(func.clock_timestamp()))
    counts = dict.fromkeys(("pending", "sending", "delivered", "failed", "suppressed"), 0)
    for status, count in session.execute(select(DailyNotification.status, func.count()).group_by(DailyNotification.status)):
        counts[status] = count
    newer = aliased(DailyNotification)
    superseded = select(newer.id).where(
        newer.incident_id == DailyNotification.incident_id,
        newer.channel_id == DailyNotification.channel_id,
        newer.event_id > DailyNotification.event_id,
        newer.status.in_(["delivered", "suppressed"]),
    ).correlate(DailyNotification).exists()
    failed_active_count = session.scalar(select(func.count()).select_from(DailyNotification).join(
        DailyHold, DailyHold.id == DailyNotification.incident_id,
    ).where(
        DailyNotification.status == "failed", DailyHold.status == "awaiting_human",
        DailyHold.acknowledged_by.is_(None), ~superseded,
    ))
    backlog = DailyNotification.status.in_(["pending", "sending"])
    due_at = func.coalesce(DailyNotification.next_attempt_at, DailyNotification.created_at)
    expired = and_(DailyNotification.status == "sending", or_(DailyNotification.lease_expires_at.is_(None), DailyNotification.lease_expires_at <= now))
    due = and_(DailyNotification.status == "pending", due_at <= now)
    due_count, oldest_due = session.execute(select(func.count(), func.min(due_at)).where(due)).one()
    expired_count, oldest_expired = session.execute(select(func.count(), func.min(func.coalesce(DailyNotification.lease_expires_at, DailyNotification.created_at))).where(expired)).one()
    oldest_backlog = session.scalar(select(func.min(DailyNotification.created_at)).where(backlog))
    unconfigured_count, oldest_unconfigured = session.execute(select(func.count(), func.min(DailyEvent.created_at)).where(DailyEvent.notification_state == "unconfigured")).one()
    state, revision, enabled_count = "missing", None, 0
    try:
        revision = config(session)
        if revision:
            state = "enabled" if revision.payload["enabled"] else "disabled"
            enabled_count = sum(c["enabled"] for c in revision.payload["channels"])
    except NotificationError:
        state = "invalid"
    oldest_due = min((value for value in (oldest_due, oldest_expired) if value), default=None)
    return {"serverTime": now.isoformat(), "counts": counts, "failedActiveCount": failed_active_count,
        "backlogCount": sum(counts[k] for k in ("pending", "sending")),
        "oldestBacklogAt": oldest_backlog.isoformat() if oldest_backlog else None,
        "dueCount": due_count + expired_count, "oldestDueAt": oldest_due.isoformat() if oldest_due else None,
        "expiredLeaseCount": expired_count, "unconfiguredEventCount": unconfigured_count,
        "oldestUnconfiguredAt": oldest_unconfigured.isoformat() if oldest_unconfigured else None,
        "configState": state, "configVersion": str(revision.version) if revision else None,
        "enabledChannelCount": enabled_count}


def write_health(path, state):
    """Replace one owner-private JSON file; never expose a partially written beat."""
    if path is None:
        return
    target = Path(path)
    if target.is_symlink():
        raise NotificationError("HEALTH_FILE_SYMLINK_REJECTED")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         prefix=".daily-notification-", delete=False) as handle:
            temporary = handle.name
            os.chmod(temporary, 0o600)
            json.dump(state, handle, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def run_worker(factory, *, once=False, health_file=None, stop=None, sender=send_https, feishu_sender=send_feishu):
    stop = stop or threading.Event()
    timestamp = lambda: datetime.now(UTC).isoformat()
    state = {"schemaVersion": 1, "status": "starting", "pid": os.getpid(),
        "startedAt": timestamp(), "heartbeatAt": timestamp(), "lastSuccessAt": None,
        "consecutiveFailures": 0, "lastErrorCode": None,
        "counters": dict.fromkeys(("cycles", "attempted", "delivered", "failed", "suppressed"), 0),
        "notificationStatus": None}
    write_health(health_file, state)
    exit_code = 0
    last_sweep = 0.0
    while not stop.is_set():
        try:
            # Lease expiry/cutoff/closeout need a caller even when every phone
            # stopped; this worker is the always-on one.
            cycle_now = time.monotonic()
            run_sweep = cycle_now - last_sweep >= 30
            if run_sweep:
                last_sweep = cycle_now
            with factory() as session, session.begin():
                schedule_reminders(session)
                expand_pending(session)
                if run_sweep:
                    from .service import sweep_active_batches
                    sweep_active_batches(session)
            deadline = time.monotonic() + 5
            for _ in range(50):
                if stop.is_set() or time.monotonic() >= deadline:
                    break
                if not deliver_one(factory, sender=sender, feishu_sender=feishu_sender, counters=state["counters"]):
                    break
                state["heartbeatAt"] = timestamp()
                write_health(health_file, state)
            with factory() as session:
                state["notificationStatus"] = notification_status(session)
            state.update(status="ok", lastSuccessAt=timestamp(), consecutiveFailures=0, lastErrorCode=None)
            state["counters"]["cycles"] += 1
            exit_code = 0
        except Exception as error:  # noqa: BLE001
            # Exception bodies may contain database URLs, secret URLs or tokens.
            code = str(error) if isinstance(error, NotificationError) else "WORKER_CYCLE_FAILED"
            state.update(status="error", consecutiveFailures=state["consecutiveFailures"] + 1, lastErrorCode=code)
            exit_code = 1
        state["heartbeatAt"] = timestamp()
        write_health(health_file, state)
        print(json.dumps({"event": "daily_notification_cycle", "status": state["status"],
            "consecutiveFailures": state["consecutiveFailures"], "errorCode": state["lastErrorCode"]}), flush=True)
        if once:
            return exit_code
        stop.wait(10)
    state.update(status="stopped", heartbeatAt=timestamp())
    write_health(health_file, state)
    return exit_code


def main(argv=None):
    parser = argparse.ArgumentParser(description="ERP daily human-notification outbox")
    parser.add_argument("--once", action="store_true", help="one bounded pass, suitable for a service timer")
    parser.add_argument("--health-file", type=Path, help="owner-private atomic process heartbeat; parent directory must exist")
    args = parser.parse_args(argv)
    from tts_erp_v2.db.base import get_session_factory
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    return run_worker(get_session_factory(), once=args.once, health_file=args.health_file, stop=stop)


if __name__ == "__main__":
    raise SystemExit(main())
