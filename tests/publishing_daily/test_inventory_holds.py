from __future__ import annotations

from uuid import uuid4

import pytest

from tts_erp_v2.publishing.daily import inventory_service as inv
from tts_erp_v2.publishing.daily import service
from tts_erp_v2.publishing.daily.adapters.phone_controls import human_identity

from .test_inventory_plan import probed
from .test_inventory_scope import ACTOR, scope  # noqa: F401

pytestmark = pytest.mark.domain_publishing


def test_change_back(db_session, scope):
    db = db_session
    row, request = probed(db)
    plan = inv.commit_plan(db, ACTOR, request)
    for version, shop in enumerate((97121, 97122, 97121), 1):
        service.upsert_device_binding(db, ACTOR, {"deviceSerial": "TEST0", "machineIndex": 1,
            "machineLabel": "TEST_renamed", "shopPk": shop, "expectedVersion": version, "requestId": str(uuid4())})
        db.flush()
        db.refresh(row)
        assert ("TEST0" in row.device_blocks) == (version > 1)
    assert row.plan_hash == plan["planHash"]
    assert row.device_blocks["TEST0"]["bindingVersion"] == 2


def test_recheck_requires_visible_username():
    payload = {"executionMode": "inventory_v2", "expectedAccount": "one", "noInFlight": True}
    assert human_identity(payload, {"@wrong"})["reasonCode"]
    assert human_identity(payload, {"@one"})["observedAccount"] == "one"


def test_ack_recheck(db_session, scope):
    from sqlalchemy import select
    from tts_erp_v2.db.models.publishing_daily import DailyAction, DailyHold
    from tts_erp_v2.publishing.daily.domain import DailyError
    from tts_erp_v2.publishing.daily.repository import holds_for_action

    db = db_session
    row, request = probed(db)
    inv.commit_plan(db, ACTOR, request)
    source = db.scalar(select(DailyAction).where(DailyAction.operation == "publish_one"))
    hold = DailyHold(batch_id=row.batch_id, source_action_id=source.id, kind="captcha",
                     scope_type="device", scope_key="TEST0", created_by=ACTOR)
    extra = DailyHold(batch_id=row.batch_id, kind="user_pause", scope_type="shop", scope_key="97121", created_by=ACTOR)
    db.add_all([hold, extra])
    db.flush()
    body = {"incidentId": str(hold.id), "requestId": str(uuid4()), "expectedVersion": hold.version}
    service.acknowledge_incident(db, ACTOR, body)
    assert hold.status != "resolved"
    with pytest.raises(DailyError):
        service.request_recheck(db, ACTOR, {**body, "controlReturned": True})
    service.request_recheck(db, ACTOR, {**body, "controlReturned": True, "expectedVersion": hold.version})
    db.flush()
    action = db.get(DailyAction, hold.recheck_action_id)
    assert action.input["expectedAccount"] == source.input["expectedAccount"]
    assert extra in holds_for_action(db, action) and hold not in holds_for_action(db, action)
