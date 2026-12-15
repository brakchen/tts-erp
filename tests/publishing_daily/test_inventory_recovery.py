from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyResourceLease,
)
from tts_erp_v2.publishing.daily import service
from tts_erp_v2.publishing.daily.domain import (
    DailyError,
    canonical_hash,
    published_evidence,
)
from tts_erp_v2.publishing.daily.repository import database_now

from .test_inventory_scope import ACTOR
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


def fake_proof(facts, video_id, timestamp):
    data = {"source": "tiktok_display_v1", "deviceSerial": facts["deviceSerial"], "runId": facts["runId"],
            "observedAccount": facts["expectedAccount"].lower(), "publicationMarker": facts["publicationMarker"],
            "platformVideoId": video_id, "attemptedAt": timestamp, "createdAt": timestamp}
    return {"platformProof": data, "platformVideoId": video_id, "uniqueMatch": True, "verdict": "published",
            "evidenceRunId": facts["runId"], "evidenceRefs": ["urn:tts-daily:evidence:sha256:" + canonical_hash(data)]}


def test_required_evidence():
    snapshot = {"executionMode": "inventory_v2", "deviceSerial": "TEST0", "expectedAccount": "A",
                "publicationMarker": "#tkd" + "a" * 32, "runId": "TEST_run"}
    facts = {**snapshot, "observedAccount": "@a", **fake_proof(snapshot, "7123456789012345678", 1000)}
    assert published_evidence(facts, snapshot, facts) == "7123456789012345678"
    for field in facts["platformProof"]:
        altered = {**facts["platformProof"], field: "other"}
        with pytest.raises(DailyError):
            published_evidence({**facts, "platformProof": altered}, snapshot, facts)
    for bogus in ("TEST_run", "0", "1.mp4", snapshot["publicationMarker"], "123 ", 123, None):
        invalid = {**facts, **fake_proof(snapshot, bogus, 1000)}
        with pytest.raises(DailyError):
            published_evidence(invalid, snapshot, invalid)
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


def test_unbound_id_is_not_platform_proof():
    data = {"executionMode": "inventory_v2", "deviceSerial": "TEST0", "expectedAccount": "one",
            "publicationMarker": "#tkd" + "b" * 32, "runId": "TEST_run"}
    facts = {**data, "observedAccount": "one", "platformVideoId": "7123456789012345678",
             "verdict": "published", "uniqueMatch": True, "evidenceRunId": "TEST_run",
             "evidenceRefs": ["TEST_unrelated"]}
    with pytest.raises(DailyError):
        published_evidence(facts, data, facts)


@pytest.mark.parametrize("conflict", [False, True])
def test_late_platform_proof(db_session, scope, monkeypatch, conflict):
    from tts_erp_v2.db.models.publishing_daily import DailyVideoTask
    from tts_erp_v2.publishing.daily import inventory_read

    db = db_session
    params, data, task = prepared(db)
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "1")
    permit(db, params, "submit")
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "0")
    action = db.get(DailyAction, UUID(params["actionId"]))
    action.lease_expires_at = database_now(db) - timedelta(seconds=1)
    db.flush()
    service._expire(db, db.get(DailyBatch, task.batch_id))
    resource = db.get(DailyResourceLease, "device:" + task.device_serial)
    video_id = "7123456789012345600"
    if conflict:
        first = DailyVideoTask(batch_id=task.batch_id, shop_pk=task.shop_pk, device_serial="TEST_other",
                               product_id="02", snapshot={}, platform_video_id=video_id, publish_status="published_verified")
        db.add(first)
        db.flush()
    proof = fake_proof(data, video_id, int(database_now(db).timestamp()))
    request = {"actionId": str(action.id), "requestId": str(uuid4()), "evidenceOnly": True,
               "facts": {**data, **proof}, "evidenceRefs": proof["evidenceRefs"]}
    with pytest.raises(DailyError):
        service.reconcile_action(db, ACTOR, {**request, "requestId": str(uuid4()),
                                            "facts": {**request["facts"], "runId": "TEST_WRONG"}})
    assert task.publish_status == "unknown"
    result = service.reconcile_action(db, ACTOR, request)
    assert service.reconcile_action(db, ACTOR, request) == result
    assert resource.state == "quarantined" and action.status == "orphaned"
    if conflict:
        assert task.platform_video_id is None and task.last_error == "PLATFORM_ID_CONFLICT"
        assert first.platform_video_id == video_id and task.publish_status == "unknown"
    else:
        assert task.platform_video_id == video_id and task.publish_status == "published_verified"
        item = inventory_read.items(db, ACTOR, str(task.batch_id), task.shop_pk)["items"][0]
        assert item["verifiedAt"] and item["evidenceRefs"] == proof["evidenceRefs"]
        assert item["platformVideoId"] == video_id
        assert "platformProof" not in item


def test_verify_action_after_disabled_submit(db_session, scope, monkeypatch):
    from tts_erp_v2.publishing.daily import dispatch_v2

    from .test_submit_boundary import observe

    db = db_session
    scope.operations = [*scope.operations, "verify_submission"]
    db.flush()
    params, data, task = prepared(db)
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "1")
    grant = permit(db, params, "submit")
    observe(db, params, 3, "submit", {**data, "clickReturned": True, "grantId": grant["grantId"]})
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "0")
    idle = {"noInFlight": True, "executorStopped": True}
    service.finish_action(db, ACTOR, {**params, "lastSequence": 3, "requestId": str(uuid4()),
                          "facts": {**idle, "verdict": "inconclusive"}, "evidenceRefs": ["TEST_click"]})
    assert task.publish_status == "submitted_unconfirmed" and not task.platform_video_id
    session = {"protocolVersion": 2, "sessionToken": str(uuid4()), "clientInstance": "TEST_restarted",
               "requestId": str(uuid4()), "resources": ["device:" + task.device_serial],
               "shopPks": [task.shop_pk], "operations": ["verify_submission"]}
    info = service.register_execution_session(db, ACTOR, session)
    owner = {"executionSessionId": info["executionSessionId"], "sessionToken": session["sessionToken"]}
    assert service.claim_work(db, ACTOR, dict(owner, requestId=str(uuid4())))["status"] == "wait"
    now = database_now(db) + timedelta(seconds=16)
    monkeypatch.setattr(dispatch_v2, "database_now", lambda _: now)
    action = service.claim_work(db, ACTOR, dict(owner, requestId=str(uuid4())))["action"]
    assert action["operation"] == "verify_submission" and action["input"]["runId"] == data["runId"]
    payload = {**owner, **{k: action[k] for k in ("actionId", "ownerGeneration", "inputHash", "controlVersion")}}
    permit(db, payload, "observe")
    proof = fake_proof(data, "7123456789012345601", int(database_now(db).timestamp()))
    result = {**proof, **idle, **{k: data[k] for k in ("runId", "observedAccount", "deviceSerial", "publicationMarker")}}
    observe(db, payload, 1, "observe", result)
    finish = {**payload, "lastSequence": 1, "requestId": str(uuid4()), "facts": result,
              "outcome": "published_verified", "evidenceRefs": proof["evidenceRefs"]}
    service.finish_action(db, ACTOR, finish)
    assert task.platform_video_id == proof["platformVideoId"] and task.publish_status == "published_verified"
    with pytest.raises(DailyError):
        service.finish_action(db, ACTOR, {**finish, "requestId": str(uuid4()), "facts": idle})
    assert task.platform_video_id == proof["platformVideoId"]
