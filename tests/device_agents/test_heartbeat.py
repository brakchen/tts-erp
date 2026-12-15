from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.db.models.device_agents import DeviceAgent, DeviceAgentObservation
from tts_erp_v2.db.models.device_routes import DeviceAgentCredential, DeviceAgentPolicy
from tts_erp_v2.device_agents.app import create_app

URL = "/v2/device-agents/me/heartbeat"


def test_snapshots(db_session: Session):
    db = db_session
    app = create_app(enabled=True)
    app.dependency_overrides[get_session] = lambda: db
    clients = []
    nodes = []
    for _ in range(2):
        token = secrets.token_urlsafe(32)
        node = DeviceAgent(
            installation_id=uuid4(),
            display_name="TEST_host",
            os="windows",
            agent_version="2",
            epoch=9,
        )
        db.add(node)
        db.flush()
        nodes.append(node.id)
        db.add(
            DeviceAgentCredential(
                agent_id=node.id,
                token_hash=hashlib.sha256(
                    ("device-agent:v1:" + token).encode()
                ).hexdigest(),
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        db.add(
            DeviceAgentPolicy(
                agent_id=node.id, target_version=8, applied_version=7, is_available=True
            )
        )
        clients.append(TestClient(app, headers={"Authorization": "Bearer " + token}))
    db.commit()
    device = {"deviceSerial": "R58TEST01", "adbState": "device", "remoteAllowed": True}
    body = {
        "requestId": "00000000-0000-4000-8000-000000000103",
        "epoch": 9,
        "agentVersion": "2.0.0",
        "os": "windows",
        "localRemoteAllowed": True,
        "seq": 41,
        "scan": "ok",
        "devices": [device],
        "appliedVersion": 7,
    }
    for client in clients:
        first = client.post(URL, json=body)
        assert first.status_code == 200, first.text
        reply = first.json()
        assert reply == {
            "epoch": 9,
            "acceptedSeq": 41,
            "serverTime": reply["serverTime"],
            "targetVersion": 8,
            "syncRequired": True,
        }
    host = db.get(DeviceAgent, nodes[1])
    seen = host.last_heartbeat_at
    assert client.post(URL, json=body).json() == reply
    db.refresh(host)
    assert host.last_heartbeat_at == seen
    for patch, code in (
        ({"epoch": 8}, "STALE_EPOCH"),
        ({"seq": 40}, "STALE_SEQ"),
        ({"localRemoteAllowed": False}, "SEQ_CONFLICT"),
    ):
        response = client.post(URL, json=body | patch)
        assert response.status_code == 409 and response.json()["detail"]["code"] == code
    empty = body | {"seq": 42, "requestId": str(uuid4()), "devices": []}
    for patch in (
        {"devices": [device, device]},
        {"devices": [device | {"deviceSerial": f"TEST{i}"} for i in range(201)]},
        {"devices": [device | {"deviceSerial": "192.0.2.1:5555"}]},
        {"seq": True},
        {"scan": "error", "reasonCode": "ADB_UNAVAILABLE"},
        {"agentId": str(nodes[0])},
    ):
        assert client.post(URL, json=empty | patch).status_code == 422
    db.refresh(host)
    assert host.last_seq == 41
    assert client.post(URL, json=empty).status_code == 200
    db.expire_all()
    assert db.get(DeviceAgentObservation, (nodes[0], "R58TEST01")).present
    assert not db.get(DeviceAgentObservation, (nodes[1], "R58TEST01")).present
    success = host.last_success_at
    error = empty | {
        "seq": 43,
        "requestId": str(uuid4()),
        "scan": "error",
        "reasonCode": "ADB_UNAVAILABLE",
    }
    del error["devices"]
    assert client.post(URL, json=error).status_code == 200
    db.refresh(host)
    assert host.scan_state == "error" and host.last_success_at == success
    assert client.post(URL, json=body).status_code == 409
    restored = body | {"seq": 45, "requestId": str(uuid4())}
    assert client.post(URL, json=restored).status_code == 200
    db.expire_all()
    phone = db.get(DeviceAgentObservation, (nodes[1], "R58TEST01"))
    previous = phone.observed_at
    assert phone.present and phone.seq == 45
    assert (
        client.post(
            URL, json=error | {"seq": 46, "requestId": str(uuid4())}
        ).status_code
        == 200
    )
    db.refresh(phone)
    db.refresh(host)
    assert phone.observed_at == previous and phone.seq == 45 and phone.present
    assert host.last_reply_json["reasonCode"] == "ADB_UNAVAILABLE"
    assert db.get(DeviceAgentPolicy, nodes[1]).applied_version == 7
