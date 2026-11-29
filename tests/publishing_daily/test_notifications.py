from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from tts_erp_v2.db.models.config import RuntimeConfigItem, RuntimeConfigRevision
from tts_erp_v2.db.models.publishing_daily import DailyEvent, DailyHold, DailyNotification
from tts_erp_v2.publishing.daily import feishu_notification as feishu
from tts_erp_v2.publishing.daily import notifications as notices
from tts_erp_v2.publishing.daily import notification_transport as transport
from tts_erp_v2.runtime_config.repository import upsert_secret

pytestmark = [pytest.mark.domain_api]


@pytest.fixture
def setup(db_session, monkeypatch):
    # Each test owns one configuration key in an externally rolled-back transaction.
    key = "TEST_daily_notifications_" + uuid4().hex
    monkeypatch.setattr(notices, "CONFIG_KEY", key)
    factory = sessionmaker(bind=db_session.connection(), join_transaction_mode="create_savepoint", expire_on_commit=False)
    channel = {"id": "TEST_hook", "enabled": True, "urlRef": "secret://test_daily_hook_" + uuid4().hex,
        "allowedHosts": ["example.com"], "events": ["captcha.required", "captcha.resolved"], "maxAttempts": 3}
    upsert_secret(db_session, name=channel["urlRef"][9:], value="https://example.com/secret-path")
    db_session.add(RuntimeConfigItem(config_key=key, display_name="TEST daily", json_schema={}, published_version=1))
    db_session.flush()
    db_session.add(RuntimeConfigRevision(config_key=key, version=1,
        payload={"enabled": True, "publicBaseUrl": "https://erp.example.com/tts", "channels": [channel]}, created_by="TEST_actor"))
    hold = DailyHold(kind="captcha", scope_type="device", scope_key="TEST_phone_" + uuid4().hex,
                     created_by="TEST_actor", facts={})
    db_session.add(hold)
    db_session.flush()
    event = DailyEvent(incident_id=hold.id, event_key="TEST_" + uuid4().hex, kind="captcha.required",
                       actor="TEST_actor", payload={}, notification_state="pending")
    db_session.add(event)
    db_session.commit()
    return factory, hold.id, event.id


def test_expansion_is_deduplicated_and_contains_no_endpoint(setup):
    factory, hold_id, event_id = setup
    with factory() as s, s.begin():
        assert notices.expand_pending(s) == 1
        assert notices.expand_pending(s) == 0
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        assert row.status == "pending"
        assert "secret-path" not in str(row.payload)
        assert row.payload["event"]["eventId"] == str(event_id)
        assert row.payload["event"]["url"] == f"https://erp.example.com/tts/v2/pages/daily-video?incidentId={hold_id}"
        assert row.payload["event"]["path"].startswith("/tts/v2/pages/")


def test_failed_delivery_survives_restart_without_releasing_hold(setup):
    factory, hold_id, _ = setup
    with factory() as s, s.begin():
        notices.expand_pending(s)
    sent = []
    def unavailable(*args):
        sent.append(args[3])
        return 503
    assert notices.deliver_one(factory, sender=unavailable)
    with factory() as s, s.begin():
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        assert (row.status, row.attempt_count) == ("retrying", 1)
        row.next_attempt_at = s.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
    assert notices.deliver_one(factory, sender=lambda *args: sent.append(args[3]) or 200)
    with factory() as s:
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        assert row.status == "delivered"
        assert sent[0] == sent[1]
        assert s.get(DailyHold, hold_id).status == "awaiting_human"


def test_resolved_incident_suppresses_stale_required_delivery(setup):
    factory, hold_id, _ = setup
    with factory() as s, s.begin():
        notices.expand_pending(s)
        s.get(DailyHold, hold_id).status = "resolved"
    assert notices.deliver_one(factory, sender=lambda *args: pytest.fail("stale notification sent"))
    with factory() as s:
        assert s.scalar(select(DailyNotification.status).where(DailyNotification.incident_id == hold_id)) == "suppressed"


