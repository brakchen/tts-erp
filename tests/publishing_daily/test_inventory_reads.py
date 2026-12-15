from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event

from tts_erp_v2.db.models.publishing_daily import (
    DailyInventoryItem,
    DailyShopRun,
    DailyVideoTask,
)
from tts_erp_v2.publishing.daily import inventory_read as read
from tts_erp_v2.publishing.daily import inventory_service as inv
from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.daily.repository import database_now

from .test_inventory_scope import ACTOR, begin

pytestmark = pytest.mark.domain_publishing


def test_a13(db_session, scope):
    db = db_session
    assert read.overview(db, ACTOR)["startState"] == "not_started"
    batch = inv.begin_day(db, ACTOR, begin(db))
    run = db.get(DailyShopRun, (UUID(batch["batchId"]), 97121))
    run.scan_state, run.manifest_hash = "ready", "TEST"
    fixture = json.loads(Path(__file__).with_name("recovery.json").read_text())
    for key in [*fixture["confirmedAtDisconnect"], fixture["uncertain"], *fixture["unsentAtDisconnect"]]:
        product, index = key.split("/")
        task = DailyVideoTask(batch_id=run.batch_id, shop_pk=run.shop_pk, device_serial="TEST0",
                              product_id=product, snapshot={"accountSlot": 1}, publish_status="queued")
        if key in fixture["confirmedAtDisconnect"]:
            task.publish_status, task.platform_video_id, task.verified_at = "published_verified", "TEST" + key, database_now(db)
        if key == fixture["uncertain"]:
            task.publish_status = "unknown"
            uncertain = task
        db.add(task)
        db.flush()
        db.add(DailyInventoryItem(id=uuid4(), batch_id=run.batch_id, shop_pk=run.shop_pk, source_id="TEST",
            relative_path=key, product_id=product, product_order=int(product), video_index=int(index),
            task_id=task.id, device_order=2 * int(product) + int(index) - 2))
    db.flush()
    for state in ("disconnect", "verified"):
        queries = []
        with db.no_autoflush:
            def count(*args, queries=queries):
                queries.append(1)
            event.listen(db.connection(), "before_cursor_execute", count)
            result = read.overview(db, ACTOR)
            event.remove(db.connection(), "before_cursor_execute", count)
        assert len(queries) <= 10
        shop, other = result["shops"]
        assert shop["expected"] == 20 and other["expected"] is None
        assert [shop[k] for k in ("confirmed", "pendingVerification", "unsent")] == fixture["expected"][state]
        uncertain.publish_status, uncertain.platform_video_id, uncertain.verified_at = "published_verified", "TEST_unique", database_now(db)
        db.flush()
    page = read.items(db, ACTOR, batch["batchId"], 97121, limit=10)
    assert len(page["items"]) == 10
    last = read.items(db, ACTOR, batch["batchId"], 97121, limit=10, cursor=page["nextCursor"])
    assert last["nextCursor"] is None and last["items"][0]["productId"] == "06"
    scope.shop_pks = [97122]
    db.flush()
    with pytest.raises(DailyError):
        read.items(db, ACTOR, batch["batchId"], 97121)


def test_etag(db_session, scope):
    from .test_api import client
    with client(db_session, key_hash="TEST_daily") as browser:
        path = "/v2/daily-video/days"
        first = browser.get(path)
        assert first.status_code == 200 and len(first.json()["shops"]) == 2
        assert browser.get(path, headers={"If-None-Match": first.headers["etag"]}).status_code == 304
        assert browser.get(path + "?shopPk=19").status_code == 403
