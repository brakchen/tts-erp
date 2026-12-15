from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from tts_erp_v2.db.models.publishing_daily import DailyAction, DailyBatch, DailyResourceLease
from tts_erp_v2.publishing.daily import service
from tts_erp_v2.publishing.daily.domain import DailyError, published_evidence
from tts_erp_v2.publishing.daily.repository import database_now

from .test_inventory_scope import ACTOR, scope  # noqa: F401
from .test_submit_boundary import permit, prepared

pytestmark = pytest.mark.domain_publishing


def test_disconnect(db_session, scope, monkeypatch):
    db = db_session
    params, data, task = prepared(db)
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "1")
    permit(db, params, "submit")
    action = db.get(DailyAction, UUID(params["actionId"]))
    action.lease_expires_at = database_now(db) - timedelta(seconds=1)
    db.flush()
    service._expire(db, db.get(DailyBatch, task.batch_id))
    assert task.publish_status == "unknown" and task.submitted_at is None
    resource = db.get(DailyResourceLease, "device:" + task.device_serial)
    assert resource.state == "quarantined"
    proof = {"actionId": str(action.id), "requestId": str(uuid4()), "evidenceRefs": ["TEST_ref"],
             "facts": {**data, "executorStopped": True, "noInFlight": True, "controlReturned": True}}
    service.reconcile_action(db, ACTOR, proof)
    assert resource.state == "idle"
    verify = db.scalar(select(DailyAction).where(DailyAction.operation == "verify_submission"))
    assert verify.input["runId"] == "TEST_run" and verify.input["originalActionId"] == str(action.id)
    assert task.publish_status == "unknown"


def test_required_evidence():
    snapshot = {"executionMode": "inventory_v2", "deviceSerial": "TEST0", "expectedAccount": "A",
                "publicationMarker": "#tkd" + "a" * 32, "runId": "TEST_run"}
    facts = {**snapshot, "observedAccount": "@a", "platformVideoId": "TEST_platform", "verdict": "published",
             "uniqueMatch": True, "evidenceRunId": "TEST_run", "evidenceRefs": ["TEST_evidence"]}
    assert published_evidence(facts, snapshot, facts) == "TEST_platform"
    for key in ("deviceSerial", "observedAccount", "platformVideoId", "publicationMarker",
                "uniqueMatch", "evidenceRunId", "evidenceRefs", "runId"):
        with pytest.raises(DailyError):
            published_evidence({**facts, key: None}, snapshot, facts)


def test_late_evidence_does_not_release(db_session, scope, monkeypatch):
    from .test_submit_boundary import observe

    db = db_session
    params, data, task = prepared(db)
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "1")
    permit(db, params, "submit")
    action = db.get(DailyAction, UUID(params["actionId"]))
    action.lease_expires_at = database_now(db) - timedelta(seconds=1)
    db.flush()
    service._expire(db, db.get(DailyBatch, task.batch_id))
    assert observe(db, params, 3, "submit", {**data, "clickReturned": True})["stale"]
    assert task.publish_status == "unknown"
    assert db.get(DailyResourceLease, "device:" + task.device_serial).state == "quarantined"
