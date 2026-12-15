from __future__ import annotations

import hashlib
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tts_erp_v2.api.v2 import device_agents
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import DeviceAgentCredential, DeviceAgentEvent
from tts_erp_v2.device_agents.app import create_app

ROOT = "/v2/device-agents"
BOOT = ROOT + "/me/boots"
ROTATE = ROOT + "/me/credentials/rotate"


def digest(token: str) -> str:
    return hashlib.sha256(("device-agent:v1:" + token).encode()).hexdigest()


def test_lifecycle(db_engine):
    agent_id, install = uuid4(), uuid4()
    token = secrets.token_urlsafe(32)
    with Session(db_engine) as db:
        db.add(
            DeviceAgent(
                id=agent_id,
                installation_id=install,
                os="linux",
                display_name="TEST_boot",
                agent_version="1",
            )
        )
        db.flush()
        db.add(
            DeviceAgentCredential(
                agent_id=agent_id,
                token_hash=digest(token),
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        db.commit()
    client = TestClient(
        create_app(enabled=True), headers={"Authorization": "Bearer " + token}
    )
    bodies = [
        {"requestId": str(uuid4()), "installationId": str(install)} for _ in range(2)
    ]
    with ThreadPoolExecutor(2) as pool:
        replies = list(
            pool.map(lambda body: client.post(BOOT, json=body).json(), bodies)
        )
    assert sorted(r["epoch"] for r in replies) == [1, 2]
    for body, reply in zip(bodies, replies, strict=True):
        assert client.post(BOOT, json=body).json() == reply
    assert (
        client.post(BOOT, json=bodies[0] | {"installationId": str(uuid4())}).status_code
        == 409
    )
    new = secrets.token_urlsafe(32)
    rotate = {"requestId": str(uuid4()), "newTokenHash": digest(new)}
    reply = client.post(ROTATE, json=rotate)
    assert reply.status_code == 200
    assert client.post(BOOT, json=bodies[0]).status_code == 401
    client.headers["Authorization"] = "Bearer " + new
    assert client.post(ROTATE, json=rotate).json() == reply.json()
    assert (
        client.post(
            ROTATE, json={"requestId": str(uuid4()), "newTokenHash": digest(token)}
        ).status_code
        == 409
    )
    assert (
        client.post(
            BOOT, json={"requestId": str(uuid4()), "installationId": str(install)}
        ).json()["epoch"]
        == 3
    )
    admin = FastAPI()

    @admin.middleware("http")
    async def identity(request, call_next):
        request.scope.update(
            api_key_role="admin",
            user_id=8,
            auth_method="cookie",
            user_pages={"page:daily-video-devices"},
        )
        return await call_next(request)

    admin.include_router(device_agents.router)
    erp = TestClient(admin, headers={"X-Requested-With": "tts-erp"})
    for _ in range(2):
        result = erp.post(
            f"{ROOT}/{agent_id}/revoke",
            json={"requestId": str(uuid4()), "reason": "TEST_REVOKE"},
        )
        assert result.json() == {"agentId": str(agent_id), "status": "revoked"}
    assert (
        client.post(BOOT, json=bodies[0], headers={"If-None-Match": '"1"'}).status_code
        == 403
    )
    with Session(db_engine) as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(DeviceAgentEvent)
                .where(
                    DeviceAgentEvent.target == str(agent_id),
                    DeviceAgentEvent.event_type == "revoked",
                )
            )
            == 1
        )


def test_expired_credential(db_engine):
    token = secrets.token_urlsafe(32)
    install = uuid4()
    with Session(db_engine) as db:
        node = DeviceAgent(
            installation_id=install,
            display_name="TEST_expired",
            agent_version="1",
            os="windows",
        )
        db.add(node)
        db.flush()
        db.add(
            DeviceAgentCredential(
                agent_id=node.id,
                token_hash=digest(token),
                expires_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
        db.commit()
    response = TestClient(create_app(enabled=True)).post(
        BOOT,
        json={"requestId": str(uuid4()), "installationId": str(install)},
        headers={"Authorization": "Bearer " + token},
    )
    assert response.status_code == 401
