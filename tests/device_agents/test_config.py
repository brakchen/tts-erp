from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.db.models.config import RuntimeConfigItem, RuntimeConfigRevision
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import DeviceAgentCredential, DeviceAgentPolicy
from tts_erp_v2.device_agents.app import create_app
from tts_erp_v2.device_agents.routes import read_hosts
from tts_erp_v2.runtime_config.validation import DEVICE_SCHEMA

URL = "/v2/device-agents/me/config"


def test_projection_and_ack(db_session: Session):
    db = db_session
    app = create_app(enabled=True)
    app.dependency_overrides[get_session] = lambda: db
    key = "device.agent.v1.test_ack"
    payload = {"presenceSeconds": 15, "pollSeconds": 60, "remoteAllowed": False}
    item = RuntimeConfigItem(
        config_key=key,
        display_name="TEST_config",
        json_schema=DEVICE_SCHEMA,
        published_version=1,
    )
    db.add(item)
    db.flush()
    db.add(
        RuntimeConfigRevision(
            config_key=key, version=1, payload=payload, created_by="TEST"
        )
    )
    clients = []
    ids = []
    for i in range(3):
        token = secrets.token_urlsafe(32)
        node = DeviceAgent(
            installation_id=uuid4(),
            display_name="TEST_node",
            os="linux",
            agent_version="1",
        )
        db.add(node)
        db.flush()
        ids.append(node.id)
        db.add(
            DeviceAgentCredential(
                agent_id=node.id,
                token_hash=hashlib.sha256(
                    ("device-agent:v1:" + token).encode()
                ).hexdigest(),
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        if i < 2:
            db.add(
                DeviceAgentPolicy(
                    agent_id=node.id, source_key=key, assignment_version=1
                )
            )
        clients.append(TestClient(app, headers={"Authorization": "Bearer " + token}))
    db.commit()
    a, b, c = clients
    default = c.get(URL)
    assert default.status_code == 200
    assert default.json()["items"]["device.agent.v1"] == {
        "version": 1,
        "payload": {"presenceSeconds": 30, "pollSeconds": 60, "remoteAllowed": False},
    }
    assert c.get(URL).json() == default.json()
    assert db.get(DeviceAgentPolicy, ids[2]).assignment_version == 1
    first = a.get(URL)
    assert first.json() == {
        "items": {"device.agent.v1": {"version": 1, "payload": payload}}
    }
    assert first.headers["cache-control"] == "private, no-cache"
    headers = {"If-None-Match": first.headers["etag"]}
    cached = a.get(URL, headers=headers)
    assert cached.status_code == 304 and cached.content == b""
    assert b.get(URL, headers=headers).status_code == 200
    policy = db.get(DeviceAgentPolicy, ids[0])
    failed = {
        "requestId": str(uuid4()),
        "targetVersion": 1,
        "appliedVersion": 0,
        "result": "rejected",
        "reasonCode": "CACHE_WRITE_FAILED",
    }

    def send(body):
        return a.post(URL + "-acks", json=body)

    reply = send(failed)
    assert reply.status_code == 200 and send(failed).json() == reply.json()
    assert send(failed | {"reasonCode": "TEST_OTHER"}).status_code == 409
    db.refresh(policy)
    assert policy.applied_version == 0 and policy.last_result == "rejected"
    ok = {
        "requestId": str(uuid4()),
        "targetVersion": 1,
        "appliedVersion": 1,
        "result": "applied",
    }
    assert send(ok | {"appliedVersion": 0}).status_code == 422
    assert send(ok | {"targetVersion": 2, "appliedVersion": 2}).status_code == 409
    assert send(ok).status_code == 200
    assert send(failed | {"requestId": str(uuid4())}).status_code == 200
    db.refresh(policy)
    assert policy.applied_version == 1 and policy.last_result == "applied"
    item.published_version = 2
    db.add(
        RuntimeConfigRevision(
            config_key=key,
            version=2,
            payload=payload | {"presenceSeconds": 30},
            created_by="TEST",
        )
    )
    db.commit()
    assert a.get(URL, headers=headers).status_code == 200
    assert (
        send(
            ok | {"requestId": str(uuid4()), "targetVersion": 2, "appliedVersion": 2}
        ).status_code
        == 200
    )
    assert send(ok | {"requestId": str(uuid4())}).status_code == 200
    db.refresh(policy)
    assert policy.applied_version == 2
    details = read_hosts(db, 1, 0, ids[0])
    assert details["lastAppliedAt"] == policy.last_ack_at
    assert details["configState"] == "applied" and details["targetVersion"] == 2
    current = a.get(URL).headers["etag"]
    db.get(DeviceAgent, ids[0]).status = "revoked"
    db.commit()
    assert a.get(URL, headers={"If-None-Match": current}).status_code == 403
    item.retired_at = datetime.now(UTC)
    db.commit()
    assert b.get(URL, headers=headers).status_code == 404


def test_upgrade_assigns_only_missing_active_hosts(db_session: Session):
    import runpy
    from pathlib import Path

    from tts_erp_v2.db.models.device_routes import DeviceAgentRevision

    db = db_session
    nodes = [
        DeviceAgent(
            installation_id=uuid4(),
            display_name=f"TEST_default_{i}",
            os="windows",
            agent_version="TEST_old",
            status="revoked" if i == 3 else "active",
        )
        for i in range(4)
    ]
    db.add_all(nodes)
    db.flush()
    db.add(DeviceAgentPolicy(agent_id=nodes[1].id))
    db.add(
        DeviceAgentPolicy(
            agent_id=nodes[2].id,
            source_key="device.agent.v1.test_existing",
            assignment_version=4,
        )
    )
    db.flush()
    path = (
        Path(__file__).resolve().parents[2] / "alembic/versions/0130_agent_default.py"
    )
    backfill = runpy.run_path(str(path))["_backfill"]
    backfill(db.connection())
    backfill(db.connection())
    db.expire_all()
    for host in nodes[:2]:
        policy = db.get(DeviceAgentPolicy, host.id)
        assert policy.source_key == "device.agent.v1.auto_default"
        assert policy.assignment_version == policy.target_version == 1
        assert policy.is_available and policy.applied_version == 0
        assert (
            db.get(DeviceAgentRevision, (host.id, 1)).payload["remoteAllowed"] is False
        )
    preserved = db.get(DeviceAgentPolicy, nodes[2].id)
    assert preserved.source_key == "device.agent.v1.test_existing"
    assert preserved.assignment_version == 4
    assert db.get(DeviceAgentPolicy, nodes[3].id) is None
