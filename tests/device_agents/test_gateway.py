import hashlib
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Lock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import DeviceAgentCredential
from tts_erp_v2.device_agents.app import create_app
from tts_erp_v2.device_agents.gateway import clear

URL = "/v2/device-agents/me/channel"
HELLO = {"type": "hello", "epoch": 1, "protocol": 1}


def register(db):
    token = secrets.token_urlsafe(32)
    node = DeviceAgent(
        installation_id=uuid4(),
        display_name="TEST",
        os="linux",
        agent_version="1",
        epoch=1,
    )
    db.add(node)
    db.flush()
    cred = DeviceAgentCredential(
        agent_id=node.id,
        token_hash=hashlib.sha256(("device-agent:v1:" + token).encode()).hexdigest(),
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db.add(cred)
    db.commit()
    return node, cred, {"Authorization": "Bearer " + token}


def test_channel(db_session):
    db = db_session
    app = create_app(enabled=True)
    # The isolated fixture shares one outer transaction. Serialize only that
    # connection, like a pool with capacity one.
    lock = Lock()

    @contextmanager
    def factory():
        with lock:
            try:
                yield db
            finally:
                db.rollback()

    app.state.gateway_db = factory
    node, cred, headers = register(db)
    other, _, second = register(db)
    with TestClient(app) as client:
        for invalid in (
            {},
            headers | {"cookie": "TEST"},
            headers | {"origin": "https://test.invalid"},
        ):
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect(URL, headers=invalid),
            ):
                pytest.fail("invalid credentials")
        for msg in (HELLO | {"epoch": 2}, HELLO | {"extra": 1}, {"type": "ping"}):
            with client.websocket_connect(URL, headers=headers) as ws:
                ws.send_json(msg)
                assert ws.receive()["code"] == 4003
        with client.websocket_connect(URL, headers=headers) as first:
            first.send_json(HELLO)
            assert first.receive_json()["type"] == "ready"
            db.refresh(node)
            stale = node.channel_id
            with (
                client.websocket_connect(URL, headers=second) as peer,
                client.websocket_connect(URL, headers=headers) as new,
            ):
                peer.send_json(HELLO)
                assert peer.receive_json()["type"] == "ready"
                new.send_json(HELLO)
                ready = new.receive_json()
                assert first.receive()["code"] == 4001
                clear(db, node.id, stale)
                db.commit()
                db.refresh(node)
                assert str(node.channel_id) == ready["channelId"] != str(stale)
                assert node.channel_epoch == 1 and node.channel_seen_at
                for ch in (peer, new):
                    ch.send_json({"type": "ping"})
                    assert ch.receive_json() == {"type": "pong"}
                cred.expires_at = datetime.now(UTC) - timedelta(seconds=2)
                db.commit()
                new.send_json({"type": "ping"})
                assert new.receive()["code"] == 4003
                peer.send_json({"type": "ping"})
                assert peer.receive_json() == {"type": "pong"}
        assert not app.state.hub.nodes
    db.refresh(node)
    db.refresh(other)
    assert node.channel_id is None and other.channel_id is None

    # A fresh ASGI process has no inherited socket and must allocate a new ID.
    restarted = create_app(enabled=True)
    restarted.state.gateway_db = factory
    with TestClient(restarted) as client:
        with client.websocket_connect(URL, headers=second) as ws:
            ws.send_json(HELLO)
            assert ws.receive_json()["channelId"] != ready["channelId"]
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}
        with client.websocket_connect(URL, headers=headers) as ws:
            ws.send_json(HELLO)
            assert ws.receive()["code"] == 4003
