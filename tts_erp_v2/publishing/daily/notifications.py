"""Durable human notifications, independent of executor/model lifetime.

Delivery is at least once. Receivers deduplicate X-Event-Id; neither a delivered
message nor a human acknowledgement releases the physical-device hold.
"""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import socket
import ssl
import time
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from tts_erp_v2.db.models.config import RuntimeConfigItem, RuntimeConfigSecret
from tts_erp_v2.db.models.publishing_daily import DailyEvent, DailyHold, DailyNotification
from tts_erp_v2.proxy.token_service import decrypt
from tts_erp_v2.publishing.daily.repository import add_event, lock_event_stream
from tts_erp_v2.runtime_config.repository import published_revision
from tts_erp_v2.runtime_config.validation import is_secret_reference

CONFIG_KEY = "publishing.daily_notifications.v1"
EVENTS = {"captcha.required", "captcha.resolved", "captcha.reminder"}


class NotificationError(ValueError):
    """A safe code only: exception text must never contain a destination/token."""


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
            or not isinstance(hosts, list) or not hosts or not all(isinstance(h, str) and h and "/" not in h and "*" not in h for h in hosts)
            or not isinstance(channel.get("events", []), list)
            or not all(isinstance(event, str) for event in channel.get("events", []))
            or not set(channel.get("events", [])) <= EVENTS
            or type(channel.get("maxAttempts", 6)) is not int or not 1 <= channel.get("maxAttempts", 6) <= 12
            or type(channel.get("reminderSeconds", 1800)) is not int or not 300 <= channel.get("reminderSeconds", 1800) <= 86400
            or not isinstance(channel.get("deviceSerials", []), list)
            or not all(isinstance(s, str) for s in channel.get("deviceSerials", []))):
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
            for key in ("urlRef", "authRef") if channel.get(key)}


def _payload(event, hold, channel, fingerprints):
    # No screenshots, captions, filesystem paths, endpoint URLs or session tokens.
    return {"event": {"eventId": str(event.id), "incidentId": str(hold.id),
        "batchId": str(hold.batch_id) if hold.batch_id else None, "kind": event.kind,
        "device": "…" + hold.scope_key[-4:], "status": hold.status,
        "message": "请人工处理手机验证码；处理后在每日发布页面点击‘已处理，请检查’。"
                   if event.kind != "captcha.resolved" else "验证码复查通过。",
        "path": f"/v2/pages/daily-video?incidentId={hold.id}"},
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
                payload=_payload(event, hold, channel, fingerprints)).on_conflict_do_nothing(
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


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect the validated public IP, with TLS SNI/hostname verification intact."""
    def __init__(self, hostname, address, port):
        super().__init__(hostname, port=port, timeout=10, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        self.sock = socket.create_connection((self.address, self.port), timeout=self.timeout)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


def send_https(url, auth, payload, event_id, allowed_hosts):
    try:
        parts = urlsplit(url)
        port = parts.port or 443
        host = (parts.hostname or "").lower()
        if (parts.scheme != "https" or host not in {h.lower() for h in allowed_hosts}
            or parts.username or parts.password or parts.fragment or port != 443):
            raise NotificationError("WEBHOOK_DESTINATION_REJECTED")
        addresses = {r[4][0] for r in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
        if not addresses or any(not ipaddress.ip_address(a).is_global for a in addresses):
            raise NotificationError("WEBHOOK_ADDRESS_REJECTED")
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json", "X-Event-Id": event_id}
        if auth:
            headers["Authorization"] = auth
        connection = PinnedHTTPSConnection(host, sorted(addresses)[0], port)
        try:
            connection.request("POST", (parts.path or "/") + ("?" + parts.query if parts.query else ""), data, headers)
            response = connection.getresponse()
            # Never retain response bodies (which can echo secrets), never follow redirects.
            status = response.status
            response.read(1024)
        finally:
            connection.close()
        return status
    except NotificationError:
        raise
    except Exception:
        raise NotificationError("WEBHOOK_TRANSPORT_FAILED") from None


def deliver_one(session_factory, *, sender=send_https, owner=None):
    owner = owner or str(uuid4())
    with session_factory() as session, session.begin():
        now = session.scalar(select(func.clock_timestamp()))
        row = session.scalar(select(DailyNotification).where(or_(
            and_(DailyNotification.status.in_(["pending", "retrying"]), or_(DailyNotification.next_attempt_at.is_(None), DailyNotification.next_attempt_at <= now)),
            and_(DailyNotification.status == "sending", DailyNotification.lease_expires_at < now)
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
                return True
            if _fingerprints(session, channel) != row.payload["secretFingerprints"]:
                raise NotificationError("NOTIFICATION_SECRET_CHANGED")
            url = decrypt(_secret_row(session, channel["urlRef"]).encrypted_value)
            auth = decrypt(_secret_row(session, channel["authRef"]).encrypted_value) if channel.get("authRef") else None
        except Exception as error:
            row.status = "failed"
            row.last_error = str(error) if isinstance(error, NotificationError) else "NOTIFICATION_SECRET_UNAVAILABLE"
            row.updated_at = now
            return True
        row.status, row.lease_owner = "sending", owner
        row.lease_expires_at = now + timedelta(seconds=60)
        row.attempt_count += 1
        row.last_attempt_at = now
        row.updated_at = now
        delivery_id, event_payload, dedupe_key = row.id, row.payload["event"], row.dedupe_key
    failure = None
    try:
        status = sender(url, auth, event_payload, dedupe_key, channel["allowedHosts"])
        if not 200 <= status < 300:
            failure = f"WEBHOOK_HTTP_{int(status)}"
    except Exception as error:
        failure = str(error) if isinstance(error, NotificationError) else "WEBHOOK_TRANSPORT_FAILED"
    with session_factory() as session, session.begin():
        row = session.scalar(select(DailyNotification).where(DailyNotification.id == delivery_id).with_for_update())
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
            row.status = "retrying"
            row.next_attempt_at = now + timedelta(seconds=min(3600, 15 * 2 ** (row.attempt_count - 1)))
    return True


def main():
    parser = argparse.ArgumentParser(description="ERP daily human-notification outbox")
    parser.add_argument("--once", action="store_true", help="one bounded pass, suitable for a service timer")
    args = parser.parse_args()
    from tts_erp_v2.db.base import get_session_factory
    factory = get_session_factory()
    while True:
        with factory() as session, session.begin():
            schedule_reminders(session)
            expand_pending(session)
        for _ in range(50):
            if not deliver_one(factory):
                break
        if args.once:
            return
        time.sleep(10)


if __name__ == "__main__":
    main()
