from __future__ import annotations

import base64
import hashlib
import hmac
import json
from time import time
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import daily_video as api
from tts_erp_v2.db.models.publishing_daily import (
    DailyDeviceBinding,
    DailyHold,
    DailyResourceLease,
)
from tts_erp_v2.publishing.daily import device_control
from tts_erp_v2.publishing.daily.domain import DailyError

pytestmark = [pytest.mark.domain_api]

SECRET = "TEST_" + "x" * 40


def client(db_session: Session, *, role: str = "readwrite", method: str = "bearer") -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def authenticated(request, call_next):
        request.scope.update(api_key_role=role, api_key_hash="TEST_key_hash", auth_method=method)
        return await call_next(request)

    app.include_router(api.router)
    app.dependency_overrides[get_session] = lambda: db_session
    return TestClient(app)


def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_URL", "https://devices.example.com")
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_SECRET", SECRET)


def binding(db: Session, serial: str) -> None:
    db.execute(text(
        "INSERT INTO commerce.shops (id, platform, shop_id) OVERRIDING SYSTEM VALUE "
        "VALUES (4, 'tiktok', 'TEST_SHOP_DEVICE_CONTROL') ON CONFLICT DO NOTHING"
    ))
    index = (db.scalar(select(func.max(DailyDeviceBinding.machine_index)).where(
        DailyDeviceBinding.shop_pk == 4,
    )) or 0) + 1
    db.add(DailyDeviceBinding(
        device_serial=serial, shop_pk=4, machine_label="TEST-control",
        machine_index=index, enabled=True, version=1, created_by="TEST", updated_by="TEST",
    ))
    # Commit the savepoint: a refused session rolls back pending work, and the
    # binding must survive for the follow-up force request.
    db.commit()


def decode_token(token: str) -> tuple[dict, bytes]:
    body, signature = token.split(".")
    digest = hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest()
    assert base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)) == digest
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return payload, digest


def test_config_requires_https_url_and_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TTS_ERP_DEVICE_BRIDGE_URL", raising=False)
    monkeypatch.delenv("TTS_ERP_DEVICE_BRIDGE_SECRET", raising=False)
    with pytest.raises(DailyError) as error:
        device_control._config()
    assert error.value.code == "DEVICE_BRIDGE_NOT_CONFIGURED"

    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_URL", "http://devices.example.com")
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_SECRET", SECRET)
    with pytest.raises(DailyError) as error:
        device_control._config()
    assert error.value.code == "DEVICE_BRIDGE_NOT_CONFIGURED"


def test_cookie_command_requires_csrf(db_session: Session) -> None:
    with client(db_session, method="cookie") as browser:
        result = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": "TESTDEVICE"})
    assert result.status_code == 403


def test_readonly_cannot_open_control(db_session: Session) -> None:
    with client(db_session, role="readonly") as browser:
        result = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": "TESTDEVICE"})
    assert result.status_code == 403