def test_secret_rotation_cannot_retarget_queued_delivery(setup):
    factory, hold_id, _ = setup
    with factory() as s, s.begin():
        notices.expand_pending(s)
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        upsert_secret(s, name=row.payload["channel"]["urlRef"][9:], value="https://example.com/new-target")
    notices.deliver_one(factory, sender=lambda *args: pytest.fail("retargeted delivery sent"))
    with factory() as s:
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        assert row.status == "failed"
        assert row.last_error == "NOTIFICATION_SECRET_CHANGED"


def test_unconfigured_event_remains_visible_and_can_expand_later(setup, monkeypatch):
    factory, _, event_id = setup
    original = notices.CONFIG_KEY
    monkeypatch.setattr(notices, "CONFIG_KEY", "TEST_missing")
    with factory() as s, s.begin():
        assert notices.expand_pending(s) == 0
        assert s.get(DailyEvent, event_id).notification_state == "unconfigured"
    monkeypatch.setattr(notices, "CONFIG_KEY", original)
    with factory() as s, s.begin():
        s.get(DailyEvent, event_id).notification_retry_at = None
        s.flush()
        assert notices.expand_pending(s) == 1


@pytest.mark.parametrize("url", ["http://example.com/hook", "https://bad.com/hook", "https://u:p@example.com/hook", "https://example.com:444/hook"])
def test_webhook_rejects_unapproved_destination_before_network(url):
    with pytest.raises(notices.NotificationError, match="DESTINATION_REJECTED"):
        notices.send_https(url, None, {}, "TEST_event", ["example.com"])


def test_private_dns_rejected(monkeypatch):
    monkeypatch.setattr(transport.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("127.0.0.1", 443))])
    with pytest.raises(notices.NotificationError, match="ADDRESS_REJECTED"):
        notices.send_https("https://example.com/hook", None, {}, "TEST_event", ["example.com"])


def test_unmatched_old_events_do_not_starve_new_notification(setup):
    factory, hold_id, event_id = setup
    with factory() as s, s.begin():
        s.get(DailyEvent, event_id).kind = "TEST_unmatched"
        for _ in range(50):
            s.add(DailyEvent(incident_id=hold_id, event_key="TEST_" + uuid4().hex,
                kind="TEST_unmatched", actor="TEST_actor", payload={}, notification_state="pending"))
        s.flush()
        s.add(DailyEvent(incident_id=hold_id, event_key="TEST_" + uuid4().hex,
            kind="captcha.required", actor="TEST_actor", payload={}, notification_state="pending"))
    with factory() as s, s.begin():
        assert notices.expand_pending(s) == 0
    with factory() as s, s.begin():
        assert notices.expand_pending(s) == 1


def test_channel_reminder_interval_and_ack_suppression(setup):
    factory, hold_id, _ = setup
    with factory() as s, s.begin():
        revision = s.scalar(select(RuntimeConfigRevision).where(RuntimeConfigRevision.config_key == notices.CONFIG_KEY))
        first = {**revision.payload["channels"][0], "events": ["captcha.reminder"], "reminderSeconds": 300}
        second = {**first, "id": "TEST_daily", "reminderSeconds": 86400}
        revision.payload = {**revision.payload, "channels": [first, second]}
        s.get(DailyHold, hold_id).created_at = s.scalar(select(func.clock_timestamp())) - timedelta(seconds=650)
    with factory() as s, s.begin():
        notices.schedule_reminders(s)
        notices.expand_pending(s)
        rows = list(s.scalars(select(DailyNotification).where(DailyNotification.incident_id == hold_id)))
        assert len(rows) == 1
        assert rows[0].channel_id == first["id"]
        s.get(DailyHold, hold_id).acknowledged_by = "TEST_human"
    assert notices.deliver_one(factory, sender=lambda *a: pytest.fail("acknowledged reminder sent"))
    with factory() as s:
        assert s.scalar(select(DailyNotification.status).where(DailyNotification.incident_id == hold_id)) == "suppressed"


