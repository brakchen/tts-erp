"""Only an authenticated ERP administrator can extend an existing shop grant."""

from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from tts_erp_v2.access._policy import required_role
from tts_erp_v2.accounts.route_pages import required_pages
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import device_agents
from tts_erp_v2.db.models.device_agents import (
    DeviceAgent,
    DeviceAgentObservation,
    DeviceAgentShop,
)
from tts_erp_v2.db.models.device_routes import DeviceAgentEvent, DeviceRoute
from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding
from tts_erp_v2.publishing.daily.repository import database_now

SERIAL = "TESTPHONE42"
HEADERS = {"X-Requested-With": "tts-erp"}


@pytest.fixture
def grant_case(db_session):
    db = db_session
    app = FastAPI()
    identity = {
        "api_key_role": "admin",
        "user_id": 123,
        "auth_method": "cookie",
        "user_pages": {"page:daily-video-devices"},
    }

    @app.middleware("http")
    async def auth(request, call_next):
        request.scope.update(identity)
        return await call_next(request)

    app.include_router(device_agents.router)
    app.dependency_overrides[get_session] = lambda: db
    agent_id = uuid4()
    now = database_now(db)
    old, shop = [
        db.scalar(
            text(
                "INSERT INTO commerce.shops (platform,shop_id) VALUES ('miaoshou',:name) RETURNING id"
            ),
            {"name": name},
        )
        for name in ("TEST_scope_old", "TEST_scope_added")
    ]
    node = DeviceAgent(
        id=agent_id,
        installation_id=uuid4(),
        os="windows",
        agent_version="2",
        display_name="TEST_scope",
        epoch=2,
        last_seq=7,
        scan_state="ok",
        last_heartbeat_at=now,
    )
    db.add(node)
    db.flush()
    phone = DeviceAgentObservation(
        agent_id=agent_id,
        device_serial=SERIAL,
        adb_state="device",
        present=True,
        remote_allowed=True,
        observed_at=now,
        epoch=2,
        seq=7,
    )
    binding = DailyDeviceBinding(
        device_serial=SERIAL,
        shop_pk=shop,
        machine_label="TEST_slot",
        machine_index=1,
        enabled=True,
        version=4,
        created_by="TEST",
        updated_by="TEST",
    )
    db.add_all([phone, binding, DeviceAgentShop(agent_id=agent_id, shop_pk=old)])
    db.commit()
    path = f"/v2/device-agents/{agent_id}"
    body = {
        "requestId": str(uuid4()),
        "expectedShopPk": shop,
        "expectedBindingVersion": 4,
    }
    return TestClient(app), identity, path, body, node, phone, binding, old


def test_one_shop_without_moving_device(grant_case, db_session):
    client, _, path, body, node, _, binding, old = grant_case
    url = f"{path}/shop-grants/{SERIAL}"
    before = client.get(path).json()
    assert before["shopPks"] == [old]
    assert before["devices"] == []
    candidate = {"deviceSerial": SERIAL, "shopPk": binding.shop_pk, "bindingVersion": 4}
    assert before["shopGrantCandidates"] == [candidate]
    assert client.put(url, json=body, headers=HEADERS).json() == {
        **candidate,
        "agentId": str(node.id),
        "added": True,
    }
    assert client.put(url, json=body, headers=HEADERS).json()["added"] is True
    conflict = client.put(url, json={**body, "expectedShopPk": old}, headers=HEADERS)
    assert conflict.json()["detail"]["code"] == "IDEMPOTENCY_CONFLICT"
    replay = client.put(url, json={**body, "requestId": str(uuid4())}, headers=HEADERS)
    assert replay.json()["added"] is False
    after = client.get(path).json()
    assert after["shopPks"] == sorted([old, binding.shop_pk])
    assert after["shopGrantCandidates"] == []
    assert after["devices"][0]["deviceSerial"] == SERIAL
    assert db_session.get(DeviceRoute, SERIAL) is None
    assert binding.version == 4 and binding.shop_pk == body["expectedShopPk"]
    event = db_session.scalars(
        select(DeviceAgentEvent).where(
            DeviceAgentEvent.event_type == "shop_granted",
            DeviceAgentEvent.target == str(node.id),
        )
    ).one()
    assert event.actor == "user:123" and str(event.request_id) == body["requestId"]


def test_grant_guard_and_stale_confirmation(grant_case, db_session):
    client, identity, path, body, node, phone, binding, old = grant_case
    url = f"{path}/shop-grants/{SERIAL}"
    assert required_role("PUT", url) == "admin"
    assert required_pages("PUT", url) == ("page:daily-video-devices",)

    def submit(**overrides):
        return client.put(url, json={**body, **overrides}, headers=HEADERS)

    assert client.put(url, json=body).status_code == 403
    for field, denied in (
        ("auth_method", "bearer"),
        ("api_key_role", "readwrite"),
        ("user_pages", set()),
    ):
        original = identity[field]
        identity[field] = denied
        assert client.get(path).status_code == 403
        assert submit().status_code == 403
        identity[field] = original
    assert submit(expectedShopPk=True).status_code == 422
    assert submit(expectedShopPk=old).status_code == 409
    assert submit(expectedBindingVersion=3).status_code == 409

    for row, field, value in (
        (node, "status", "revoked"),
        (node, "scan_state", "error"),
        (phone, "observed_at", database_now(db_session) - timedelta(seconds=91)),
        (phone, "epoch", 1),
        (phone, "seq", 6),
        (phone, "adb_state", "unauthorized"),
        (phone, "present", False),
        (binding, "enabled", False),
        (binding, "deleted_at", database_now(db_session)),
    ):
        original = getattr(row, field)
        setattr(row, field, value)
        db_session.commit()
        assert client.get(path).json()["shopGrantCandidates"] == []
        assert submit().status_code == (403 if row is binding else 409)
        setattr(row, field, original)
    db_session.commit()
    assert client.get(path).json()["shopPks"] == [old]


def test_unauthorized_platform_shop_is_not_a_candidate(grant_case, db_session):
    client, _, path, body, _, _, binding, old = grant_case
    no_credentials = db_session.scalar(
        text(
            "INSERT INTO commerce.shops (platform,shop_id) VALUES ('tiktok','TEST_denied_scope') RETURNING id"
        )
    )
    binding.shop_pk = no_credentials
    db_session.commit()
    assert client.get(path).json()["shopGrantCandidates"] == []
    response = client.put(
        f"{path}/shop-grants/{SERIAL}",
        json={**body, "expectedShopPk": no_credentials},
        headers=HEADERS,
    )
    assert response.status_code == 403
    assert client.get(path).json()["shopPks"] == [old]
