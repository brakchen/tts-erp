"""Batch voiding (soft delete) contracts; run through the isolated runner."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import daily_video as api
from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily import service
from tts_erp_v2.publishing.daily.domain import DailyError

pytestmark = [pytest.mark.domain_publishing]
ACTOR = "TEST_void_actor"


def batch(db, **changes):
    values = dict(workflow_key=f"TEST_workflow_{uuid4()}", business_date=date(2026, 11, 30),  # noqa: C408
        policy_version="v1", created_by=ACTOR)
    row = DailyBatch(**{**values, **changes})
    db.add(row)
    db.flush()
    return row


def action(db, parent, **changes):
    values = dict(batch_id=parent.id, logical_key=f"TEST_action_{uuid4()}", operation="precheck_device",  # noqa: C408
        shop_pk=4, device_serial="TEST_serial", resources=["device:TEST_serial"],
        input={"note": "TEST_private"}, input_hash="a" * 64, status="queued")
    row = DailyAction(**{**values, **changes})
    db.add(row)
    db.flush()
    return row


def video(db, parent, **changes):
    values = {"batch_id": parent.id, "shop_pk": 4,
              "device_serial": "TEST_serial", "product_id": "TEST_product", "snapshot": {}}
    row = DailyVideoTask(**{**values, **changes})
    db.add(row)
    db.flush()
    return row


def void(db, parent, **overrides):
    params = {"batchId": str(parent.id), "expectedVersion": parent.row_version,
        "requestId": f"TEST_void_{uuid4()}", **overrides}
    return service.void_batch(db, ACTOR, params)


def error_code(excinfo):
    return excinfo.value.code


def test_void_cancels_queued_actions_and_hides_batch_from_lists(db_session):
    parent = batch(db_session)
    first = action(db_session, parent)
    second = action(db_session, parent)
    summary = void(db_session, parent)
    assert summary["deletedAt"] is not None
    assert summary["allowedActions"] == ["report"]
    db_session.refresh(parent)
    assert parent.deleted_at is not None and parent.row_version == 2
    for row in (first, second):
        db_session.refresh(row)
        assert row.status == "cancelled"
        assert row.result == {"outcome": "cancelled", "reasonCode": "BATCH_VOIDED"}
    listed = service.list_batches(db_session, ACTOR, {})
    assert all(item["batchId"] != str(parent.id) for item in listed["items"])
    detail = service.get_batch(db_session, ACTOR, {"batchId": str(parent.id)})
    assert detail["deletedAt"] is not None


def test_voided_batch_frees_the_day_scope_for_a_fresh_batch(db_session):
    parent = batch(db_session, workflow_key="TEST_daily-video", business_date=date(2026, 11, 30))
    void(db_session, parent)
    replacement = DailyBatch(workflow_key="TEST_daily-video", business_date=date(2026, 11, 30),
        policy_version="v1", created_by=ACTOR)
    db_session.add(replacement)
    db_session.flush()
    assert replacement.deleted_at is None


@pytest.mark.parametrize("value", [None, 0, "1", True])
def test_void_requires_explicit_positive_expected_version(db_session, value):
    parent = batch(db_session)
    with pytest.raises(DailyError) as excinfo:
        void(db_session, parent, expectedVersion=value)
    assert error_code(excinfo) == "EXPECTED_VERSION_REQUIRED"
    assert excinfo.value.http_status == 422


def test_void_rejects_stale_version(db_session):
    parent = batch(db_session)
    with pytest.raises(DailyError) as excinfo:
        void(db_session, parent, expectedVersion=parent.row_version + 1)
    assert error_code(excinfo) == "VERSION_CONFLICT"


def test_void_rejects_batch_with_submissions(db_session):
    parent = batch(db_session)
    video(db_session, parent, submitted_at=datetime.now(UTC))
    with pytest.raises(DailyError) as excinfo:
        void(db_session, parent)
    assert error_code(excinfo) == "BATCH_HAS_SUBMISSIONS"
    db_session.refresh(parent)
    assert parent.deleted_at is None


def test_void_rejects_action_with_live_lease(db_session):
    parent = batch(db_session)
    action(db_session, parent, status="leased", lease_expires_at=datetime.now(UTC) + timedelta(minutes=5))
    with pytest.raises(DailyError) as excinfo:
        void(db_session, parent)
    assert error_code(excinfo) == "BATCH_HAS_ACTIVE_ACTIONS"
    db_session.refresh(parent)
    assert parent.deleted_at is None


def test_void_orphans_expired_lease_then_succeeds(db_session):
    parent = batch(db_session)
    stale = action(db_session, parent, status="leased", lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
    summary = void(db_session, parent)
    assert summary["deletedAt"] is not None
    db_session.refresh(stale)
    assert stale.status == "orphaned"
    kinds = [row.kind for row in db_session.scalars(select(service.DailyEvent).where(
        service.DailyEvent.batch_id == parent.id))]
    assert "action.orphaned" in kinds and "batch.voided" in kinds


def test_voided_batch_cannot_be_voided_paused_or_resumed_again(db_session):
    parent = batch(db_session)
    void(db_session, parent)
    with pytest.raises(DailyError) as excinfo:
        void(db_session, parent, expectedVersion=parent.row_version)
    assert error_code(excinfo) == "BATCH_NOT_FOUND"
    assert excinfo.value.http_status == 404
    with pytest.raises(DailyError) as excinfo:
        service.pause_batch(db_session, ACTOR, {"batchId": str(parent.id), "requestId": f"TEST_pause_{uuid4()}"})
    assert error_code(excinfo) == "BATCH_NOT_FOUND"
    with pytest.raises(DailyError) as excinfo:
        service.resume_batch(db_session, ACTOR, {"batchId": str(parent.id), "requestId": f"TEST_resume_{uuid4()}"})
    assert error_code(excinfo) == "BATCH_NOT_FOUND"


def test_void_is_idempotent_per_request(db_session):
    parent = batch(db_session)
    params = {"batchId": str(parent.id), "expectedVersion": parent.row_version,
        "requestId": f"TEST_void_{uuid4()}"}
    first = service.void_batch(db_session, ACTOR, params)
    second = service.void_batch(db_session, ACTOR, params)
    assert first == second
    assert db_session.scalar(select(func.count()).select_from(service.DailyEvent).where(
        service.DailyEvent.kind == "batch.voided", service.DailyEvent.batch_id == parent.id)) == 1


def client(db_session, *, role="readwrite"):
    app = FastAPI()

    @app.middleware("http")
    async def authenticated(request, call_next):
        request.scope.update(api_key_role=role, api_key_hash="TEST_key_hash", auth_method="bearer")
        return await call_next(request)

    app.include_router(api.router)
    app.dependency_overrides[get_session] = lambda: db_session
    return TestClient(app)


@pytest.mark.parametrize("role", ["readonly", "readwrite", "admin"])
def test_void_endpoint_role_gate(db_session, role):
    parent = batch(db_session)
    with client(db_session, role=role) as browser:
        result = browser.post(f"/v2/daily-video/batches/{parent.id}/void",
            json={"expectedVersion": parent.row_version, "requestId": f"TEST_void_{uuid4()}"})
    if role == "readonly":
        assert result.status_code == 403
        db_session.refresh(parent)
        assert parent.deleted_at is None
    else:
        assert result.status_code == 200
        assert result.json()["status"] == "voided"

def test_inventory_cannot_be_voided_or_reused(db_session):
    parent = batch(db_session, workflow_key=service.WORKFLOW_KEY, policy={"executionMode": "inventory_v2"})
    with pytest.raises(DailyError, match="EXECUTION_MODE_CONFLICT"):
        service._day_batch(db_session, parent.business_date, ACTOR)
    with pytest.raises(DailyError, match="EXECUTION_MODE_CONFLICT"):
        void(db_session, parent)
    with pytest.raises(DailyError, match="EXECUTION_MODE_CONFLICT"):
        service.batch_get(db_session, str(parent.id))
    service._advance(db_session, parent)
    assert parent.phase != "complete"
