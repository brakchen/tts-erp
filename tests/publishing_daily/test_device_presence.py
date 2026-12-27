from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import daily_video as api
from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding

pytestmark = [pytest.mark.domain_api]


def client(db_session: Session) -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def authenticated(request, call_next):
        request.scope.update(api_key_role="readwrite", api_key_hash="TEST_presence", auth_method="bearer")
        return await call_next(request)

    app.include_router(api.router)
    app.dependency_overrides[get_session] = lambda: db_session
    return TestClient(app)


def binding(db: Session, serial: str) -> None:
    db.execute(text(
        "INSERT INTO commerce.shops (id, platform, shop_id) OVERRIDING SYSTEM VALUE "
        "VALUES (4, 'tiktok', 'TEST_SHOP_DEVICE_PRESENCE') ON CONFLICT DO NOTHING"
    ))
    index = (db.scalar(select(func.max(DailyDeviceBinding.machine_index)).where(
        DailyDeviceBinding.shop_pk == 4,
        DailyDeviceBinding.deleted_at.is_(None),
    )) or 0) + 1
    db.add(DailyDeviceBinding(
        device_serial=serial, shop_pk=4, machine_label="TEST-presence",
        machine_index=index, enabled=True, version=1, created_by="TEST", updated_by="TEST",
    ))
    db.commit()


def report(browser: TestClient, devices: list[dict]):
    return browser.post("/v2/daily-video/device-presence", json={"devices": devices})


def list_item(browser: TestClient, serial: str) -> dict:
    response = browser.get("/v2/daily-video/device-bindings", params={"shopPk": 4})
    assert response.status_code == 200
    return next(item for item in response.json()["items"] if item["deviceSerial"] == serial)


def test_reported_device_shows_as_online(db_session: Session) -> None:
    serial = "TESTPR" + uuid4().hex[:8].upper()
    binding(db_session, serial)

    with client(db_session) as browser:
        response = report(browser, [
            {"deviceSerial": serial, "adbState": "device"},
            {"deviceSerial": "TESTOTHER" + uuid4().hex[:6].upper(), "adbState": "unauthorized"},
        ])
        assert response.status_code == 200
        assert response.json()["reported"] == 2

        item = list_item(browser, serial)
        assert item["online"] is True
        assert item["adbState"] == "device"
        assert item["lastSeenAt"]


def test_stale_presence_is_offline_but_keeps_the_last_state(db_session: Session) -> None:
    serial = "TESTPR" + uuid4().hex[:8].upper()
    binding(db_session, serial)

    with client(db_session) as browser:
        assert report(browser, [{"deviceSerial": serial, "adbState": "device"}]).status_code == 200
        db_session.execute(text(
            "UPDATE publishing.daily_device_presence "
            "SET reported_at = now() - interval '2 minutes' WHERE device_serial = :serial"
        ), {"serial": serial})

        item = list_item(browser, serial)
        assert item["online"] is False
        assert item["adbState"] == "device"


def test_presence_payload_is_validated(db_session: Session) -> None:
    with client(db_session) as browser:
        for devices in (
            [],
            [{"deviceSerial": "BAD SERIAL", "adbState": "device"}],
            [{"deviceSerial": "TESTVALID", "adbState": "exploded"}],
            [{"deviceSerial": "TESTVALID"}],
        ):
            response = report(browser, devices)
            assert response.status_code == 422
            assert response.json()["detail"]["code"] == "INVALID_DEVICE_PRESENCE"


def test_presence_is_not_publish_or_control_permission(db_session, monkeypatch):
    monkeypatch.delenv("TTS_ERP_DEVICE_BRIDGE_URL", raising=False)
    binding(db_session, "TESTSTATUS")
    with client(db_session) as browser:
        row = list_item(browser, "TESTSTATUS")
        assert row["canPublish"] is False and row["canControl"] is False
        assert row["controlReason"] == "DEVICE_BRIDGE_NOT_CONFIGURED"
        assert row["connectionHost"] is None


def test_legacy_takeover_requires_live_configured_bridge(db_session, monkeypatch):
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_URL", "https://test.invalid")
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_SECRET", "TEST_" + "x" * 40)
    serial = "TESTPR" + uuid4().hex[:8].upper()
    binding(db_session, serial)
    with client(db_session) as browser:
        assert report(browser, [{"deviceSerial": serial, "adbState": "device"}]).status_code == 200
        response = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": serial})
        assert response.status_code == 200
        assert list_item(browser, serial)["canForce"] is True
        assert report(browser, [{"deviceSerial": serial, "adbState": "offline"}]).status_code == 200
        row = list_item(browser, serial)
        assert not row["canForce"] and not row["canControl"] and row["controlReason"] == "OFFLINE"
        monkeypatch.delenv("TTS_ERP_DEVICE_BRIDGE_URL")
        row = list_item(browser, serial)
        assert not row["canForce"] and row["controlReason"] == "DEVICE_BRIDGE_NOT_CONFIGURED"
