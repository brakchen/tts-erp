"""Read-only daily operations contracts; run through the isolated runner."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyExecutionSession,
    DailyExecutorGrant,
    DailyResourceLease,
)
from tts_erp_v2.publishing.daily import notifications
from tts_erp_v2.publishing.daily import operations as O

pytestmark = [pytest.mark.domain_publishing]
LIMITS = O.Thresholds(60, 600, 120, 90)


@pytest.fixture
def notification_status(monkeypatch):
    value = {
        "serverTime": datetime.now(UTC).isoformat(),
        "counts": {key: 0 for key in ("pending", "sending", "delivered", "failed", "suppressed")},
        "backlogCount": 0, "oldestBacklogAt": None, "dueCount": 0, "oldestDueAt": None,
        "expiredLeaseCount": 0, "failedActiveCount": 0, "unconfiguredEventCount": 0, "oldestUnconfiguredAt": None,
        "configState": "enabled", "configVersion": "TEST_version", "enabledChannelCount": 1,
    }
    monkeypatch.setattr(notifications, "notification_status", lambda session: deepcopy(value), raising=False)
    return value


def batch(db):
    row = DailyBatch(workflow_key=f"TEST_workflow_{uuid4()}", business_date=date(2026, 11, 30),
        policy_version="v1", created_by="TEST_private_actor")
    db.add(row)
    db.flush()
    return row


def action(db, parent, now, **changes):
    values = {"batch_id": parent.id, "logical_key": f"TEST_action_{uuid4()}", "operation": "publish_one",
              "shop_pk": 4, "device_serial": "TEST_private_serial", "resources": ["device:TEST_private_serial"],
              "input": {"sessionToken": "TEST_RAW_SECRET", "caption": "TEST_private_caption"},
              "input_hash": "a" * 64, "status": "queued", "created_at": now - timedelta(minutes=10)}
    row = DailyAction(**{**values, **changes})
    db.add(row)
    db.flush()
    return row


def probe(db, parent, **kwargs):
    return O.operations_status(db, LIMITS, workflow_key=parent.workflow_key, business_date=parent.business_date, **kwargs)


def codes(result):
    return {check["code"] for check in result["checks"]}


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_probe_requires_explicit_positive_thresholds(value):
    with pytest.raises(ValueError, match="INVALID_THRESHOLD"):
        O.Thresholds(value, 1, 1, 1)


def test_expected_batch_is_exact_and_other_day_does_not_hide_missing(db_session, notification_status):
    parent = batch(db_session)
    result = O.operations_status(db_session, LIMITS, workflow_key=parent.workflow_key,
        business_date=parent.business_date + timedelta(days=1))
    assert codes(result) == {"EXPECTED_BATCH_MISSING"}
    assert result["observations"]["batches"]["count"] == 0
    with pytest.raises(ValueError, match="WORKFLOW_AND_DATE_REQUIRED_TOGETHER"):
        O.operations_status(db_session, LIMITS, workflow_key=parent.workflow_key)


def test_observation_does_not_autoflush_callers_pending_changes(db_session, notification_status):
    pending = DailyBatch(workflow_key=f"TEST_pending_{uuid4()}", business_date=date(2026, 11, 30),
        policy_version="v1", created_by="TEST_actor")
    db_session.add(pending)
    result = probe(db_session, pending)
    assert pending in db_session.new
    assert result["observations"]["batches"]["count"] == 0
    assert "EXPECTED_BATCH_MISSING" in codes(result)


def test_probe_reports_old_live_and_quarantine_without_expiring_or_repairing(db_session, notification_status):
    parent = batch(db_session)
    now = db_session.scalar(select(func.clock_timestamp()))
    row = action(db_session, parent, now, status="leased", write_intent=True,
        started_at=now - timedelta(minutes=20), lease_expires_at=now - timedelta(seconds=1))
    resource = DailyResourceLease(resource_key=f"device:TEST_private_{uuid4()}", action_id=row.id,
        state="quarantined")
    db_session.add(resource)
    db_session.flush()
    result = probe(db_session, parent)
    assert {"ACTION_LEASE_EXPIRED", "LIVE_ACTION_AGE_EXCEEDED", "RESOURCE_QUARANTINED"} <= codes(result)
    db_session.refresh(row)
    db_session.refresh(resource)
    assert row.status == "leased" and row.write_intent is True and row.finished_at is None
    assert resource.state == "quarantined"
    serialized = json.dumps(result)
    for private in ("TEST_RAW_SECRET", "TEST_private_actor", "TEST_private_serial", "TEST_private_caption"):
        assert private not in serialized


@pytest.mark.parametrize("mismatch", [None, "shop", "resources", "operation", "stale", "revoked", "version"])
def test_executor_observation_requires_recent_full_current_scope(db_session, notification_status, mismatch):
    parent = batch(db_session)
    now = db_session.scalar(select(func.clock_timestamp()))
    row = action(db_session, parent, now)
    actor = f"TEST_actor_{uuid4()}"
    resource_keys = row.resources if mismatch != "resources" else ["device:TEST_other"]
    operation_names = [row.operation] if mismatch != "operation" else ["verify_submission"]
    shops = [row.shop_pk] if mismatch != "shop" else [5]
    db_session.add(DailyExecutorGrant(actor=actor, resources=resource_keys, operations=operation_names,
        shop_pks=shops, version=2 if mismatch == "version" else 1, enabled=mismatch != "revoked"))
    db_session.add(DailyExecutionSession(actor=actor, request_id=str(uuid4()), token_hash="TEST_SECRET_HASH",
        client_instance="TEST_private_host", protocol_version="1", resources=resource_keys,
        operations=operation_names, shop_pks=shops, grant_version=1,
        last_seen_at=now - timedelta(minutes=3) if mismatch == "stale" else now))
    db_session.flush()
    result = probe(db_session, parent)
    assert result["observations"]["queuedWithoutRecentExecutor"]["count"] == (0 if mismatch is None else 1)
    assert ("QUEUED_WITHOUT_RECENT_COMPATIBLE_EXECUTOR" in codes(result)) is (mismatch is not None)
    assert "TEST_SECRET_HASH" not in json.dumps(result)


def test_notifications_age_uses_due_time_and_does_not_accelerate_retry(db_session, notification_status):
    parent = batch(db_session)
    old = (db_session.scalar(select(func.clock_timestamp())) - timedelta(minutes=10)).isoformat()
    notification_status.update(backlogCount=1, oldestBacklogAt=old)
    notification_status["counts"]["pending"] = 1
    # An old row whose next attempt is still in the future is not overdue.
    assert codes(probe(db_session, parent)) == set()
    notification_status.update(dueCount=1, oldestDueAt=old, expiredLeaseCount=1, failedActiveCount=3,
        unconfiguredEventCount=2, oldestUnconfiguredAt=old)
    notification_status["counts"]["failed"] = 3
    assert codes(probe(db_session, parent)) == {
        "NOTIFICATION_FAILED", "NOTIFICATION_SEND_LEASE_EXPIRED",
        "NOTIFICATION_DUE_AGE_EXCEEDED", "NOTIFICATION_UNCONFIGURED_AGE_EXCEEDED",
    }


def test_historical_notification_failure_does_not_page_forever(db_session, notification_status):
    parent = batch(db_session)
    notification_status["counts"]["failed"] = 5
    notification_status["failedActiveCount"] = 0
    result = probe(db_session, parent)
    assert "NOTIFICATION_FAILED" not in codes(result)
    assert result["notifications"]["counts"]["failed"] == 5


def test_notification_channel_requirement_is_explicit(db_session, notification_status):
    parent = batch(db_session)
    notification_status.update(configState="disabled", enabledChannelCount=0)
    assert probe(db_session, parent)["status"] == "ok"
    assert codes(probe(db_session, parent, require_notifications=True)) == {"NOTIFICATION_CHANNEL_UNAVAILABLE"}


def test_preflight_reports_exact_schema_head_mismatch(db_session, notification_status):
    parent = batch(db_session)
    result = probe(db_session, parent, expected_head="TEST_uninstalled_head")
    assert "SCHEMA_HEAD_MISMATCH" in codes(result)
    assert result["schema"]["expectedHead"] == "TEST_uninstalled_head"
    assert result["schema"]["currentHeads"] != ["TEST_uninstalled_head"]


CLI_ARGS = ["--notification-age-seconds", "60", "--live-action-age-seconds", "600",
    "--queued-action-age-seconds", "120", "--executor-activity-age-seconds", "90"]


@pytest.mark.parametrize("status,exit_code", [("ok", 0), ("attention", 1)])
def test_probe_cli_sets_read_only_before_queries(monkeypatch, capsys, status, exit_code):
    from tts_erp_v2.db import base
    statements = []

    class ReadSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, statement):
            statements.append(str(statement))

    monkeypatch.setattr(base, "get_session_factory", lambda: ReadSession)

    def observe(session, thresholds, **kwargs):
        assert statements[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
        assert "set_config" in statements[1]
        return {"schemaVersion": 1, "status": status, "checks": []}

    monkeypatch.setattr(O, "operations_status", observe)
    assert O.main(CLI_ARGS) == exit_code
    assert json.loads(capsys.readouterr().out)["status"] == status


def test_probe_cli_redacts_database_errors(monkeypatch, capsys):
    from tts_erp_v2.db import base

    def unavailable():
        raise RuntimeError("postgresql://TEST_SECRET_PASSWORD@TEST_PRIVATE_HOST")

    monkeypatch.setattr(base, "get_session_factory", unavailable)
    assert O.main(CLI_ARGS) == 2
    output = capsys.readouterr().out
    assert "TEST_SECRET_PASSWORD" not in output and "TEST_PRIVATE_HOST" not in output
    assert json.loads(output)["error"]["code"] == "DAILY_PROBE_UNAVAILABLE"
