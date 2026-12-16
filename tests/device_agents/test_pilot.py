from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from tests.device_agents.test_gateway import HELLO, URL, gateway_app, register
from tests.device_agents.test_readiness import seed_ready
from tts_erp_v2.db.models.device_agents import DeviceAgentObservation
from tts_erp_v2.db.models.device_routes import DeviceAgentCredential, DeviceRoute
from tts_erp_v2.device_agents.app import create_app
from tts_erp_v2.publishing.daily.device_control import issue_session, release
from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.device_lock import _lock_device_slot

HEALTH = "/v2/device-agents/health"


def test_two_nodes_reconnect(db_session):
    assert TestClient(create_app(enabled=False)).get(HEALTH).status_code == 404
    app = gateway_app(db_session)
    a, b = [register(db_session)[2] for _ in range(2)]
    with TestClient(app) as client:
        previous = set()
        for _ in range(2):
            with (
                client.websocket_connect(URL, headers=a) as first,
                client.websocket_connect(URL, headers=b) as second,
            ):
                current = set()
                for ws in (first, second):
                    ws.send_json(HELLO)
                    current.add(ws.receive_json()["channelId"])
                assert len(current) == 2 and current.isdisjoint(previous)
                previous = current
                assert client.get(HEALTH).json() == {
                    "ready": True,
                    "channels": 2,
                    "streams": 0,
                    "gaps": 0,
                }
            assert client.get(HEALTH).json()["channels"] == 0

        def broken():
            raise SQLAlchemyError("private")

        app.state.gateway_db = broken
        response = client.get(HEALTH)
        assert response.status_code == 503 and "private" not in response.text


def test_explicit_cutover(db_session, monkeypatch):
    db = db_session
    now, _, node, _ = seed_ready(db, monkeypatch)
    serial = "TESTPHONE0"
    actor = "TEST_pilot"
    params = {"deviceSerial": serial}
    phone = db.get(DeviceAgentObservation, (node.id, serial))
    node.last_heartbeat_at = node.channel_seen_at = phone.observed_at = now
    db.add(
        DeviceAgentCredential(
            agent_id=node.id, token_hash="a" * 64, expires_at=now + timedelta(days=1)
        )
    )
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_URL", "https://bridge.invalid")
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_SECRET", "TEST_" + "x" * 32)
    key = "TTS_ERP_DEVICE_AGENT_GATEWAY_URL"
    monkeypatch.setenv(key, "wss://test.invalid/tts/v2/device-agents/viewer")

    def switch(state):
        _lock_device_slot(db, serial)
        route = db.get(DeviceRoute, serial, populate_existing=True)
        route.state = state
        route.generation += 1
        route.changed_by = actor
        db.flush()

    db.flush()
    switch("legacy")
    old = issue_session(db, actor, params)
    assert old["bridgeUrl"].startswith("https://bridge.invalid")
    db.flush()
    assert release(db, actor, old)["released"]
    switch("active")
    new = issue_session(db, actor, params)
    assert new["transport"] == "agent-stream-v1"
    db.flush()
    assert release(db, actor, new)["released"]
    db.flush()
    monkeypatch.delenv(key)
    with pytest.raises(DailyError, match="AGENT_GATEWAY_NOT_CONFIGURED"):
        issue_session(db, actor, params)
    node.channel_id = None
    db.flush()
    with pytest.raises(DailyError, match="CHANNEL_OFFLINE"):
        issue_session(db, actor, params)
    switch("legacy")
    assert issue_session(db, actor, params)["bridgeUrl"] == old["bridgeUrl"]
