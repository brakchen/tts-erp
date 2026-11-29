from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from tts_erp_v2.db.models.config import RuntimeConfigItem, RuntimeConfigRevision
from tts_erp_v2.db.models.publishing_daily import DailyEvent, DailyHold, DailyNotification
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
