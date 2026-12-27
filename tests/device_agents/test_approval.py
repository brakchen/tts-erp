from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import device_agents
from tts_erp_v2.db.models.device_agents import (
    DeviceAgent,
    DeviceAgentObservation,
    DeviceAgentShop,
)
from tts_erp_v2.db.models.device_routes import DeviceRoute
from tts_erp_v2.db.models.publishing_daily import (
    DailyDeviceBinding,
    DailyDeviceControlLease,
)
from tts_erp_v2.device_agents.routes import fresh, mark_conflicts

ROOT = "/v2/device-agents"
SERIAL = "TESTPHONE22"


def test_age():
    now = datetime.now(UTC)
    for seconds in (30, 90):
        assert fresh(now, now - timedelta(seconds=seconds - 1), seconds)
        assert not fresh(now, now - timedelta(seconds=seconds), seconds)
        assert not fresh(now, now + timedelta(seconds=1), seconds)


def test_move(db_session: Session):
    db = db_session
    app = FastAPI()
    identity = {
        "api_key_role": "admin",
        "user_id": 42,
        "auth_method": "cookie",
        "user_pages": {"page:daily-video-devices"},
    }

    @app.middleware("http")
    async def auth(request, call_next):
        request.scope.update(identity)
        return await call_next(request)

    app.include_router(device_agents.router)
    app.dependency_overrides[get_session] = lambda: db
    client = TestClient(app, headers={"X-Requested-With": "tts-erp"})
    shop = db.scalar(
        text(
            "INSERT INTO commerce.shops (platform,shop_id) VALUES ('miaoshou','TEST_route_approval') RETURNING id"
        )
    )
    db.add(
        DailyDeviceBinding(
            device_serial=SERIAL,
            shop_pk=shop,
            machine_label="TEST_slot",
            machine_index=1,
            enabled=True,
            version=4,
            created_by="TEST",
            updated_by="TEST",
        )
    )
    now = datetime.now(UTC)
    a, b = uuid4(), uuid4()
    for agent in (a, b):
        db.add(
            DeviceAgent(
                id=agent,
                installation_id=uuid4(),
                os="linux",
                agent_version="2",
                display_name="TEST_route",
                epoch=1,
                scan_state="ok",
                last_heartbeat_at=now,
            )
        )
        db.flush()
        db.add(
            DeviceAgentObservation(
                agent_id=agent,
                device_serial=SERIAL,
                adb_state="device",
                present=agent == a,
                remote_allowed=True,
                observed_at=now,
                epoch=1,
                seq=1,
            )
        )
    db.add(DeviceAgentShop(agent_id=a, shop_pk=shop))
    db.commit()

    def approve(agent, generation):
        return client.put(
            f"{ROOT}/{agent}/routes/{SERIAL}",
            json={
                "requestId": str(uuid4()),
                "expectedBindingVersion": 4 if agent == a else 0,
                "expectedGeneration": generation,
                "reason": "TEST_MOVE",
            },
        )

    assert client.get(ROOT + "?limit=101").status_code == 422
    assert len(client.get(ROOT + "?limit=1").json()["items"]) == 1
    unscoped = client.get(f"{ROOT}/{b}").json()
    assert unscoped["onlineCount"] == 0
    assert unscoped["devices"][0]["shopPk"] is None
    assert unscoped["devices"][0]["bindingVersion"] == 0
    assert approve(b, 0).json()["detail"]["code"] == "ROUTE_CONFLICT"
    assert approve(a, 0).json()["routeGeneration"] == 1
    route = db.get(DeviceRoute, SERIAL)
    assert route.shop_pk is None and route.binding_version is None
    duplicate = db.get(DeviceAgentObservation, (b, SERIAL))
    duplicate.present = True
    db.commit()
    assert client.get(f"{ROOT}/{b}").json()["onlineCount"] == 1
    assert client.get(f"{ROOT}/{a}").json()["devices"][0]["routeState"] == "conflict"
    assert approve(b, 1).status_code == 409
    assert db.get(DeviceRoute, SERIAL).agent_id == a
    mark_conflicts(db, [SERIAL])
    db.flush()
    assert db.get(DeviceRoute, SERIAL).state == "conflict"
    assert not client.get(f"{ROOT}/{a}").json()["devices"][0]["canReapprove"]
    duplicate.present = False
    db.commit()
    device = client.get(f"{ROOT}/{a}").json()["devices"][0]
    assert device["routeState"] == "conflict" and device["canReapprove"]
    assert db.get(DeviceRoute, SERIAL).state == "conflict"
    duplicate.present = True
    db.get(DeviceAgentObservation, (a, SERIAL)).present = False
    lease = DailyDeviceControlLease(
        device_serial=SERIAL,
        session_id=uuid4(),
        holder_actor="TEST_user",
        expires_at=now + timedelta(minutes=5),
    )
    db.add(lease)
    db.commit()
    assert approve(b, 1).json()["detail"]["code"] == "DEVICE_BUSY"
    lease.expires_at = now - timedelta(minutes=1)
    db.commit()
    assert approve(b, 0).status_code == 409
    assert approve(b, 1).json()["routeGeneration"] == 2
    assert db.get(DeviceRoute, SERIAL).agent_id == b
    assert db.get(DeviceAgentShop, (b, shop)) is None
    assert db.get(DailyDeviceBinding, SERIAL).version == 4
    identity["user_pages"] = set()
    assert client.get(f"{ROOT}/{b}").status_code == 403
