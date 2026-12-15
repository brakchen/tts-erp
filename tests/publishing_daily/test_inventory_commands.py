from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import select

from tts_erp_v2.db.models.publishing_daily import DailyInventoryItem
from tts_erp_v2.publishing.daily import inventory_service as inv
from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.daily.inventory_scan import scan
from tts_erp_v2.publishing.daily.manifest import CAPTION_FILES

from .test_inventory_scope import ACTOR, begin, scope  # noqa: F401

pytestmark = pytest.mark.domain_publishing


def test_inventory(db_session, scope, tmp_path, monkeypatch):
    db = db_session
    batch = inv.begin_day(db, ACTOR, begin(db))
    day = date.fromisoformat(batch["businessDate"])

    def command(fn, shop=97121, **kwargs):
        return fn(db, ACTOR, {"requestId": str(uuid4()), "shopPk": shop, "batchId": batch["batchId"], **kwargs})

    def payload(shop):
        data = scan(day, shop, [{"sourceId": "TEST_source", "directoryTemplate": "{shop}/{date}/{spu}",
                                 "allowedRoot": str(tmp_path), "datePattern": "%Y%m%d",
                                 "shopFolders": {str(shop): "TEST"}}])
        return {k: data[k] for k in ("schemaVersion", "items", "manifestHash")}

    root = tmp_path / "TEST" / day.strftime("%Y%m%d")
    root.mkdir(parents=True)
    command(inv.scan_start, 97122, expectedVersion=1)
    assert command(inv.inventory, 97122, attempt=1, **payload(97122))["expected"] == 0
    command(inv.scan_start, expectedVersion=1)
    failed = command(inv.scan_failed, attempt=1, code="TEST_ERROR", message="TEST")
    assert failed["expected"] is None
    command(inv.scan_start, expectedVersion=failed["rowVersion"])
    folder = root / "01"
    folder.mkdir()
    (folder / "1.mp4").write_bytes(b"TEST")
    (folder / CAPTION_FILES[0]).write_text("TEST")
    body = payload(97121)
    with pytest.raises(DailyError):
        command(inv.inventory, attempt=1, **body)
    with pytest.raises(DailyError):
        command(inv.inventory, attempt=2, **{**body, "manifestHash": "0" * 64})
    with monkeypatch.context() as patch:
        patch.setattr(inv, "queue_event", lambda *a, **kw: 1 / 0)
        with pytest.raises(ZeroDivisionError), db.begin_nested():
            command(inv.inventory, attempt=2, **body)
    assert not list(db.scalars(select(DailyInventoryItem)))
    result = command(inv.inventory, attempt=2, **body)
    assert result["expected"] == 1 and result["blockedVideos"] == 0
    assert command(inv.inventory, attempt=2, **body) == result
    assert command(inv.scan_failed, attempt=2, code="TEST_ERROR", message="late")["scanState"] == "ready"
    (folder / "1.mp4").write_bytes(b"changed")
    with pytest.raises(DailyError, match="MANIFEST_FROZEN"):
        command(inv.inventory, attempt=2, **payload(97121))
    assert len(list(db.scalars(select(DailyInventoryItem)))) == 1
