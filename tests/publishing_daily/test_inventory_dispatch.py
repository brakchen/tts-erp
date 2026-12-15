from __future__ import annotations

from uuid import uuid4

import pytest

from tts_erp_v2.db.models.publishing_daily import DailyResourceLease
from tts_erp_v2.publishing.daily import inventory_service as inv
from tts_erp_v2.publishing.daily import service

from .test_inventory_probes import online, params, ready
from .test_inventory_scope import ACTOR, scope  # noqa: F401

pytestmark = pytest.mark.domain_publishing


def worker(db, serial="TEST0"):
    data = {"protocolVersion": 2, "resources": ["device:" + serial], "shopPks": [97121],
            "sessionToken": str(uuid4()), "clientInstance": "TEST", "requestId": str(uuid4()),
            "operations": ["precheck_device", "publish_one"]}
    info = service.register_execution_session(db, ACTOR, data)
    return {"executionSessionId": info["executionSessionId"], "sessionToken": data["sessionToken"],
            "requestId": str(uuid4())}


def test_dispatch(db_session, scope):
    db = db_session
    row = ready(db)
    for serial in ("TEST0", "TEST1"):
        online(db, serial)
    inv.open_probe(db, ACTOR, params(row))
    first = worker(db)
    action = service.claim_work(db, ACTOR, first)["action"]
    assert action["resources"] == ["device:TEST0"]
    assert service.claim_work(db, ACTOR, worker(db))["status"] == "wait"
    assert service.claim_work(db, ACTOR, worker(db, "TEST1"))["action"]["resources"] == ["device:TEST1"]
    assert db.get(DailyResourceLease, "device:TEST0").state == "leased"
    assert service.claim_work(db, ACTOR, first)["action"]["actionId"] == action["actionId"]