def test_crashed_last_attempt_is_not_sent_beyond_retry_budget(setup):
    factory, hold_id, _ = setup
    with factory() as s, s.begin():
        notices.expand_pending(s)
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        row.status, row.attempt_count = "sending", 3
        row.lease_expires_at = s.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
    assert notices.deliver_one(factory, sender=lambda *a: pytest.fail("budget-exhausted delivery sent"))
    with factory() as s:
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        assert row.status == "failed" and row.attempt_count == 3
        assert row.last_error == "NOTIFICATION_ATTEMPTS_EXHAUSTED"


def test_notification_status_exposes_backlog_without_secrets(setup):
    factory, hold_id, event_id = setup
    with factory() as s, s.begin():
        notices.expand_pending(s)
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        row.status = "sending"
        row.lease_expires_at = s.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
        s.get(DailyEvent, event_id).notification_state = "unconfigured"
        s.flush()
        status = notices.notification_status(s)
        assert status["counts"]["sending"] >= 1
        assert status["backlogCount"] >= 1 and status["dueCount"] >= 1
        assert status["expiredLeaseCount"] >= 1 and status["unconfiguredEventCount"] >= 1
        assert status["oldestBacklogAt"] and status["oldestDueAt"] and status["oldestUnconfiguredAt"]
        assert status["configState"] == "enabled" and status["configVersion"] == "1"
        assert status["enabledChannelCount"] == 1
        assert "secret-path" not in str(status) and "secret://" not in str(status)


@pytest.mark.parametrize("hold_status,acknowledged_by", [
    ("resolved", None), ("resolution_check_requested", None),
    ("acknowledged", "TEST_human"), ("awaiting_human", "TEST_human"),
])
def test_handled_incident_retires_failure_alert_without_changing_history(setup, hold_status, acknowledged_by):
    factory, hold_id, _ = setup
    with factory() as s, s.begin():
        notices.expand_pending(s)
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        row.status = "failed"
        s.flush()
        before = notices.notification_status(s)
        assert before["failedActiveCount"] >= 1
        hold = s.get(DailyHold, hold_id)
        hold.status, hold.acknowledged_by = hold_status, acknowledged_by
        s.flush()
        after = notices.notification_status(s)
        assert after["failedActiveCount"] == before["failedActiveCount"] - 1
        assert after["counts"]["failed"] == before["counts"]["failed"]
        assert row.status == "failed"


@pytest.mark.parametrize("new_status,other_channel,retires", [
    ("delivered", False, True), ("suppressed", False, True),
    ("retrying", False, False), ("delivered", True, False),
])
def test_failure_alert_requires_later_same_incident_channel_recovery(setup, new_status, other_channel, retires):
    factory, hold_id, _ = setup
    with factory() as s, s.begin():
        notices.expand_pending(s)
        failed = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        failed.status = "failed"
        s.flush()
        before = notices.notification_status(s)
        event = DailyEvent(incident_id=hold_id, event_key="TEST_" + uuid4().hex,
            kind="captcha.reminder", actor="TEST_actor", payload={}, notification_state="expanded")
        s.add(event)
        s.flush()
        assert event.id > failed.event_id
        s.add(DailyNotification(event_id=event.id, incident_id=hold_id,
            channel_id="TEST_other" if other_channel else failed.channel_id,
            config_version=failed.config_version, dedupe_key="TEST_" + uuid4().hex,
            status=new_status, payload={}))
        s.flush()
        after = notices.notification_status(s)
        assert after["failedActiveCount"] == before["failedActiveCount"] - int(retires)
        assert after["counts"]["failed"] == before["counts"]["failed"]
        assert failed.status == "failed"


def test_enabled_configuration_requires_public_root_and_supported_format():
    with pytest.raises(notices.NotificationError, match="PUBLIC_BASE_URL_INVALID"):
        notices.validate_config({"enabled": True, "channels": []})
    with pytest.raises(notices.NotificationError, match="NOTIFICATION_CONFIG_INVALID"):
        notices.validate_config({"enabled": True, "publicBaseUrl": "https://erp.example.com/tts",
            "channels": [{"id": "TEST", "enabled": True, "format": "unsupported-bot",
                "urlRef": "secret://test", "allowedHosts": ["example.com"]}]})


