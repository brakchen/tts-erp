from __future__ import annotations

import pytest
from sqlalchemy import select, text

from tts_erp_v2.db.models.publishing_daily import (
    DailyDeviceBinding,
    DailyExecutorGrant,
    DailyShopRun,
)
from tts_erp_v2.publishing.daily import inventory_service as inv
from tts_erp_v2.publishing.daily import service
from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.daily.repository import execution_session

pytestmark = pytest.mark.domain_publishing
ACTOR = "key:TEST_daily"


@pytest.fixture
def scope(db_session, monkeypatch):
    for key, value in {"ENABLED": "1", "SHOPS": "97121,97122", "START": "00:00", "TZ": "Asia/Shanghai"}.items():
        monkeypatch.setenv("DAILY_INVENTORY_" + key, value)
    db_session.execute(text("INSERT INTO commerce.shops (id, platform, shop_id) OVERRIDING SYSTEM VALUE "
                            "VALUES (97121, 'tiktok', 'TEST_inv1'), (97122, 'tiktok', 'TEST_inv2')"))
    grant = DailyExecutorGrant(actor=ACTOR, operations=["coordinate_daily", "publish_one", "precheck_device"],
                               resources=["daily-shop:97121"], shop_pks=[97121, 97122])
    db_session.add(grant)
    db_session.flush()
    return grant


def begin(db):
    day = inv.day_context(db, ACTOR, {})["businessDate"]
    return {"businessDate": day, "protocolVersion": 2, "hostId": "TEST_host", "requestId": "TEST_begin"}


def test_begin(db_session, scope):
    db = db_session
    body = begin(db)
    with pytest.raises(DailyError):
        inv.begin_day(db, ACTOR, {**body, "shopPks": [10]})
    first = inv.begin_day(db, ACTOR, body)
    assert first["created"] and len(first["shops"]) == 2
    assert len(list(db.scalars(select(DailyShopRun)))) == 2
    again = inv.begin_day(db, ACTOR, {**body, "requestId": "TEST_again"})
    assert again["batchId"] == first["batchId"] and not again["created"]
    scope.shop_pks = [97121]
    db.flush()
    with pytest.raises(DailyError):
        inv.begin_day(db, ACTOR, body)
    scope.enabled = False
    db.flush()
    with pytest.raises(DailyError):
        inv.day_context(db, ACTOR, {})


def test_device_scope(db_session, scope):
    db = db_session
    binding = DailyDeviceBinding(device_serial="TEST1234", shop_pk=97121, machine_index=1, machine_label="TEST", created_by=ACTOR, updated_by=ACTOR)
    db.add(binding)
    db.flush()
    params = {"protocolVersion": 2, "shopPks": [97121], "operations": ["publish_one"],
              "resources": ["device:TEST1234"], "clientInstance": "TEST", "sessionToken": "x" * 32,
              "requestId": "TEST_registration"}
    result = service.register_execution_session(db, ACTOR, params)
    session = {**params, **result}
    assert execution_session(db, ACTOR, session, protocol="2").resources == params["resources"]
    with pytest.raises(DailyError):
        execution_session(db, ACTOR, session)
    binding.enabled = False
    db.flush()
    with pytest.raises(DailyError):
        service.register_execution_session(db, ACTOR, params)
    with pytest.raises(DailyError):
        execution_session(db, ACTOR, session, protocol="2")