def test_missing_bridge_configuration_is_reported(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TTS_ERP_DEVICE_BRIDGE_URL", raising=False)
    monkeypatch.delenv("TTS_ERP_DEVICE_BRIDGE_SECRET", raising=False)
    with client(db_session) as browser:
        result = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": "TESTDEVICE"})
    assert result.status_code == 503
    assert result.json()["detail"]["code"] == "DEVICE_BRIDGE_NOT_CONFIGURED"


def test_device_control_session_is_scoped_to_the_device(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    serial = "TESTDC" + uuid4().hex[:8].upper()
    configured(monkeypatch)
    binding(db_session, serial)
    with client(db_session) as browser:
        result = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": serial})
    assert result.status_code == 200
    body = result.json()
    assert body["deviceSerial"] == serial
    assert body["bridgeUrl"] == "https://devices.example.com"
    assert body["mode"] == "idle"
    assert body["generation"] == 1
    assert body["sessionId"]
    payload, _ = decode_token(body["token"])
    assert payload["sid"] == body["sessionId"]
    assert payload["generation"] == 1
    assert payload["v"] == 1
    assert payload["aud"] == "tts-erp-device-bridge"
    assert payload["serial"] == serial
    assert payload["exp"] > int(time())


def test_busy_device_is_denied_without_a_human_hold(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    serial = "TESTDC" + uuid4().hex[:8].upper()
    configured(monkeypatch)
    binding(db_session, serial)
    db_session.add(DailyResourceLease(
        resource_key=f"device:{serial}", state="leased",
    ))
    db_session.flush()
    with client(db_session) as browser:
        result = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": serial})
    assert result.status_code == 409
    assert result.json()["detail"]["code"] == "DEVICE_BUSY"


def test_captcha_hold_allows_control_of_a_busy_device(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    serial = "TESTDC" + uuid4().hex[:8].upper()
    configured(monkeypatch)
    binding(db_session, serial)
    db_session.add(DailyResourceLease(
        resource_key=f"device:{serial}", state="leased",
    ))
    hold = DailyHold(
        kind="captcha", scope_type="device", scope_key=serial,
        status="awaiting_human", version=1, created_by="TEST", facts={},
    )
    db_session.add(hold)
    db_session.flush()
    with client(db_session) as browser:
        result = browser.post("/v2/daily-video/device-control/session", json={"incidentId": str(hold.id)})
    assert result.status_code == 200
    assert result.json()["deviceSerial"] == serial
    assert result.json()["mode"] == "hold"


def test_second_session_is_occupied_and_force_takeover_replaces_it(
    db_session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    serial = "TESTDC" + uuid4().hex[:8].upper()
    configured(monkeypatch)
    binding(db_session, serial)
    monkeypatch.setattr(api.device_control, "kick_previous_sessions", lambda *a, **k: True)

    with client(db_session) as browser:
        first = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": serial})
        assert first.status_code == 200
        first_body = first.json()

        occupied = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": serial})
        assert occupied.status_code == 409
        assert occupied.json()["detail"]["code"] == "DEVICE_CONTROL_OCCUPIED"

        forced = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": serial, "force": True})
        assert forced.status_code == 200
        forced_body = forced.json()
        assert forced_body["generation"] == first_body["generation"] + 1
        assert forced_body["sessionId"] != first_body["sessionId"]

        old_heartbeat = browser.post(
            f"/v2/daily-video/device-control/session/{first_body['sessionId']}/heartbeat",
            json={"deviceSerial": serial, "generation": first_body["generation"], "requestId": str(uuid4())},
        )
        assert old_heartbeat.status_code == 409
        assert old_heartbeat.json()["detail"]["code"] == "DEVICE_CONTROL_PREEMPTED"

        heartbeat = browser.post(
            f"/v2/daily-video/device-control/session/{forced_body['sessionId']}/heartbeat",
            json={"deviceSerial": serial, "generation": forced_body["generation"], "requestId": str(uuid4())},
        )
        assert heartbeat.status_code == 200

        released = browser.post(
            f"/v2/daily-video/device-control/session/{forced_body['sessionId']}/release",
            json={"deviceSerial": serial, "generation": forced_body["generation"], "requestId": str(uuid4())},
        )
        assert released.status_code == 200
        assert released.json() == {"released": True}


def test_busy_automation_can_be_force_taken_over(
    db_session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    serial = "TESTDC" + uuid4().hex[:8].upper()
    configured(monkeypatch)
    binding(db_session, serial)
    db_session.add(DailyResourceLease(
        resource_key=f"device:{serial}", state="leased",
    ))
    db_session.commit()
    with client(db_session) as browser:
        busy = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": serial})
        assert busy.status_code == 409
        assert busy.json()["detail"]["code"] == "DEVICE_BUSY"
        forced = browser.post("/v2/daily-video/device-control/session",
                              json={"deviceSerial": serial, "force": True})
        assert forced.status_code == 200
        assert forced.json()["automationBusy"] is True


def test_token_refresh_requires_the_current_session(
    db_session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    serial = "TESTDC" + uuid4().hex[:8].upper()
    configured(monkeypatch)
    binding(db_session, serial)
    monkeypatch.setattr(api.device_control, "kick_previous_sessions", lambda *a, **k: True)

    with client(db_session) as browser:
        first = browser.post("/v2/daily-video/device-control/session", json={"deviceSerial": serial})
        assert first.status_code == 200
        body = first.json()
        sid, generation = body["sessionId"], body["generation"]
        old_payload, _ = decode_token(body["token"])

        refreshed = browser.post(
            f"/v2/daily-video/device-control/session/{sid}/token",
            json={"deviceSerial": serial, "generation": generation, "requestId": str(uuid4())},
        )
        assert refreshed.status_code == 200
        fresh = refreshed.json()
        assert fresh["sessionId"] == sid
        assert fresh["generation"] == generation
        fresh_payload, _ = decode_token(fresh["token"])
        assert fresh_payload["sid"] == sid
        assert fresh_payload["generation"] == generation
        assert fresh_payload["exp"] >= old_payload["exp"]

        heartbeat = browser.post(
            f"/v2/daily-video/device-control/session/{sid}/heartbeat",
            json={"deviceSerial": serial, "generation": generation, "requestId": str(uuid4())},
        )
        assert heartbeat.status_code == 200

        stale = browser.post(
            f"/v2/daily-video/device-control/session/{sid}/token",
            json={"deviceSerial": serial, "generation": generation + 1, "requestId": str(uuid4())},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "DEVICE_CONTROL_PREEMPTED"

        forced = browser.post(
            "/v2/daily-video/device-control/session",
            json={"deviceSerial": serial, "force": True},
        )
        assert forced.status_code == 200
        assert forced.json()["generation"] == generation + 1

        replaced = browser.post(
            f"/v2/daily-video/device-control/session/{sid}/token",
            json={"deviceSerial": serial, "generation": generation, "requestId": str(uuid4())},
        )
        assert replaced.status_code == 409
        assert replaced.json()["detail"]["code"] == "DEVICE_CONTROL_PREEMPTED"
