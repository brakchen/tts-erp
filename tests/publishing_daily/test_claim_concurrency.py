"""Claim concurrency contracts: optimistic lease, compensation, event outbox."""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import func, select

from tests.publishing_daily.test_repository import (
    _claim,
    _permit,
    _precheck,
    _register,
    _setup,
)
from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyDeviceBinding,
    DailyEvent,
    DailyEventOutbox,
)
from tts_erp_v2.publishing.daily import service as S

pytestmark = [pytest.mark.domain_publishing]


def _bound_setup(db):
    if db.get(DailyDeviceBinding, "TEST_phone") is None:
        db.add(DailyDeviceBinding(device_serial="TEST_phone", shop_pk=4, machine_label="TEST-phone",
                                  machine_index=1, enabled=True, version=1,
                                  created_by="TEST", updated_by="TEST"))
        db.flush()
    return _setup(db)


def _bound_setup(db):
    if db.get(DailyDeviceBinding, "TEST_phone") is None:
        db.add(DailyDeviceBinding(device_serial="TEST_phone", shop_pk=4, machine_label="TEST-phone",
                                  machine_index=1, enabled=True, version=1,
                                  created_by="TEST", updated_by="TEST"))
        db.flush()
    return _setup(db)


def test_two_sessions_cannot_lease_the_same_phone(db_session):
    actor, _batch, credentials = _bound_setup(db_session)
    other = _register(db_session, actor)

    first = _claim(db_session, actor, credentials)
    assert first["status"] == "action"
    second = _claim(db_session, actor, other)
    assert second["status"] == "wait"
    assert second["reason"] == "RESOURCE_BUSY"

    action = db_session.get(DailyAction, UUID(first["action"]["actionId"]))
    assert action.status == "leased"
    assert action.execution_session_id == UUID(credentials["executionSessionId"])
    assert action.owner_generation == 1


def test_submit_is_refused_when_the_store_gate_regressed_after_claim(db_session):
    actor, _batch, credentials = _bound_setup(db_session)
    _precheck(db_session, actor, credentials)
    publish = _claim(db_session, actor, credentials)["action"]
    assert publish["operation"] == "publish_one"
    precheck = db_session.scalar(select(DailyAction).where(
        DailyAction.operation == "precheck_device", DailyAction.status == "settled"))
    precheck.result = {**precheck.result, "outcome": "blocked"}
    db_session.flush()

    with pytest.raises(S.DailyError, match="STORE_PRECONDITION_NOT_PASSED"):
        _permit(db_session, actor, credentials, publish, "submit")


def test_audit_events_are_queued_and_drained_in_order(db_session):
    actor, _batch, credentials = _bound_setup(db_session)
    before = db_session.scalar(select(func.count()).select_from(DailyEvent))

    _claim(db_session, actor, credentials)
    queued = db_session.scalar(select(func.count()).select_from(DailyEventOutbox).where(
        DailyEventOutbox.published_at.is_(None)))
    assert queued == 1
    assert db_session.scalar(select(func.count()).select_from(DailyEvent)) == before

    assert S.drain_events(db_session) == 1
    db_session.flush()
    latest = db_session.scalar(select(DailyEvent).order_by(DailyEvent.id.desc()).limit(1))
    assert latest.kind == "action.claimed"
    assert S.drain_events(db_session) == 0


def test_drain_is_idempotent_under_replay(db_session):
    actor, _batch, credentials = _bound_setup(db_session)
    _claim(db_session, actor, credentials)
    assert S.drain_events(db_session) == 1
    db_session.flush()
    count = db_session.scalar(select(func.count()).select_from(DailyEvent))
    assert S.drain_events(db_session) == 0
    db_session.flush()
    assert db_session.scalar(select(func.count()).select_from(DailyEvent)) == count