def test_worker_health_reports_delivery_separately_from_hold(setup, tmp_path):
    import json
    factory, hold_id, _ = setup
    path = tmp_path / "health.json"
    assert notices.run_worker(factory, once=True, health_file=path, sender=lambda *a: 204) == 0
    health = json.loads(path.read_text())
    assert health["schemaVersion"] == 1 and health["status"] == "ok"
    assert health["lastSuccessAt"] and health["consecutiveFailures"] == 0
    assert health["counters"]["attempted"] == health["counters"]["delivered"] == 1
    assert health["notificationStatus"]["configState"] == "enabled"
    with factory() as s:
        assert s.get(DailyHold, hold_id).status == "awaiting_human"


def test_worker_health_failure_is_safe_and_atomic(tmp_path, capsys):
    import json
    path = tmp_path / "health.json"
    def unavailable():
        raise RuntimeError("postgres://TEST_SECRET_PASSWORD@private-host/production")
    assert notices.run_worker(unavailable, once=True, health_file=path) == 1
    health = json.loads(path.read_text())
    assert health["status"] == "error" and health["consecutiveFailures"] == 1
    assert health["lastErrorCode"] == "WORKER_CYCLE_FAILED"
    assert health["lastSuccessAt"] is None
    assert "TEST_SECRET_PASSWORD" not in path.read_text() + capsys.readouterr().out
    assert list(tmp_path.iterdir()) == [path]


def _configure_feishu(factory, *, second_channel=False):
    with factory() as s, s.begin():
        revision = s.scalar(select(RuntimeConfigRevision).where(RuntimeConfigRevision.config_key == notices.CONFIG_KEY))
        channel = {**revision.payload["channels"][0], "format": "feishu", "allowedHosts": ["open.feishu.cn"],
            "signingSecretRef": "secret://test_daily_sign_" + uuid4().hex}
        url = "https://open.feishu.cn/open-apis/bot/v2/hook/TEST_" + uuid4().hex
        upsert_secret(s, name=channel["urlRef"][9:], value=url)
        upsert_secret(s, name=channel["signingSecretRef"][9:], value="TEST_signing_secret")
        channels = [channel]
        if second_channel:
            other = {**channel, "id": "TEST_second", "urlRef": "secret://test_other_ref_" + uuid4().hex}
            upsert_secret(s, name=other["urlRef"][9:], value=url)
            channels.append(other)
        revision.payload = {**revision.payload, "channels": channels}
    return channel, url


@pytest.mark.parametrize("changes", [
    {"format": []}, {"format": {}}, {"format": "feishu", "allowedHosts": ["example.com"]},
    {"format": "feishu", "authRef": "secret://test_auth"},
    {"format": "generic", "signingSecretRef": "secret://test_sign"},
    {"signingSecretRef": "TEST_plaintext_secret"}, {"signingSecret": "TEST_plaintext_secret"},
])
def test_invalid_provider_config_is_a_safe_validation_error(setup, changes):
    factory, _, _ = setup
    channel, _ = _configure_feishu(factory)
    with pytest.raises(notices.NotificationError, match="NOTIFICATION_CONFIG_INVALID"):
        notices.validate_config({"enabled": True, "publicBaseUrl": "https://erp.example.com/tts",
            "channels": [{**channel, **changes}]})


