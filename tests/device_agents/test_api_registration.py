from __future__ import annotations

import secrets
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import device_agents
from tts_erp_v2.db.models.device_agents import DeviceAgentEnrollment, DeviceAgentShop
from tts_erp_v2.db.models.device_routes import DeviceAgentCredential, DeviceAgentPolicy
from tts_erp_v2.db.models.security import ApiKey


@pytest.mark.parametrize("role", ["readwrite", "admin"])
def test_token_registration(db_session, role):
    db = db_session
    key = secrets.token_hex(32)
    db.add(ApiKey(key_hash=key, key_prefix="TEST", role=role, status="active"))
    shop = db.scalar(
        text(
            "INSERT INTO commerce.shops (platform,shop_id) VALUES ('miaoshou','TEST_reg208') RETURNING id"
        )
    )
    db.flush()
    app = FastAPI()
    auth = {"auth_method": "cookie", "api_key_role": "admin", "api_key_hash": key}

    @app.middleware("http")
    async def auth_lab(request, call_next):
        request.scope.update(auth)
        return await call_next(request)

    app.include_router(device_agents.registration)
    app.dependency_overrides[get_session] = lambda: db
    client = TestClient(app)
    url = "/v2/device-agents/register"
    body = {
        "requestId": str(uuid4()),
        "installationId": str(uuid4()),
        "displayName": "TEST_PC",
        "shopPks": [shop],
        "os": "windows",
        "agentVersion": "2.0.10",
        "tokenHash": secrets.token_hex(32),
    }
    assert client.post(url, json=body).status_code == 403
    auth.update(auth_method="bearer", api_key_role="readonly")
    assert client.get(url + "/shops").status_code == 403
    assert client.post(url, json=body).status_code == 403
    auth.update(api_key_role=role, api_key_scopes=("seller:other",))
    # A cached grant cannot override a database downgrade or revocation.
    stored_key = db.scalar(select(ApiKey).where(ApiKey.key_hash == key))
    stored_key.role = "readonly"
    db.flush()
    assert client.get(url + "/shops").status_code == 403
    stored_key.role = role
    stored_key.status = "disabled"
    db.flush()
    assert client.post(url, json=body).json()["detail"]["code"] == "READWRITE_TOKEN_REQUIRED"
    stored_key.status = "active"
    db.flush()
    assert client.post(url, json=body).status_code == 403
    auth.update(api_key_scopes=("seller:TEST_reg208",))
    assert [s["id"] for s in client.get(url + "/shops").json()["items"]] == [shop]
    assert client.post(url, json=body | {"shopPks": []}).status_code == 422
    response = client.post(url, json=body)
    assert response.status_code == 201
    policy = db.get(DeviceAgentPolicy, UUID(response.json()["agentId"]))
    assert policy.source_key == "device.agent.v1.auto_control"
    assert policy.is_available and policy.target_version == policy.assignment_version == 1
    assert policy.applied_version == 0
    assert client.post(url, json=body).json() == response.json()
    assert client.post(url, json=body | {"displayName": "TEST_NEW"}).status_code == 409
    assert not db.scalar(
        select(DeviceAgentEnrollment).where(
            DeviceAgentEnrollment.display_name == "TEST_PC"
        )
    )
    cred = db.scalar(
        select(DeviceAgentCredential).where(
            DeviceAgentCredential.token_hash == body["tokenHash"]
        )
    )
    assert db.get(DeviceAgentShop, (cred.agent_id, shop))
    # Older clients may only narrow the token's grant. New clients omit shopPks.
    second = db.scalar(
        text(
            "INSERT INTO commerce.shops (platform,shop_id) VALUES ('miaoshou','TEST_reg212') RETURNING id"
        )
    )
    auto = dict(
        body,
        requestId=str(uuid4()),
        installationId=str(uuid4()),
        tokenHash=secrets.token_hex(32),
    )
    del auto["shopPks"]
    auth.update(api_key_scopes=("seller:other",))
    standalone = dict(
        auto,
        requestId=str(uuid4()),
        installationId=str(uuid4()),
        tokenHash=secrets.token_hex(32),
    )
    phone_host = client.post(url, json=standalone)
    assert phone_host.status_code == 201
    assert client.post(url, json=standalone).json() == phone_host.json()
    assert not db.scalar(
        select(DeviceAgentShop.shop_pk).where(
            DeviceAgentShop.agent_id == UUID(phone_host.json()["agentId"])
        )
    )
    auth.update(api_key_scopes=("seller:TEST_reg208",))
    assert client.post(url, json=auto | {"shopPks": [second]}).status_code == 403
    auth.update(api_key_scopes=("seller:TEST_reg208", "seller:TEST_reg212"))
    registered = client.post(url, json=auto)
    assert registered.status_code == 201
    assert client.post(url, json=auto).json() == registered.json()
    assert set(
        db.scalars(
            select(DeviceAgentShop.shop_pk).where(
                DeviceAgentShop.agent_id == UUID(registered.json()["agentId"])
            )
        )
    ) == {shop, second}
    auth.update(api_key_scopes=("seller:TEST_reg208",))
    assert client.post(url, json=auto).status_code == 403
    cred.revoked_at = cred.expires_at
    db.flush()
    assert client.post(url, json=body).status_code == 409
