from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyBatch,
    DailyCommand,
    DailyDeviceBinding,
    DailyDevicePresence,
    DailyEventOutbox,
    DailyExecutorGrant,
    DailyInventoryItem,
    DailyShopRun,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily import inventory_service as inv
from tts_erp_v2.publishing.daily.repository import database_now

from .test_inventory_probes import SHOP, online, params, ready
from .test_inventory_scope import ACTOR, scope

pytestmark = pytest.mark.domain_publishing


def probed(db):
    row = ready(db)
    for i in range(2):
        online(db, f"TEST{i}")
    inv.open_probe(db, ACTOR, params(row))
    request = {**params(row), "probeRound": row.probe_round}
    for i, action in enumerate(db.scalars(select(DailyAction).where(DailyAction.batch_id == row.batch_id))):
        action.status = "settled"
        action.finished_at = database_now(db)
        action.result = {"outcome": "precheck_passed", "facts": {"accounts": [f"{n}{i}" for n in "abc"],
                         "observedSerial": action.device_serial, "deviceReady": True, "screenRestored": True,
                         "currentAccount": f"a{i}", "noInFlight": True}}
        db.flush()
        if i == 0:
            assert inv.commit_plan(db, ACTOR, {**request, "requestId": str(uuid4())})["state"] == "probing"
    return row, request


def test_atomic(db_session, scope, monkeypatch):
    db = db_session
    row, request = probed(db)
    with monkeypatch.context() as patch:
        patch.setattr(inv, "queue_event", lambda *a, **kw: 1 / 0)
        with pytest.raises(ZeroDivisionError), db.begin_nested():
            inv.commit_plan(db, ACTOR, request)
    assert row.assigned_at is None
    assert not db.scalar(select(DailyVideoTask.id).where(DailyVideoTask.batch_id == row.batch_id))
    result = inv.commit_plan(db, ACTOR, request)
    assert [d["videos"] for d in result["devices"]] == [1, 0]
    assert inv.commit_plan(db, ACTOR, {**request, "requestId": str(uuid4())}) == result
    assert db.scalar(select(DailyVideoTask).where(DailyVideoTask.batch_id == row.batch_id)).publish_status == "queued"


@pytest.mark.parametrize("race", ["commit", "control"])
def test_two_connections(db_engine, monkeypatch, race):
    from tts_erp_v2.db.models.publishing_daily import (
        DailyDeviceControlLease,
        DailyExecutionSession,
        DailyResourceLease,
    )
    from tts_erp_v2.publishing.daily import device_control, service
    from tts_erp_v2.publishing.daily.domain import DailyError

    from .test_device_control import configured
    from .test_inventory_dispatch import worker

    configured(monkeypatch)
    with Session(db_engine, expire_on_commit=False) as db, db.begin():
        scope.__wrapped__(db, monkeypatch)
        row, request = probed(db)
        batch_id = row.batch_id
        if race == "control":
            inv.commit_plan(db, ACTOR, request)
            owner = worker(db)
    barrier = Barrier(2)

    def commit(index):
        with Session(db_engine) as session, session.begin():
            barrier.wait(timeout=10)
            if race == "control":
                try:
                    if index:
                        return service.claim_work(session, ACTOR, owner)["status"] == "action"
                    device_control.issue_session(session, ACTOR, {"deviceSerial": "TEST0"})
                    return True
                except DailyError as exc:
                    assert exc.code == "DEVICE_BUSY"
                    session.rollback()
                    return False
            return inv.commit_plan(session, ACTOR, {**request, "requestId": str(uuid4())})

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(commit, range(2)))
        if race == "control":
            assert sum(results) == 1
        else:
            assert results[0] == results[1]
        with Session(db_engine) as db:
            assert len(list(db.scalars(select(DailyVideoTask).where(DailyVideoTask.batch_id == batch_id)))) == 1
    finally:
        from tts_erp_v2.db.models.commerce import ChannelAccount
        with Session(db_engine) as db, db.begin():
            if race == "control":
                db.execute(delete(DailyDeviceControlLease).where(DailyDeviceControlLease.device_serial == "TEST0"))
                db.execute(delete(DailyResourceLease).where(DailyResourceLease.resource_key == "device:TEST0"))
                db.execute(delete(DailyEventOutbox).where(DailyEventOutbox.actor == ACTOR))
            for model in (DailyEventOutbox, DailyAction, DailyInventoryItem, DailyVideoTask, DailyShopRun):
                db.execute(delete(model).where(model.batch_id == batch_id))
            db.execute(delete(DailyExecutionSession).where(DailyExecutionSession.actor == ACTOR))
            db.execute(delete(DailyBatch).where(DailyBatch.id == batch_id))
            db.execute(delete(DailyCommand).where(DailyCommand.actor == ACTOR))
            db.execute(delete(DailyExecutorGrant).where(DailyExecutorGrant.actor == ACTOR))
            db.execute(delete(DailyDeviceBinding).where(DailyDeviceBinding.created_by == ACTOR))
            db.execute(delete(DailyDevicePresence).where(DailyDevicePresence.device_serial.in_(["TEST0", "TEST1"])))
            db.execute(delete(ChannelAccount).where(ChannelAccount.id.in_([SHOP, SHOP + 1])))


def test_interrupted_insert(db_session, scope):
    from sqlalchemy import event

    db = db_session
    row, request = probed(db)
    db.add(DailyInventoryItem(batch_id=row.batch_id, shop_pk=SHOP, product_id="01", id=uuid4(),
                              source_id="TEST", relative_path="01/2.mp4", product_order=1, video_index=2,
                              sha256="b" * 64, size_bytes=3, material={"caption": "TEST"}))
    db.flush()

    def interrupt(mapper, connection, target):
        if target.snapshot["deviceOrder"] == 2:
            raise RuntimeError("TEST_interrupted")

    event.listen(DailyVideoTask, "before_insert", interrupt)
    try:
        with pytest.raises(RuntimeError, match="TEST_interrupted"), db.begin_nested():
            inv.commit_plan(db, ACTOR, request)
    finally:
        event.remove(DailyVideoTask, "before_insert", interrupt)
    assert row.assigned_at is None
    assert not db.scalar(select(DailyVideoTask.id).where(DailyVideoTask.batch_id == row.batch_id))