def test_feishu_worker_routes_without_auth_or_secret_in_payload_or_health(setup, tmp_path, capsys):
    import json
    factory, hold_id, _ = setup
    channel, url = _configure_feishu(factory)
    sent = []
    def feishu_sender(destination, signing_secret, payload, event_id, hosts):
        assert destination == url and signing_secret == "TEST_signing_secret"
        assert hosts == ["open.feishu.cn"] and event_id.endswith(":" + channel["id"])
        assert "TEST_signing_secret" not in str(payload) and url not in str(payload)
        sent.append(event_id)
        return 200
    health = tmp_path / "health.json"
    assert notices.run_worker(factory, once=True, health_file=health,
        sender=lambda *a: pytest.fail("feishu routed to generic sender"), feishu_sender=feishu_sender) == 0
    with factory() as s:
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        assert row.status == "delivered" and row.attempt_count == 1
        assert row.payload["secretFingerprints"]["signingSecretRef"]
        assert "TEST_signing_secret" not in str(row.payload) and url not in str(row.payload)
        assert s.get(DailyHold, hold_id).status == "awaiting_human"
    assert len(sent) == 1 and json.loads(health.read_text())["counters"]["delivered"] == 1
    output = health.read_text() + capsys.readouterr().out
    assert "TEST_signing_secret" not in output and url not in output


def test_feishu_business_failure_retries_same_event_without_clearing_hold(setup):
    factory, hold_id, _ = setup
    _configure_feishu(factory)
    with factory() as s, s.begin():
        notices.expand_pending(s)
    sent = []
    def rejected(*args):
        sent.append(args[3])
        feishu.check_receipt(200, b'{"code":11232,"msg":"TEST_PRIVATE_RESPONSE"}')
    assert notices.deliver_one(factory, feishu_sender=rejected)
    with factory() as s, s.begin():
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        assert row.status == "retrying" and row.attempt_count == 1 and row.last_error == "FEISHU_RATE_LIMITED"
        now = s.scalar(select(func.clock_timestamp()))
        row.next_attempt_at = now - timedelta(seconds=1)
        row.last_attempt_at = now - timedelta(seconds=2)
    assert notices.deliver_one(factory, feishu_sender=lambda *args: sent.append(args[3]) or 200)
    with factory() as s:
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        assert row.status == "delivered" and row.attempt_count == 2
        assert sent[0] == sent[1] and s.get(DailyHold, hold_id).status == "awaiting_human"


def test_rotated_feishu_signing_secret_cannot_mutate_frozen_delivery(setup):
    factory, hold_id, _ = setup
    channel, _ = _configure_feishu(factory)
    with factory() as s, s.begin():
        notices.expand_pending(s)
        upsert_secret(s, name=channel["signingSecretRef"][9:], value="TEST_rotated_secret")
    assert notices.deliver_one(factory, feishu_sender=lambda *a: pytest.fail("changed signing secret sent"))
    with factory() as s:
        row = s.scalar(select(DailyNotification).where(DailyNotification.incident_id == hold_id))
        assert row.status == "failed" and row.attempt_count == 0
        assert row.last_error == "NOTIFICATION_SECRET_CHANGED"
        assert s.get(DailyHold, hold_id).status == "awaiting_human"


def test_feishu_rate_bucket_shares_url_fingerprint_and_defers_without_attempt(setup):
    factory, hold_id, _ = setup
    _configure_feishu(factory, second_channel=True)
    with factory() as s, s.begin():
        assert notices.expand_pending(s) == 2
        rows = list(s.scalars(select(DailyNotification).where(DailyNotification.incident_id == hold_id).order_by(DailyNotification.channel_id)))
        first, second = rows
        assert first.payload["channel"]["urlRef"] != second.payload["channel"]["urlRef"]
        assert first.payload["secretFingerprints"]["urlRef"] == second.payload["secretFingerprints"]["urlRef"]
        first.status, first.attempt_count = "delivered", 1
        # A known future admission boundary makes the deferral deterministic
        # even on a slow runner; no sleep or wall-clock race in this test.
        latest = s.scalar(select(func.clock_timestamp())) + timedelta(seconds=30)
        first.last_attempt_at = latest
        first_id, second_id = first.id, second.id
    assert notices.deliver_one(factory, feishu_sender=lambda *a: pytest.fail("rate-limited message sent"))
    with factory() as s, s.begin():
        second = s.get(DailyNotification, second_id)
        assert second.status == "pending" and second.attempt_count == 0
        assert second.last_attempt_at is None and second.next_attempt_at == latest + timedelta(milliseconds=650)
        assert second.lease_owner is None and second.lease_expires_at is None
        now = s.scalar(select(func.clock_timestamp()))
        s.get(DailyNotification, first_id).last_attempt_at = now - timedelta(seconds=2)
        second.next_attempt_at = now - timedelta(seconds=1)
    assert notices.deliver_one(factory, feishu_sender=lambda *a: 200)
    with factory() as s:
        second = s.get(DailyNotification, second_id)
        assert second.status == "delivered" and second.attempt_count == 1


