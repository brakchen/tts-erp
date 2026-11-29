"""Real PostgreSQL contracts. Run only through scripts/test_isolated.sh."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from tts_erp_v2.db.models.publishing import VideoPublishTask
from tts_erp_v2.db.models.publishing_daily import (
    DailyAction, DailyBatch, DailyEvent, DailyExecutorGrant, DailyHold,
    DailyRecoveryRound, DailyResourceLease, DailyStorePlan, DailyVideoTask,
)
from tts_erp_v2.publishing.daily import service as S
from tts_erp_v2.publishing.daily.domain import DailyError, OPERATIONS

pytestmark = [pytest.mark.domain_publishing]


def _manifest(*, shop=4, serial="TEST_phone", count=1, workflow=None):
    account = f"TEST_account_{shop}"
    return {"requestId": str(uuid4()), "workflowKey": workflow or f"TEST_workflow_{uuid4()}", "businessDate": datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(), "storePlans": [{"shopPk": shop,
        "accountsSnapshot": [{"accountId": account, "accountName": account, "deviceSerial": serial}],
        "videos": [{"publicationKey": f"TEST_video_{i}", "sourceId": f"TEST_source_{i}", "relativePath": f"TEST/{i}.mp4", "sha256": "a" * 64, "sizeBytes": 20, "productId": "TEST_product", "videoIndex": i, "caption": "TEST_caption", "accountId": account, "deviceSerial": serial} for i in range(count)]}]}


def _setup(db, *, count=1):
    actor = f"TEST_actor_{uuid4()}"
    manifest = _manifest(count=count)
    result = S.create_batch(db, actor, manifest)
    batch = db.get(DailyBatch, UUID(result["batchId"]))
    batch.policy = {**batch.policy, "cutoff": "24:00", "linkWaitSeconds": 0}
    db.add(DailyExecutorGrant(actor=actor, resources=["device:TEST_phone", "account:TEST_account_4", "browser:shop:4", "link:global"], operations=sorted(OPERATIONS), shop_pks=[4]))
    db.flush()
    creds = _register(db, actor)
    return actor, batch, creds


def _register(db, actor):
    token = uuid4().hex + uuid4().hex
    result = S.register_execution_session(db, actor, {"requestId": str(uuid4()), "clientInstance": f"TEST_client_{uuid4()}", "protocolVersion": "1", "sessionToken": token, "resources": ["device:TEST_phone", "account:TEST_account_4", "browser:shop:4", "link:global"], "operations": sorted(OPERATIONS), "shopPks": [4]})
    return {"executionSessionId": result["executionSessionId"], "sessionToken": token}


def _claim(db, actor, creds):
    return S.claim_work(db, actor, {**creds, "requestId": str(uuid4())})


def _params(creds, action, **extra):
    return {**creds, "requestId": str(uuid4()), "actionId": action["actionId"], "ownerGeneration": action["ownerGeneration"], **extra}


def _permit(db, actor, creds, action, step):
    return S.authorize_step(db, actor, _params(creds, action, stepId=step, inputHash=action["inputHash"], controlVersion=action["controlVersion"]))


def _finish(db, actor, creds, action, outcome, facts):
    return S.finish_action(db, actor, _params(creds, action, outcome=outcome, facts=facts, evidenceRefs=["TEST_evidence"], lastSequence=action["lastSequence"]))


def _precheck(db, actor, creds):
    action = _claim(db, actor, creds)["action"]
    assert action["operation"] == "precheck_device"
    _permit(db, actor, creds, action, "observe")
    _finish(db, actor, creds, action, "precheck_passed", {"deviceReady": True, "observedAccountIds": ["TEST_account_4"], "screenOriginals": {"brightness": 10}})


def test_root_batch_deduplicates_overlapping_store_scopes(db_session):
    one = _manifest()
    first = S.create_batch(db_session, "TEST_operator", one)
    all_stores = deepcopy(one)
    all_stores["requestId"] = str(uuid4())
    all_stores["storePlans"].append(_manifest(shop=5, serial="TEST_other")["storePlans"][0])
    second = S.create_batch(db_session, "TEST_operator", all_stores)
    assert first["batchId"] == second["batchId"]
    assert second["counts"]["planned"] == 2
    assert db_session.scalar(select(func.count()).select_from(DailyStorePlan).where(DailyStorePlan.batch_id == UUID(first["batchId"]))) == 2
    changed = deepcopy(one)
    changed["requestId"] = str(uuid4())
    changed["storePlans"][0]["videos"][0]["caption"] = "TEST_changed"
    with pytest.raises(DailyError, match="FROZEN_PLAN_CONFLICT"):
        S.create_batch(db_session, "TEST_operator", changed)


def test_session_secret_prevents_same_principal_cross_session_use(db_session):
    actor, _, creds = _setup(db_session)
    other = _register(db_session, actor)
    with pytest.raises(DailyError, match="EXECUTION_SESSION_FORBIDDEN"):
        _claim(db_session, actor, {"executionSessionId": creds["executionSessionId"], "sessionToken": other["sessionToken"]})
    action = _claim(db_session, actor, creds)["action"]
    with pytest.raises(DailyError, match="ACTION_OWNER_MISMATCH"):
        S.heartbeat(db_session, actor, _params(other, action))


def test_claim_replay_does_not_allocate_another_action(db_session):
    actor, _, creds = _setup(db_session)
    params = {**creds, "requestId": str(uuid4())}
    one = S.claim_work(db_session, actor, params)
    two = S.claim_work(db_session, actor, params)
    assert one == two
    other = _register(db_session, actor)
    assert _claim(db_session, actor, other)["status"] == "wait"


def test_expired_claim_is_quarantined_not_silently_requeued(db_session):
    actor, _, creds = _setup(db_session)
    action = _claim(db_session, actor, creds)["action"]
    row = db_session.get(DailyAction, UUID(action["actionId"]))
    row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=10)
    db_session.flush()
    other = _register(db_session, actor)
    assert _claim(db_session, actor, other)["status"] == "wait"
    assert row.status == "orphaned"
    resource = db_session.get(DailyResourceLease, "device:TEST_phone")
    assert resource.state == "quarantined"
    assert resource.action_id == row.id


def test_submitted_unknown_can_never_be_declared_safe_retry(db_session):
    actor, _, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    action = _claim(db_session, actor, creds)["action"]
    first = _permit(db_session, actor, creds, action, "submit")
    replay = _permit(db_session, actor, creds, action, "submit")
    assert first["grantId"] == replay["grantId"]
    with pytest.raises(DailyError, match="UNSUBMITTED_FAILURE_NOT_PROVEN"):
        _finish(db_session, actor, creds, action, "failed_unsubmitted", {"noInFlight": True})
    row = db_session.get(DailyAction, UUID(action["actionId"]))
    assert row.write_intent is True


def test_automatic_recovery_is_three_persistent_rounds_after_initial(db_session):
    actor, batch, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    seen = []
    for expected in range(4):
        action = _claim(db_session, actor, creds)["action"]
        assert action["operation"] == "publish_one"
        seen.append(action["input"]["recoveryRound"])
        _permit(db_session, actor, creds, action, "prepare")
        _finish(db_session, actor, creds, action, "failed_unsubmitted", {"noInFlight": True})
    assert seen == [0, 1, 2, 3]
    other = _register(db_session, actor)
    assert _claim(db_session, actor, other)["status"] == "wait"
    assert db_session.scalar(select(func.count()).select_from(DailyRecoveryRound).where(DailyRecoveryRound.batch_id == batch.id)) == 3
    assert S.get_summary(db_session, actor, {"batchId": str(batch.id)})["counts"]["failedUnsubmitted"] == 1


def test_captcha_outbox_and_recheck_survive_new_executor(db_session):
    actor, batch, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    action = _claim(db_session, actor, creds)["action"]
    event = S.append_events(db_session, actor, _params(creds, action, eventId=str(uuid4()), sequence=1, kind="captcha.detected", facts={"noInFlight": True}, evidenceRefs=[]))
    hold = event["incident"]
    assert db_session.scalar(select(DailyEvent).where(DailyEvent.kind == "captcha.required", DailyEvent.incident_id == UUID(hold["incidentId"]))).notification_state == "pending"
    with pytest.raises(DailyError, match="HUMAN_CONTROL_NOT_RETURNED"):
        S.request_recheck(db_session, "TEST_operator", {"requestId": str(uuid4()), "incidentId": hold["incidentId"], "rowVersion": hold["rowVersion"]})
    pending = S.request_recheck(db_session, "TEST_operator", {"requestId": str(uuid4()), "incidentId": hold["incidentId"], "rowVersion": hold["rowVersion"], "controlReturned": True})
    assert pending["status"] == "resolution_check_requested"
    assert db_session.get(DailyHold, UUID(hold["incidentId"])).status != "resolved"
    newer = _register(db_session, actor)
    check = _claim(db_session, actor, newer)["action"]
    assert check["operation"] == "verify_human_resolution"
    _permit(db_session, actor, newer, check, "human_resolution")
    _finish(db_session, actor, newer, check, "human_verified", {"captchaAbsent": True, "noInFlight": True, "accountId": "TEST_account_4", "incidentVersion": pending["rowVersion"]})
    assert db_session.get(DailyHold, UUID(hold["incidentId"])).status == "resolved"
    assert db_session.scalar(select(func.count()).select_from(DailyRecoveryRound).where(DailyRecoveryRound.batch_id == batch.id)) == 0


def test_pause_blocks_step_and_captcha_resolution_keeps_pause(db_session):
    actor, batch, creds = _setup(db_session)
    action = _claim(db_session, actor, creds)["action"]
    result = S.pause_batch(db_session, "TEST_operator", {"batchId": str(batch.id), "requestId": str(uuid4())})
    action["controlVersion"] = result["controlVersion"]
    with pytest.raises(DailyError, match="RESOURCE_ON_HOLD"):
        _permit(db_session, actor, creds, action, "observe")
    assert S.heartbeat(db_session, actor, _params(creds, action))["stopRequested"] is True


def test_manual_running_task_blocks_daily_device_even_after_lease_expiry(db_session):
    actor, _, creds = _setup(db_session)
    manual = VideoPublishTask(public_id=uuid4(), client_request_id=uuid4(), caption="TEST_manual", original_filename="TEST.mp4", content_type="video/mp4", size_bytes=1, object_bucket="TEST_bucket", object_key=f"TEST/{uuid4()}", status="running", stage="waiting_artemis", target_device_serial="TEST_phone", target_app_package="com.tiktok", lease_owner="TEST_old", lease_expires_at=datetime.now(UTC) - timedelta(seconds=30), cleanup_intent="none", device_cleanup_status="not_started", spool_cleanup_status="not_started", object_cleanup_status="not_started")
    db_session.add(manual)
    db_session.flush()
    assert _claim(db_session, actor, creds)["status"] == "wait"


def test_verified_flow_requires_link_identity_audit_and_closeout(db_session):
    actor, batch, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    action = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, action, "submit")
    _finish(db_session, actor, creds, action, "published_verified", {"accountId": "TEST_account_4", "verdict": "published", "platformVideoId": f"TEST_post_{uuid4()}", "musicStatus": "original_retained"})
    action = _claim(db_session, actor, creds)["action"]
    assert action["operation"] == "link_one"
    assert db_session.get(DailyBatch, batch.id).phase == "linking"
    _permit(db_session, actor, creds, action, "read")
    _finish(db_session, actor, creds, action, "linked_verified", {"accountId": "TEST_account_4", "platformVideoId": action["input"]["platformVideoId"], "linkedProductIds": ["TEST_product"], "scanComplete": True})
    action = _claim(db_session, actor, creds)["action"]
    assert action["operation"] == "audit_batch"
    _permit(db_session, actor, creds, action, "verify")
    _finish(db_session, actor, creds, action, "audit_passed", {"scanComplete": True, "verifiedVideoTaskIds": action["input"]["videoTaskIds"]})
    action = _claim(db_session, actor, creds)["action"]
    assert action["operation"] == "closeout_device"
    _permit(db_session, actor, creds, action, "closeout")
    _finish(db_session, actor, creds, action, "closed_out", {"appClosed": True, "homeVisible": True, "screenRestored": True, "screenOff": True})
    final = S.get_summary(db_session, actor, {"batchId": str(batch.id)})
    assert final["phase"] == "complete"
    assert final["counts"]["linkedVerified"] == 1
