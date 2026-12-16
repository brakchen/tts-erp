from __future__ import annotations

import hashlib
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Annotated, Any
from uuid import uuid4

from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import text

from tts_erp_v2.device_agents.app import create_app
from tts_erp_v2.device_agents.auth import current_agent

URL = "/v2/device-agents/enroll"


def test_pair_race(db_engine):
    code = secrets.token_urlsafe(24)
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(("device-agent:v1:" + token).encode()).hexdigest()
    code_hash = hashlib.sha256(("device-enrollment:v1:" + code).encode()).hexdigest()
    with db_engine.begin() as conn:
        shop = conn.scalar(
            text(
                "INSERT INTO commerce.shops (platform,shop_id) VALUES ('miaoshou',:shop) RETURNING id"
            ),
            {"shop": "TEST_" + uuid4().hex},
        )
        conn.execute(
            text("""INSERT INTO publishing.device_agent_enrollments
        (request_id,code_hash,display_name,shop_pks,created_by,expires_at)
        VALUES (:request,:digest,'TEST_host',jsonb_build_array(CAST(:shop AS bigint)),'TEST_admin',now()+interval '10 minutes')"""),
            {"request": uuid4(), "digest": code_hash, "shop": shop},
        )
    app = create_app(enabled=True)

    @app.get("/v2/device-agents/me/test")
    def probe(agent: Annotated[Any, Depends(current_agent)]):
        return str(agent.id)

    client = TestClient(app)
    bodies = [
        {
            "requestId": str(uuid4()),
            "installationId": str(uuid4()),
            "code": code,
            "os": "windows",
            "agentVersion": "2.0.0",
            "tokenHash": digest,
        }
        for _ in range(2)
    ]
    barrier = Barrier(2)

    def send(body):
        barrier.wait(timeout=5)
        return client.post(URL, json=body)

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(send, bodies))
    assert sorted(r.status_code for r in responses) == [201, 401]
    i = next(i for i, r in enumerate(responses) if r.status_code == 201)
    result = responses[i].json()
    assert set(result) == {"agentId", "displayName", "credentialExpiresAt"}
    body = bodies[i]
    assert client.post(URL, json=body).json() == result
    assert client.post(URL, json=body | {"tokenHash": "1" * 64}).status_code == 401
    for key in ("ttserp_readwrite_test_rw_only", digest, token + "1"):
        assert (
            client.get(
                "/v2/device-agents/me/test", headers={"Authorization": "Bearer " + key}
            ).status_code
            == 401
        )
    headers = {"Authorization": "Bearer " + token}
    assert (
        client.get("/v2/device-agents/me/test", headers=headers).json()
        == result["agentId"]
    )

    with db_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE publishing.device_agent_enrollments SET expires_at=now() WHERE code_hash=:digest"
            ),
            {"digest": code_hash},
        )
    assert client.post(URL, json=body).status_code == 401
    for _ in range(6):
        denied = client.post(URL, json=body)
    assert denied.status_code == 429 and denied.headers["Retry-After"]
    assert code not in denied.text
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM publishing.device_agent_shops WHERE shop_pk=:shop AND agent_id=:agent"
            ),
            {"shop": shop, "agent": result["agentId"]},
        )


def test_entry_limits():
    assert TestClient(create_app(enabled=False)).post(URL, json={}).status_code == 404
    client = TestClient(create_app(enabled=True))
    assert client.get("/v2/daily-video/device-bindings").status_code == 404
    assert client.post(URL, content=b"x" * 262145).status_code == 413
    for _ in range(31):
        reply = client.post(URL, json={"code": "TEST_secret"})
        assert "TEST_secret" not in reply.text
        if reply.status_code == 429:
            break
        assert reply.status_code == 422
    assert reply.status_code == 429 and int(reply.headers["Retry-After"]) > 0


def test_no_ambient_credentials():
    client = TestClient(create_app(enabled=True))
    for url, headers in (
        (URL + "?token=TEST_private", {}),
        (URL, {"Cookie": "session=TEST_private"}),
    ):
        reply = client.post(url, headers=headers, json={})
        assert reply.status_code == 401
        assert (
            reply.headers["x-request-id"]
            and reply.headers["cache-control"] == "no-store"
        )
        assert "TEST_private" not in reply.text
