"""Recovery of a publication attempt that never reached the platform.

An attempt that was never granted the submit permit provably never clicked
publish: the phone child blocks on that checkpoint and cannot pass it without
the grant. ``start_publication`` already relies on that proof to allow a
repeat, so the ledger must not record such an attempt as ``unknown`` — that
state is refused forever. These contracts keep it retryable under the existing
recovery budget and leave every granted attempt unresolved.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyExecutionSession,
    DailyExecutorGrant,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily import (
    _service_actions,
    _service_batches,
    _service_claim,
    service,
)

pytestmark = [pytest.mark.domain_publishing]

ACTOR = "TEST_recovery_actor"
SERIAL = "TEST_recovery_serial"
SHOP = 4
# A future business day keeps the publish window open and never expires, so
# these contracts observe the status transition instead of cutoff handling.
DAY = date(2099, 1, 1)
OPERATIONS = ["publish_device", "publish_one", "verify_submission"]
DECLARATION = {
    "sha256": "a" * 64,
    "publicationKey": "k" * 32,
    "publicationMarker": "#tkd" + "b" * 32,
    "sourceId": "TEST_source",
    "relativePath": "TEST_SPU/TEST_video.mp4",
    "productId": "TEST_product",
    "caption": "TEST_caption",
    "deviceSerial": SERIAL,
}


def executor(db):
    grant = DailyExecutorGrant(actor=ACTOR, resources=[f"device:{SERIAL}"],
                               operations=OPERATIONS, shop_pks=[SHOP],
                               enabled=True, version=1)
    db.add(grant)
    db.flush()
    token = "TEST_token_" + uuid4().hex
    row = DailyExecutionSession(
        actor=ACTOR, request_id=f"TEST_session_{uuid4()}",
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        client_instance="TEST_client", protocol_version="1",
        resources=[f"device:{SERIAL}"], operations=OPERATIONS, shop_pks=[SHOP],
        grant_version=grant.version)
    db.add(row)
    db.flush()
    return row, token


def batch(db):
    row = DailyBatch(workflow_key=f"TEST_workflow_{uuid4()}", business_date=DAY,
                     policy_version="v1", created_by=ACTOR)
    db.add(row)
    db.flush()
    return row


def video(db, parent, **changes):
    values = {"batch_id": parent.id, "shop_pk": SHOP, "device_serial": SERIAL,
              "product_id": "TEST_product", "video_hash": "a" * 64, "snapshot": {},
              "publish_status": "sending"}
    row = DailyVideoTask(**{**values, **changes})
    db.add(row)
    db.flush()
    return row


def action(db, parent, owner, **changes):
    values = {"batch_id": parent.id, "logical_key": f"TEST_action_{uuid4()}",
              "operation": "publish_one", "shop_pk": SHOP, "device_serial": SERIAL,
              "resources": [], "input": {}, "input_hash": "a" * 64, "status": "leased",
              "execution_session_id": owner.id, "owner_generation": 1,
              "lease_expires_at": datetime.now(UTC) + timedelta(minutes=5)}
    row = DailyAction(**{**values, **changes})
    db.add(row)
    db.flush()
    return row


def finish(db, owner, token, row, outcome, **overrides):
    params = {"executionSessionId": str(owner.id), "sessionToken": token,
              "actionId": str(row.id), "ownerGeneration": row.owner_generation,
              "lastSequence": row.last_sequence, "outcome": outcome,
              "requestId": f"TEST_finish_{uuid4()}", **overrides}
    return service.finish_action(db, ACTOR, params)


def declare(db, owner, token, run):
    params = {"executionSessionId": str(owner.id), "sessionToken": token,
              "actionId": str(run.id), "ownerGeneration": run.owner_generation,
              "requestId": f"TEST_declare_{uuid4()}", "video": DECLARATION}
    return service.start_publication(db, ACTOR, params)


def verifications(db, parent):
    return list(db.scalars(select(DailyAction).where(
        DailyAction.batch_id == parent.id, DailyAction.operation == "verify_submission")))


def test_unknown_without_submit_permit_keeps_the_video_retryable(db_session):
    owner, token = executor(db_session)
    parent = batch(db_session)
    row = video(db_session, parent)
    attempt = action(db_session, parent, owner, video_task_id=row.id, write_intent=False)

    finish(db_session, owner, token, attempt, "unknown",
           reasonCode="ADAPTER_RESULT_MISSING",
           facts={"reasonCode": "ADAPTER_RESULT_MISSING"})

    db_session.refresh(row)
    db_session.refresh(attempt)
    assert row.publish_status == "failed_unsubmitted"
    assert row.last_error == "ADAPTER_RESULT_MISSING"
    assert attempt.status == "settled"
    # Nothing was submitted, so there is nothing for a verification run to observe.
    assert verifications(db_session, parent) == []


def test_unknown_after_submit_permit_stays_unresolved_and_gets_verified(db_session):
    owner, token = executor(db_session)
    parent = batch(db_session)
    row = video(db_session, parent)
    attempt = action(db_session, parent, owner, video_task_id=row.id, write_intent=True)

    finish(db_session, owner, token, attempt, "unknown",
           reasonCode="ADAPTER_RESULT_MISSING",
           facts={"reasonCode": "ADAPTER_RESULT_MISSING"})

    db_session.refresh(row)
    assert row.publish_status == "unknown"
    pending = verifications(db_session, parent)
    assert len(pending) == 1
    assert pending[0].video_task_id == row.id


def test_verification_unknown_never_downgrades_a_submitted_video(db_session):
    owner, token = executor(db_session)
    parent = batch(db_session)
    row = video(db_session, parent, publish_status="submitted_unconfirmed",
                submitted_at=datetime.now(UTC))
    observer = action(db_session, parent, owner, video_task_id=row.id,
                      operation="verify_submission", write_intent=False)

    finish(db_session, owner, token, observer, "unknown",
           reasonCode="VERIFY_UNAVAILABLE",
           facts={"reasonCode": "VERIFY_UNAVAILABLE", "verdict": "inconclusive"})

    db_session.refresh(row)
    db_session.refresh(observer)
    # An observation follows a possible write; it can never prove non-submission.
    assert row.publish_status == "unknown"
    assert observer.status == "blocked"


def open_publish_window(monkeypatch):
    """Split modules bind the window reader themselves, so patch every reader."""
    for module in (_service_actions, _service_batches, _service_claim):
        monkeypatch.setattr(module, "_open_publish_window", lambda *a, **k: True)


def test_a_never_submitted_video_can_be_declared_again(db_session, monkeypatch):
    open_publish_window(monkeypatch)
    owner, token = executor(db_session)
    parent = batch(db_session)
    row = video(db_session, parent)
    attempt = action(db_session, parent, owner, video_task_id=row.id, write_intent=False)
    finish(db_session, owner, token, attempt, "unknown",
           reasonCode="ADAPTER_RESULT_MISSING",
           facts={"reasonCode": "ADAPTER_RESULT_MISSING"})

    run = action(db_session, parent, owner, operation="publish_device")
    result = declare(db_session, owner, token, run)

    assert result["status"] == "action"
    db_session.refresh(row)
    assert row.publish_status == "sending"
    assert row.recovery_round == 1
    assert row.last_error is None


def test_an_unresolved_video_is_still_refused(db_session, monkeypatch):
    open_publish_window(monkeypatch)
    owner, token = executor(db_session)
    parent = batch(db_session)
    row = video(db_session, parent)
    attempt = action(db_session, parent, owner, video_task_id=row.id, write_intent=True)
    finish(db_session, owner, token, attempt, "unknown",
           reasonCode="ADAPTER_RESULT_MISSING",
           facts={"reasonCode": "ADAPTER_RESULT_MISSING"})

    run = action(db_session, parent, owner, operation="publish_device")
    result = declare(db_session, owner, token, run)

    assert result["status"] == "pending"
    assert result["reasonCode"] == "PUBLICATION_UNRESOLVED"
    db_session.refresh(row)
    assert row.publish_status == "unknown"
    assert row.recovery_round == 0


def test_expired_lease_without_submit_permit_keeps_the_video_retryable(db_session):
    owner, _ = executor(db_session)
    parent = batch(db_session)
    row = video(db_session, parent)
    attempt = action(db_session, parent, owner, video_task_id=row.id, write_intent=False,
                     lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))

    service.advance_batch(db_session, parent.id)

    db_session.refresh(row)
    db_session.refresh(attempt)
    assert attempt.status == "orphaned"
    assert row.publish_status == "failed_unsubmitted"
    assert row.last_error == "LEASE_EXPIRED"


def test_expired_lease_after_submit_permit_stays_unresolved(db_session):
    owner, _ = executor(db_session)
    parent = batch(db_session)
    row = video(db_session, parent)
    attempt = action(db_session, parent, owner, video_task_id=row.id, write_intent=True,
                     lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))

    service.advance_batch(db_session, parent.id)

    db_session.refresh(row)
    db_session.refresh(attempt)
    assert attempt.status == "orphaned"
    assert row.publish_status == "unknown"
