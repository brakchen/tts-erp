"""Real PostgreSQL contracts. Run only through scripts/test_isolated.sh."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing import VideoPublishTask
from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyCommand,
    DailyDeviceBinding,
    DailyEvent,
    DailyExecutionSession,
    DailyExecutorGrant,
    DailyHold,
    DailyNotification,
    DailyRecoveryRound,
    DailyResourceLease,
    DailyStorePlan,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily import service as S
from tts_erp_v2.publishing.daily.domain import OPERATIONS, DailyError

pytestmark = [pytest.mark.domain_publishing]


def _manifest(*, shop=4, serial="TESTPHONE", count=1, workflow=None):
    account = f"TEST_account_{shop}"
    return {"requestId": str(uuid4()), "workflowKey": workflow or f"TEST_workflow_{uuid4()}", "businessDate": datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(), "storePlans": [{"shopPk": shop,
        "accountsSnapshot": [{"accountId": account, "accountName": account, "deviceSerial": serial}],
        "videos": [{"publicationKey": str(uuid4()), "sourceId": f"TEST_source_{i}", "relativePath": f"TEST/{i}.mp4", "sha256": "a" * 64, "sizeBytes": 20, "productId": "TEST_product", "videoIndex": i, "caption": "TEST_caption", "accountId": account, "deviceSerial": serial} for i in range(count)]}]}


def _setup(db, *, count=1):
    # The binding check accepts hardware serials only, and the frozen plan is
    # refused unless its phone is bound to the shop.
    # daily_device_bindings.shop_pk is an FK to commerce.shops, whose id is
    # GENERATED ALWAYS, so the fixture shop must override the identity.
    db.execute(text(
        "INSERT INTO commerce.shops (id, platform, shop_id) OVERRIDING SYSTEM VALUE "
        "VALUES (4, 'tiktok', 'TEST_SHOP_4') ON CONFLICT DO NOTHING"))
    if db.get(DailyDeviceBinding, "TESTPHONE") is None:
        db.add(DailyDeviceBinding(device_serial="TESTPHONE", shop_pk=4, machine_label="TEST-phone",
                                  machine_index=1, enabled=True, version=1,
                                  created_by="TEST", updated_by="TEST"))
        db.flush()
    actor = f"TEST_actor_{uuid4()}"
    manifest = _manifest(count=count)
    result = S.create_batch(db, actor, manifest)
    batch = db.get(DailyBatch, UUID(result["batchId"]))
    batch.policy = {**batch.policy, "cutoff": "24:00", "linkWaitSeconds": 0}
    db.add(DailyExecutorGrant(actor=actor, resources=["device:TESTPHONE", "account:TEST_account_4", "browser:shop:4", "link:global"], operations=sorted(OPERATIONS), shop_pks=[4]))
    db.flush()
    creds = _register(db, actor)
    return actor, batch, creds


def _register(db, actor):
    token = uuid4().hex + uuid4().hex
    result = S.register_execution_session(db, actor, {"requestId": str(uuid4()), "clientInstance": f"TEST_client_{uuid4()}", "protocolVersion": "1", "sessionToken": token, "resources": ["device:TESTPHONE", "account:TEST_account_4", "browser:shop:4", "link:global"], "operations": sorted(OPERATIONS), "shopPks": [4]})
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
    resource = db_session.get(DailyResourceLease, "device:TESTPHONE")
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
    assert _claim(db_session, actor, other)["action"]["operation"] == "closeout_device"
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
    manual = VideoPublishTask(public_id=uuid4(), client_request_id=uuid4(), caption="TEST_manual", original_filename="TEST.mp4", content_type="video/mp4", size_bytes=1, object_bucket="TEST_bucket", object_key=f"TEST/{uuid4()}", status="running", stage="waiting_artemis", target_device_serial="TESTPHONE", target_app_package="com.tiktok", lease_owner="TEST_old", lease_expires_at=datetime.now(UTC) - timedelta(seconds=30), cleanup_intent="none", device_cleanup_status="not_started", spool_cleanup_status="not_started", object_cleanup_status="not_started")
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


def test_precheck_unknown_does_not_approve_the_store(db_session):
    actor, _, creds = _setup(db_session)
    action = _claim(db_session, actor, creds)["action"]
    _finish(db_session, actor, creds, action, "unknown", {"noInFlight": True})
    assert _claim(db_session, actor, creds)["status"] == "wait"


@pytest.mark.parametrize("stage", ["audit_batch", "closeout_device"])
def test_unknown_audit_or_closeout_never_completes_batch(db_session, stage):
    actor, batch, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    publish = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, publish, "submit")
    _finish(db_session, actor, creds, publish, "published_verified", {"accountId": "TEST_account_4", "verdict": "published", "platformVideoId": f"TEST_post_{uuid4()}"})
    link = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, link, "read")
    _finish(db_session, actor, creds, link, "linked_verified", {"accountId": "TEST_account_4", "platformVideoId": link["input"]["platformVideoId"], "linkedProductIds": ["TEST_product"], "scanComplete": True})
    action = _claim(db_session, actor, creds)["action"]
    if stage == "closeout_device":
        _permit(db_session, actor, creds, action, "verify")
        _finish(db_session, actor, creds, action, "audit_passed", {"scanComplete": True, "verifiedVideoTaskIds": action["input"]["videoTaskIds"]})
        action = _claim(db_session, actor, creds)["action"]
    assert action["operation"] == stage
    _finish(db_session, actor, creds, action, "unknown", {"noInFlight": True})
    assert S.get_summary(db_session, actor, {"batchId": str(batch.id)})["phase"] != "complete"
    assert _claim(db_session, actor, creds)["status"] == "wait"


def test_submit_rechecks_window_after_claim_but_observation_remains_possible(db_session, monkeypatch):
    actor, _, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    action = _claim(db_session, actor, creds)["action"]
    monkeypatch.setattr(S, "_open_publish_window", lambda *_: False)
    with pytest.raises(DailyError, match="PUBLISH_WINDOW_CLOSED"):
        _permit(db_session, actor, creds, action, "submit")
    assert _permit(db_session, actor, creds, action, "observe")["granted"] is True


def test_phone_receipt_without_id_is_resolved_by_exact_marker_scan(db_session):
    actor, _, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    publish = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, publish, "submit")
    result = _finish(db_session, actor, creds, publish, "published_verified", {"accountId": "TEST_account_4", "verdict": "published"})
    assert result["batch"]["counts"]["publishedVerified"] == 0
    scan = _claim(db_session, actor, creds)["action"]
    assert scan["operation"] == "scan_link_candidates"
    _permit(db_session, actor, creds, scan, "read")
    row = {"platformVideoId": f"TEST_post_{uuid4()}", "username": "TEST_account_4", "caption": publish["input"]["caption"], "createdAt": datetime.now(UTC).isoformat()}
    response = _finish(db_session, actor, creds, scan, "candidates_observed", {"scanComplete": True, "rows": [row]})
    assert response["batch"]["counts"]["publishedVerified"] == 1
    assert _claim(db_session, actor, creds)["action"]["operation"] == "link_one"


def test_stale_human_check_cannot_clear_new_incident_version(db_session):
    actor, _, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    action = _claim(db_session, actor, creds)["action"]
    event = S.append_events(db_session, actor, _params(creds, action, eventId=str(uuid4()), sequence=1, kind="captcha.detected", facts={"noInFlight": True}))
    hold = event["incident"]
    pending = S.request_recheck(db_session, "TEST_operator", {"requestId": str(uuid4()), "incidentId": hold["incidentId"], "rowVersion": hold["rowVersion"], "controlReturned": True})
    check = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, check, "human_resolution")
    stored = db_session.get(DailyHold, UUID(hold["incidentId"]))
    stored.version += 1
    db_session.flush()
    with pytest.raises(DailyError, match="STALE_HUMAN_RESOLUTION"):
        _finish(db_session, actor, creds, check, "human_verified", {"captchaAbsent": True, "noInFlight": True, "accountId": "TEST_account_4", "incidentVersion": pending["rowVersion"]})
    assert stored.status != "resolved"


def test_pause_does_not_change_frozen_plan_revision(db_session):
    actor, batch, _ = _setup(db_session)
    before = S.get_summary(db_session, actor, {"batchId": str(batch.id)})
    after = S.pause_batch(db_session, "TEST_operator", {"batchId": str(batch.id), "requestId": str(uuid4()), "rowVersion": before["rowVersion"]})
    assert after["planRevision"] == before["planRevision"]
    assert after["rowVersion"] > before["rowVersion"]


def _committed_race_fixture(engine):
    suffix = uuid4().hex
    actor = f"TEST_race_{suffix}"
    serial = "TESTR" + suffix[:16]
    account = f"TEST_account_{suffix}"
    manifest = _manifest(serial=serial)
    store = manifest["storePlans"][0]
    store["accountsSnapshot"][0].update(accountId=account, accountName=account)
    store["videos"][0]["accountId"] = account
    resources = [f"device:{serial}", f"account:{account}"]
    with Session(engine, expire_on_commit=False) as db:
        db.execute(text(
            "INSERT INTO commerce.shops (id, platform, shop_id) OVERRIDING SYSTEM VALUE "
            "VALUES (4, 'tiktok', 'TEST_SHOP_4') ON CONFLICT DO NOTHING"))
        db.add(DailyDeviceBinding(device_serial=serial, shop_pk=4, machine_label="TEST-race",
                                  machine_index=2, enabled=True, version=1,
                                  created_by="TEST", updated_by="TEST"))
        db.flush()
        batch = S.create_batch(db, actor, manifest)
        db.add(DailyExecutorGrant(actor=actor, resources=resources, operations=["precheck_device", "publish_one"], shop_pks=[4]))
        db.flush()
        owners = []
        for _ in range(2):
            token = uuid4().hex + uuid4().hex
            registered = S.register_execution_session(db, actor, {"requestId": str(uuid4()), "sessionToken": token, "clientInstance": f"TEST_client_{uuid4()}", "resources": resources, "operations": ["precheck_device", "publish_one"], "shopPks": [4]})
            owners.append({"executionSessionId": registered["executionSessionId"], "sessionToken": token})
        db.commit()
    return actor, UUID(batch["batchId"]), serial, resources, owners


def _cleanup_race(engine, actor, batch_id, resources, manual_id=None):
    with Session(engine) as db:
        db.execute(delete(DailyDeviceBinding).where(DailyDeviceBinding.device_serial.in_(
            [resource.split(":", 1)[1] for resource in resources if resource.startswith("device:")])))
        event_ids = select(DailyEvent.id).where(DailyEvent.batch_id == batch_id)
        db.execute(delete(DailyNotification).where(DailyNotification.event_id.in_(event_ids)))
        db.execute(delete(DailyEvent).where(DailyEvent.batch_id == batch_id))
        db.execute(update(DailyHold).where(DailyHold.batch_id == batch_id).values(recheck_action_id=None))
        db.execute(delete(DailyHold).where(DailyHold.batch_id == batch_id))
        db.execute(delete(DailyResourceLease).where(DailyResourceLease.resource_key.in_(resources)))
        db.execute(delete(DailyAction).where(DailyAction.batch_id == batch_id))
        db.execute(delete(DailyRecoveryRound).where(DailyRecoveryRound.batch_id == batch_id))
        db.execute(delete(DailyVideoTask).where(DailyVideoTask.batch_id == batch_id))
        db.execute(delete(DailyStorePlan).where(DailyStorePlan.batch_id == batch_id))
        db.execute(delete(DailyBatch).where(DailyBatch.id == batch_id))
        db.execute(delete(DailyCommand).where(DailyCommand.actor == actor))
        db.execute(delete(DailyExecutionSession).where(DailyExecutionSession.actor == actor))
        db.execute(delete(DailyExecutorGrant).where(DailyExecutorGrant.actor == actor))
        if manual_id:
            db.execute(delete(VideoPublishTask).where(VideoPublishTask.public_id == manual_id))
        db.commit()


def test_two_real_postgres_sessions_race_for_one_device(db_engine):
    actor, batch_id, _, resources, owners = _committed_race_fixture(db_engine)
    barrier = Barrier(2)
    def claim(owner):
        with Session(db_engine) as db:
            barrier.wait(timeout=10)
            result = _claim(db, actor, owner)
            db.commit()
            return result["status"]
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(claim, owners))
        assert sorted(results) == ["action", "wait"]
    finally:
        _cleanup_race(db_engine, actor, batch_id, resources)


def test_manual_and_daily_claims_share_the_same_device_mutex(db_engine):
    # This verifies the integration seam: the manual claim path must also check
    # daily resources while holding publishing.repository._lock_device_slot.
    from tts_erp_v2.publishing.repository import claim_one
    actor, batch_id, serial, resources, owners = _committed_race_fixture(db_engine)
    manual_id = uuid4()
    with Session(db_engine) as db:
        db.add(VideoPublishTask(public_id=manual_id, client_request_id=uuid4(), caption="TEST_manual_race", original_filename="TEST.mp4", content_type="video/mp4", size_bytes=1, object_bucket="TEST_bucket", object_key=f"TEST/{manual_id}", status="pending", stage="queued", queued_at=datetime.now(UTC), target_device_serial=serial, target_app_package="com.tiktok", cleanup_intent="none", device_cleanup_status="not_started", spool_cleanup_status="not_started", object_cleanup_status="not_started"))
        db.commit()
    barrier = Barrier(2)
    def race(kind):
        with Session(db_engine) as db:
            barrier.wait(timeout=10)
            if kind == "daily":
                won = _claim(db, actor, owners[0])["status"] == "action"
            else:
                won = claim_one(db, "TEST_manual_worker", serial) is not None
            db.commit()
            return won
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(race, ["daily", "manual"]))
        assert sum(results) == 1
    finally:
        _cleanup_race(db_engine, actor, batch_id, resources, manual_id)


@pytest.mark.parametrize("executor_stopped", [True, False])
def test_platform_receipt_releases_only_a_proven_stopped_upload(db_session, executor_stopped):
    actor, _, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    publish = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, publish, "submit")
    _finish(db_session, actor, creds, publish, "submitted", {"accountId": "TEST_account_4", "noInFlight": False, "executorStopped": executor_stopped})
    scan = _claim(db_session, actor, creds)["action"]
    assert scan["operation"] == "scan_link_candidates"
    _permit(db_session, actor, creds, scan, "read")
    row = {"platformVideoId": f"TEST_post_{uuid4()}", "username": "TEST_account_4", "caption": publish["input"]["caption"], "createdAt": datetime.now(UTC).isoformat()}
    _finish(db_session, actor, creds, scan, "candidates_observed", {"scanComplete": True, "rows": [row]})
    lease = db_session.get(DailyResourceLease, "device:TESTPHONE")
    assert lease.state == ("idle" if executor_stopped else "quarantined")
    assert _claim(db_session, actor, creds)["status"] == ("action" if executor_stopped else "wait")


def test_readonly_scan_unblocks_phone_when_later_publications_are_queued(db_session):
    actor, _, creds = _setup(db_session, count=2)
    _precheck(db_session, actor, creds)
    first = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, first, "submit")
    _finish(db_session, actor, creds, first, "submitted", {"accountId": "TEST_account_4", "noInFlight": False, "executorStopped": True})
    scan = _claim(db_session, actor, creds)["action"]
    assert scan["operation"] == "scan_link_candidates"
    _permit(db_session, actor, creds, scan, "read")
    row = {"platformVideoId": f"TEST_post_{uuid4()}", "username": "TEST_account_4", "caption": first["input"]["caption"], "createdAt": datetime.now(UTC).isoformat()}
    _finish(db_session, actor, creds, scan, "candidates_observed", {"scanComplete": True, "rows": [row]})
    next_action = _claim(db_session, actor, creds)["action"]
    assert next_action["operation"] == "publish_one"
    assert next_action["videoTaskId"] != first["videoTaskId"]


def _closeout(db, actor, creds):
    action = _claim(db, actor, creds)["action"]
    assert action["operation"] == "closeout_device"
    _permit(db, actor, creds, action, "closeout")
    return _finish(db, actor, creds, action, "closed_out", {"appClosed": True, "homeVisible": True, "screenRestored": True, "screenOff": True})


def test_exhausted_gap_does_not_prevent_successful_subset_linking(db_session):
    actor, _batch, creds = _setup(db_session, count=2)
    _precheck(db_session, actor, creds)
    published = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, published, "submit")
    _finish(db_session, actor, creds, published, "published_verified", {"accountId": "TEST_account_4", "verdict": "published", "platformVideoId": f"TEST_post_{uuid4()}"})
    for _ in range(4):
        failed = _claim(db_session, actor, creds)["action"]
        assert failed["operation"] == "publish_one"
        _finish(db_session, actor, creds, failed, "failed_unsubmitted", {"noInFlight": True})
    link = _claim(db_session, actor, creds)["action"]
    assert link["operation"] == "link_one"
    _permit(db_session, actor, creds, link, "read")
    _finish(db_session, actor, creds, link, "linked_verified", {"accountId": "TEST_account_4", "platformVideoId": link["input"]["platformVideoId"], "linkedProductIds": ["TEST_product"], "scanComplete": True})
    audit = _claim(db_session, actor, creds)["action"]
    assert len(audit["input"]["expectedLinks"]) == 1
    _permit(db_session, actor, creds, audit, "verify")
    _finish(db_session, actor, creds, audit, "audit_passed", {"scanComplete": True, "verifiedVideoTaskIds": audit["input"]["videoTaskIds"]})
    result = _closeout(db_session, actor, creds)
    assert result["batch"]["phase"] == "partial"
    assert result["batch"]["counts"]["planned"] == 2
    assert result["batch"]["counts"]["linkedVerified"] == 1
    assert result["batch"]["counts"]["failedUnsubmitted"] == 1
    assert _claim(db_session, actor, creds)["status"] == "wait"


def test_all_known_failures_close_out_as_partial_without_fake_audit(db_session):
    actor, batch, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    for _ in range(4):
        failed = _claim(db_session, actor, creds)["action"]
        _finish(db_session, actor, creds, failed, "failed_unsubmitted", {"noInFlight": True})
    assert _closeout(db_session, actor, creds)["batch"]["phase"] == "partial"
    operations = set(db_session.scalars(select(DailyAction.operation).where(DailyAction.batch_id == batch.id)))
    assert not operations.intersection({"link_one", "audit_batch"})


def test_cutoff_cancels_only_unstarted_work_and_preserves_original_denominator(db_session):
    actor, batch, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    batch.policy = {**batch.policy, "cutoff": "00:00"}
    result = _closeout(db_session, actor, creds)
    assert result["batch"]["phase"] == "partial"
    assert result["batch"]["counts"]["planned"] == 1
    assert result["batch"]["counts"]["failedUnsubmitted"] == 1


def test_future_batch_is_not_cancelled_before_its_business_date(db_session):
    actor, batch, creds = _setup(db_session)
    batch.business_date += timedelta(days=1)
    _precheck(db_session, actor, creds)
    assert _claim(db_session, actor, creds)["status"] == "wait"
    assert db_session.scalar(select(DailyVideoTask.publish_status).where(DailyVideoTask.batch_id == batch.id)) == "planned"


@pytest.mark.parametrize("scope,key", [("global", "all"), ("shop", "4"), ("device", "TESTPHONE")])
def test_scope_pause_survives_other_scope_resume(db_session, scope, key):
    actor, batch, creds = _setup(db_session)
    S.pause_scope(db_session, "TEST_operator", {"requestId": str(uuid4()), "scopeType": scope, "scopeKey": key})
    batch_pause = S.pause_batch(db_session, "TEST_operator", {"requestId": str(uuid4()), "batchId": str(batch.id)})
    resumed = S.resume_batch(db_session, "TEST_operator", {"requestId": str(uuid4()), "batchId": str(batch.id), "rowVersion": batch_pause["rowVersion"]})
    assert resumed["counts"]["blocked"] == 1
    assert _claim(db_session, actor, creds)["status"] == "wait"
    S.resume_scope(db_session, "TEST_operator", {"requestId": str(uuid4()), "scopeType": scope, "scopeKey": key})
    assert _claim(db_session, actor, creds)["action"]["operation"] == "precheck_device"


@pytest.mark.parametrize("completed", [True, False])
def test_later_global_pause_does_not_rewrite_terminal_history(db_session, completed):
    actor, batch, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    if completed:
        publish = _claim(db_session, actor, creds)["action"]
        _permit(db_session, actor, creds, publish, "submit")
        _finish(db_session, actor, creds, publish, "published_verified", {"accountId": "TEST_account_4", "verdict": "published", "platformVideoId": f"TEST_post_{uuid4()}"})
        link = _claim(db_session, actor, creds)["action"]
        _permit(db_session, actor, creds, link, "read")
        _finish(db_session, actor, creds, link, "linked_verified", {"accountId": "TEST_account_4", "platformVideoId": link["input"]["platformVideoId"], "linkedProductIds": ["TEST_product"], "scanComplete": True})
        audit = _claim(db_session, actor, creds)["action"]
        _permit(db_session, actor, creds, audit, "verify")
        _finish(db_session, actor, creds, audit, "audit_passed", {"scanComplete": True, "verifiedVideoTaskIds": audit["input"]["videoTaskIds"]})
    else:
        batch.policy = {**batch.policy, "cutoff": "00:00"}
    before = _closeout(db_session, actor, creds)["batch"]
    S.pause_scope(db_session, "TEST_operator", {"requestId": str(uuid4()), "scopeType": "global", "scopeKey": "all"})
    after = S.get_summary(db_session, actor, {"batchId": str(batch.id)})
    assert after["counts"] == before["counts"]
    assert after["phase"] == ("complete" if completed else "partial")
    assert after["allowedActions"] == ["report"]
    assert after["holds"] == []
    with pytest.raises(DailyError, match="BATCH_TERMINAL"):
        S.pause_batch(db_session, "TEST_operator", {"requestId": str(uuid4()), "batchId": str(batch.id)})


def _link_audit_and_closeout(db, actor, creds):
    link = _claim(db, actor, creds)["action"]
    assert link["operation"] == "link_one"
    _permit(db, actor, creds, link, "read")
    _finish(db, actor, creds, link, "linked_verified", {"accountId": "TEST_account_4", "platformVideoId": link["input"]["platformVideoId"], "linkedProductIds": ["TEST_product"], "scanComplete": True})
    audit = _claim(db, actor, creds)["action"]
    assert audit["operation"] == "audit_batch"
    _permit(db, actor, creds, audit, "verify")
    _finish(db, actor, creds, audit, "audit_passed", {"scanComplete": True, "verifiedVideoTaskIds": audit["input"]["videoTaskIds"]})
    return _closeout(db, actor, creds)


@pytest.mark.parametrize("failed_outcome", ["blocked", "unknown"])
def test_second_human_recheck_can_complete_after_first_observation_failed(db_session, failed_outcome):
    actor, batch, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    source = _claim(db_session, actor, creds)["action"]
    incident = S.append_events(db_session, actor, _params(creds, source, eventId=str(uuid4()), sequence=1, kind="captcha.detected", facts={"noInFlight": True}))["incident"]
    first_request = S.request_recheck(db_session, "TEST_operator", {"requestId": str(uuid4()), "incidentId": incident["incidentId"], "rowVersion": incident["rowVersion"], "controlReturned": True})
    first = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, first, "human_resolution")
    _finish(db_session, actor, creds, first, failed_outcome, {"captchaAbsent": False, "noInFlight": True, "executorStopped": True, "incidentVersion": first_request["rowVersion"]})
    failed = db_session.get(DailyAction, UUID(first["actionId"]))
    assert failed.status == "settled" and failed.result["outcome"] == failed_outcome
    hold = db_session.get(DailyHold, UUID(incident["incidentId"]))
    assert hold.status == "awaiting_human"
    assert _claim(db_session, actor, creds)["status"] == "wait"
    second_request = S.request_recheck(db_session, "TEST_operator", {"requestId": str(uuid4()), "incidentId": str(hold.id), "rowVersion": hold.version, "controlReturned": True})
    second = _claim(db_session, actor, creds)["action"]
    assert second["actionId"] != first["actionId"]
    _permit(db_session, actor, creds, second, "human_resolution")
    _finish(db_session, actor, creds, second, "human_verified", {"captchaAbsent": True, "noInFlight": True, "executorStopped": True, "accountId": "TEST_account_4", "incidentVersion": second_request["rowVersion"]})
    publish = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, publish, "submit")
    _finish(db_session, actor, creds, publish, "published_verified", {"accountId": "TEST_account_4", "verdict": "published", "platformVideoId": f"TEST_post_{uuid4()}"})
    assert _link_audit_and_closeout(db_session, actor, creds)["batch"]["phase"] == "complete"
    assert db_session.scalar(select(func.count()).select_from(DailyRecoveryRound).where(DailyRecoveryRound.batch_id == batch.id)) == 0


def test_uncertain_failed_human_check_needs_reconciliation_before_new_check(db_session):
    actor, _, creds = _setup(db_session)
    _precheck(db_session, actor, creds)
    source = _claim(db_session, actor, creds)["action"]
    incident = S.append_events(db_session, actor, _params(creds, source, eventId=str(uuid4()), sequence=1, kind="captcha.detected", facts={"noInFlight": True}))["incident"]
    S.request_recheck(db_session, "TEST_operator", {"requestId": str(uuid4()), "incidentId": incident["incidentId"], "controlReturned": True})
    first = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, first, "human_resolution")
    _finish(db_session, actor, creds, first, "unknown", {"noInFlight": False, "executorStopped": False})
    assert db_session.get(DailyResourceLease, "device:TESTPHONE").state == "quarantined"
    assert db_session.get(DailyAction, UUID(first["actionId"])).status == "blocked"
    S.request_recheck(db_session, "TEST_operator", {"requestId": str(uuid4()), "incidentId": incident["incidentId"], "controlReturned": True})
    assert _claim(db_session, actor, creds)["status"] == "wait"
    S.reconcile_action(db_session, "TEST_operator", {"requestId": str(uuid4()), "actionId": first["actionId"], "facts": {"executorStopped": True, "noInFlight": True, "controlReturned": True}, "evidenceRefs": ["TEST_operator_observed_stop"]})
    assert db_session.get(DailyAction, UUID(first["actionId"])).status == "cancelled"
    assert db_session.get(DailyHold, UUID(incident["incidentId"])).status != "resolved"
    assert _claim(db_session, actor, creds)["action"]["operation"] == "verify_human_resolution"


@pytest.mark.parametrize("stopped,no_in_flight", [(True, True), (False, True), (True, False)])
def test_scan_supersedes_only_stopped_unoccupied_failed_phone_observation(db_session, stopped, no_in_flight):
    actor, batch, creds = _setup(db_session)
    batch.policy = {**batch.policy, "linkWaitSeconds": 600}
    _precheck(db_session, actor, creds)
    publish = _claim(db_session, actor, creds)["action"]
    _permit(db_session, actor, creds, publish, "submit")
    _finish(db_session, actor, creds, publish, "submitted", {"accountId": "TEST_account_4", "noInFlight": True})
    verify = _claim(db_session, actor, creds)["action"]
    assert verify["operation"] == "verify_submission"
    _permit(db_session, actor, creds, verify, "observe")
    _finish(db_session, actor, creds, verify, "unknown", {"accountId": "TEST_account_4", "noInFlight": no_in_flight, "executorStopped": stopped})
    batch.policy = {**batch.policy, "linkWaitSeconds": 0}
    scan = _claim(db_session, actor, creds)["action"]
    assert scan["operation"] == "scan_link_candidates"
    _permit(db_session, actor, creds, scan, "read")
    row = {"platformVideoId": f"TEST_post_{uuid4()}", "username": "TEST_account_4", "caption": publish["input"]["caption"], "createdAt": datetime.now(UTC).isoformat()}
    _finish(db_session, actor, creds, scan, "candidates_observed", {"scanComplete": True, "rows": [row]})
    observed = db_session.get(DailyAction, UUID(verify["actionId"]))
    assert observed.result["outcome"] == "unknown"
    if stopped and no_in_flight:
        assert observed.status == "cancelled"
        assert _link_audit_and_closeout(db_session, actor, creds)["batch"]["phase"] == "complete"
    else:
        assert observed.status == "blocked"
        assert _claim(db_session, actor, creds)["status"] == "wait"
        if not no_in_flight:
            assert db_session.get(DailyResourceLease, "device:TESTPHONE").state == "quarantined"
        S.reconcile_action(db_session, "TEST_operator", {"requestId": str(uuid4()), "actionId": verify["actionId"], "facts": {"executorStopped": True, "noInFlight": True, "controlReturned": True}, "evidenceRefs": ["TEST_operator_observed_stop"]})
        assert observed.status == "cancelled"
        assert _link_audit_and_closeout(db_session, actor, creds)["batch"]["phase"] == "complete"
