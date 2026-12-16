from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.db.models.device_agents import DeviceAgent, DeviceAgentObservation
from tts_erp_v2.device_agents import updates
from tts_erp_v2.device_agents.app import create_app
from tts_erp_v2.device_agents.boots import current_agent
from tts_erp_v2.publishing.daily.repository import database_now, maintenance


def test_release_and_withdrawal(db_session, monkeypatch, tmp_path):
    db = db_session
    app = create_app(enabled=True)
    node = DeviceAgent(
        installation_id=uuid4(),
        display_name="TEST_updates",
        os="windows",
        agent_version="2.0.18",
    )
    db.add(node)
    db.flush()
    serial = "TESTupdate018"
    db.add(
        DeviceAgentObservation(
            agent_id=node.id,
            device_serial=serial,
            adb_state="device",
            present=True,
            remote_allowed=True,
            observed_at=database_now(db),
            epoch=1,
            seq=1,
        )
    )
    db.commit()
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[current_agent] = lambda: node
    client = TestClient(app)
    url = "/v2/device-agents/me/updates"
    import hashlib

    digest = hashlib.sha256(b"test").hexdigest()
    monkeypatch.setattr(updates, "STORE", tmp_path)
    (tmp_path / (digest + ".zip")).write_bytes(b"test")
    monkeypatch.setattr(
        updates, "package", lambda version: ({"sha256": digest}, {"body": "test"})
    )
    old = updates.latest(db)
    policy = updates.publish(
        db,
        updates.Rollout(
            requestId=str(uuid4()),
            generation=old.generation if old else 0,
            state="active",
            version="2.0.19",
        ),
        "TEST",
    )
    generation = policy["policy"].generation
    assert client.get(url).json()["generation"] == generation
    assert client.get(url + "/package", headers={"Range": "bytes=1-"}).content == b"est"
    body = {"requestId": str(uuid4()), "generation": generation, "version": "2.0.19"}
    assert client.post(url + "/prepare", json=body).json()["allowed"]
    assert maintenance(db, serial)
    for _ in range(2):
        assert client.post(url + "/events", json={**body, "stage": "已回退"}).is_success
    assert not maintenance(db, serial)
    assert (
        db.scalar(
            text(
                "SELECT count(*) FROM publishing.agent_update_events WHERE agent_id=:id"
            ),
            {"id": node.id},
        )
        == 1
    )
    updates.publish(
        db,
        updates.Rollout(
            requestId=str(uuid4()),
            generation=generation,
            state="withdrawn",
            version="2.0.19",
        ),
        "TEST",
    )
    assert client.get(url).json() == {}
    assert client.post(url + "/prepare", json=body).json()["withdrawn"]
    assert client.get(url + "/package").status_code == 404
