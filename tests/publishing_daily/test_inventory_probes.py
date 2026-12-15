from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from tts_erp_v2.db.models.publishing_daily import (
    DailyAction,
    DailyDeviceBinding,
    DailyDevicePresence,
    DailyInventoryItem,
    DailyShopRun,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily import inventory_service as inv
from tts_erp_v2.publishing.daily.repository import database_now

from .test_inventory_scope import ACTOR, begin

pytestmark = pytest.mark.domain_publishing
SHOP = 97121


def ready(db, count=2):
    batch = inv.begin_day(db, ACTOR, begin(db))
    row = db.get(DailyShopRun, (UUID(batch["batchId"]), SHOP))
    row.scan_state, row.manifest_hash = "ready", "f" * 64
    for i in range(count):
        db.add(DailyDeviceBinding(device_serial=f"TEST{i}", shop_pk=SHOP, machine_label="TEST",
                                  machine_index=i + 1, created_by=ACTOR, updated_by=ACTOR))
    db.add(DailyInventoryItem(batch_id=row.batch_id, shop_pk=SHOP, product_id="01", id=uuid4(),
                              source_id="TEST", relative_path="01/1.mp4", product_order=1, video_index=1,
                              sha256="a" * 64, size_bytes=3, material={"caption": "TEST", "publicationMarker": "#tkd" + "a" * 32}))
    db.flush()
    return row


def online(db, serial):
    db.add(DailyDevicePresence(device_serial=serial, adb_state="device", reported_at=database_now(db)))
    db.flush()


def params(row):
    return {"requestId": str(uuid4()), "batchId": str(row.batch_id), "shopPk": row.shop_pk,
            "manifestHash": row.manifest_hash}


def test_probes(db_session, scope):
    db = db_session
    row = ready(db)
    assert inv.open_probe(db, ACTOR, params(row))["state"] == "waiting_devices"
    assert not list(db.scalars(select(DailyVideoTask)))
    for serial in ("TEST0", "TEST1"):
        online(db, serial)
    result = inv.open_probe(db, ACTOR, params(row))
    assert result["state"] == "probing"
    actions = list(db.scalars(select(DailyAction).order_by(DailyAction.device_serial)))
    assert len(actions) == 2 and actions[0].resources == ["device:TEST0"]
    actions[0].status = "settled"
    db.flush()
    assert inv.open_probe(db, ACTOR, params(row))["probeRound"] == result["probeRound"]
    row.probe_deadline = database_now(db) - timedelta(seconds=1)
    db.flush()
    assert inv.open_probe(db, ACTOR, params(row))["probeRound"] == result["probeRound"] + 1
    db.refresh(actions[1])
    assert actions[1].status == "cancelled"
