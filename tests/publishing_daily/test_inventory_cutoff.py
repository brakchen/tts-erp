from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily import dispatch_v2, service
from tts_erp_v2.publishing.daily import inventory_service as inv

from .test_inventory_plan import probed
from .test_inventory_scope import ACTOR

pytestmark = pytest.mark.domain_publishing


@pytest.mark.parametrize("initial, final", [("queued", "expired"), ("unknown", "unknown"),
                                              ("submitted_unconfirmed", "submitted_unconfirmed")])
def test_cutoff(db_session, scope, monkeypatch, initial, final):
    db = db_session
    row, request = probed(db)
    inv.commit_plan(db, ACTOR, request)
    batch = db.get(DailyBatch, row.batch_id)
    task = db.scalar(select(DailyVideoTask).where(DailyVideoTask.batch_id == batch.id))
    task.publish_status = initial
    db.flush()
    end = datetime.fromisoformat(batch.policy["stopAt"])
    monkeypatch.setattr(dispatch_v2, "database_now", lambda _: end - timedelta(seconds=1))
    service.advance_batch_id(db, str(batch.id))
    assert batch.phase != "complete"
    monkeypatch.setattr(dispatch_v2, "database_now", lambda _: end)
    service.sweep_active_batches(db)
    db.flush()
    assert task.publish_status == final
    assert db.scalar(select(DailyAction).where(DailyAction.operation == "publish_one")).status == "cancelled"
    assert row.closed_at == end
    assert batch.phase == "complete"


def test_early_stop(db_session, scope, monkeypatch):
    monkeypatch.setenv("DAILY_INVENTORY_STOP", "21:00")
    view = inv.day_context(db_session, ACTOR, {})
    assert "T21:00:00" in view["stopAt"]


def test_one_closeout_per_working_device(db_session, scope):
    db = db_session
    row, request = probed(db)
    inv.commit_plan(db, ACTOR, request)
    batch = db.get(DailyBatch, row.batch_id)
    for action in db.scalars(select(DailyAction).where(DailyAction.batch_id == batch.id)):
        if action.operation == "precheck_device":
            action.result = {"facts": {"screenOriginals": {"timeout": "60"}}}
        else:
            action.started_at = row.assigned_at
            action.status = "settled"
    db.scalar(select(DailyVideoTask).where(DailyVideoTask.batch_id == batch.id)).publish_status = "published_verified"
    db.flush()
    for _ in range(2):
        service.advance_batch(db, batch.id)
    closeouts = list(db.scalars(select(DailyAction).where(DailyAction.operation == "closeout_device")))
    assert [a.device_serial for a in closeouts] == ["TEST0"]
    assert closeouts[0].input["screenOriginals"] == {"timeout": "60"}
    assert batch.phase != "complete"