def test_two_postgres_workers_serialize_feishu_admission_without_holding_lock_during_send(db_engine, monkeypatch):
    # Independent committed sessions exercise SKIP LOCKED plus the shared
    # destination mutex. Configuration/decryption and the network are fakes.
    suffix = uuid4().hex
    fingerprint = "TEST_feishu_" + suffix
    channel = {"id": "TEST_hook_" + suffix, "format": "feishu", "enabled": True,
        "urlRef": "secret://test_hook_" + suffix, "allowedHosts": ["open.feishu.cn"], "maxAttempts": 3}
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with factory() as s, s.begin():
        hold = DailyHold(kind="captcha", scope_type="device", scope_key="TEST_phone_" + suffix, created_by="TEST_actor")
        s.add(hold)
        s.flush()
        hold_id = hold.id
        for index in range(2):
            event = DailyEvent(incident_id=hold_id, event_key=f"TEST_{suffix}_{index}", kind="captcha.required",
                actor="TEST_actor", payload={}, notification_state="expanded")
            s.add(event)
            s.flush()
            s.add(DailyNotification(event_id=event.id, incident_id=hold_id, channel_id=channel["id"],
                config_version="TEST_1", dedupe_key=f"TEST_{suffix}_{index}", status="pending",
                payload={"channel": channel, "event": {"kind": "captcha.required"},
                         "secretFingerprints": {"urlRef": fingerprint}}))
    monkeypatch.setattr(notices, "config", lambda s: SimpleNamespace(payload={"enabled": True, "channels": [channel]}))
    monkeypatch.setattr(notices, "_fingerprints", lambda s, c: {"urlRef": fingerprint})
    monkeypatch.setattr(notices, "_secret_row", lambda s, ref: SimpleNamespace(encrypted_value="TEST_cipher"))
    monkeypatch.setattr(notices, "decrypt", lambda value: "TEST_url")
    barrier = Barrier(2)
    actual_lock = notices.advisory_lock
    def lock(s, key):
        barrier.wait(timeout=10)
        actual_lock(s, key)
    monkeypatch.setattr(notices, "advisory_lock", lock)
    sent = []
    def sender(*args):
        # A separate connection can acquire the bucket now: admission committed
        # and released its lock before the simulated network call.
        with factory() as s, s.begin():
            s.execute(select(func.set_config("lock_timeout", "1000", True)))
            actual_lock(s, "notification-feishu:" + fingerprint)
        sent.append(args[3])
        return 200
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: notices.deliver_one(factory, feishu_sender=sender), range(2)))
        assert results == [True, True]
        with factory() as s:
            rows = list(s.scalars(select(DailyNotification).where(DailyNotification.incident_id == hold_id)))
            stamps = sorted(row.last_attempt_at for row in rows if row.last_attempt_at is not None)
            assert 1 <= len(sent) == len(stamps) <= 2
            assert sum(row.attempt_count for row in rows) == len(sent)
            if len(stamps) == 2:  # Slow runners may legitimately admit both.
                assert (stamps[1] - stamps[0]).total_seconds() >= 0.65
            for row in rows:
                if row.status == "pending":
                    assert row.attempt_count == 0 and row.next_attempt_at >= stamps[0] + timedelta(milliseconds=650)
                else:
                    assert row.status == "delivered"
    finally:
        with factory() as s, s.begin():
            s.execute(delete(DailyNotification).where(DailyNotification.incident_id == hold_id))
            s.execute(delete(DailyEvent).where(DailyEvent.incident_id == hold_id))
            s.execute(delete(DailyHold).where(DailyHold.id == hold_id))
