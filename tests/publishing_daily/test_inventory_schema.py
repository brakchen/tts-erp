from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tts_erp_v2.db.models.publishing_daily import (
    DailyBatch,
    DailyInventoryItem,
    DailyShopRun,
    DailyVideoTask,
)

pytestmark = pytest.mark.domain_publishing


def test_inventory_schema(db_session):
    db = db_session
    db.execute(text("INSERT INTO commerce.shops (id, platform, shop_id) OVERRIDING SYSTEM VALUE "
                    "VALUES (97123, 'tiktok', 'TEST_inventory')"))
    parent = DailyBatch(workflow_key="TEST_inventory", business_date=date(2026, 12, 1),
                        policy_version="v1", created_by="TEST_inventory")
    db.add(parent)
    db.flush()
    key = {"batch_id": parent.id, "shop_pk": 97123}

    def reject(row):
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(row)
            db.flush()

    def item(**changes):
        return DailyInventoryItem(**{**key, "id": uuid4(), "product_order": 1, "video_index": 1,
                                     "source_id": "TEST_source", "relative_path": "1.mp4",
                                     "product_id": "001", **changes})

    reject(item())
    reject(DailyShopRun(**key, shop_name=None))
    reject(DailyShopRun(**key, shop_name="TEST_shop", scan_state="ready"))
    reject(DailyShopRun(**key, shop_name="TEST_shop", plan_hash="partial"))
    run = DailyShopRun(**key, shop_name="TEST_shop", scan_state="ready", manifest_hash="empty")
    db.add(run)
    db.flush()
    assert run.device_blocks == {} and run.assigned_at is None
    video = dict(**key, product_id="001", snapshot={})
    reject(DailyVideoTask(**video))
    task = DailyVideoTask(**video, device_serial="TEST001")
    db.add(task)
    db.flush()
    reject(item(device_order=1))
    reject(item(task_id=task.id, device_order=1, issue_code="TEST_issue"))
    db.add(item(task_id=task.id, device_order=1))
    db.flush()
    reject(item(video_index=2))
    reject(item(relative_path="2.mp4"))
    reject(item(relative_path="2.mp4", video_index=2, task_id=task.id, device_order=2))
    reject(item(relative_path="2.mp4", video_index=2, task_id=uuid4(), device_order=2))
