from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.api.v2 import device_agents
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import DeviceAgentRevision
from tts_erp_v2.device_agents.policy import materialize
from tts_erp_v2.runtime_config.validation import (
    DEVICE_DEFAULT_KEY,
    DEVICE_SCHEMA,
    ConfigValidationError,
    validate_runtime_mutation,
)

DEFAULT = {"presenceSeconds": 30, "pollSeconds": 60, "remoteAllowed": False}
ROOT = "/v2/config/runtime/items"


def test_reserved_contract():
    validate_runtime_mutation(DEVICE_DEFAULT_KEY, payload=DEFAULT)
    with pytest.raises(ConfigValidationError):
        validate_runtime_mutation(DEVICE_DEFAULT_KEY, payload=DEFAULT | {"remoteAllowed": True})
    validate_runtime_mutation("device.agent.v1.test_custom", payload=DEFAULT | {"remoteAllowed": True})
    for patch in (
        {"presenceSeconds": True},
        {"pollSeconds": 15},
        {"presenceSeconds": 31},
        {"remoteAllowed": 1},
        {"command": "TEST"},
    ):
        with pytest.raises(ConfigValidationError):
            validate_runtime_mutation("device.agent.v1", payload=DEFAULT | patch)
    for key in ("device.agent.v1.a.b", "device.agent.v1.", "device.agent.v1.a-b"):
        with pytest.raises(ConfigValidationError):
            validate_runtime_mutation(key, payload=DEFAULT)


def test_publish(api_client, readwrite_key, db_engine):
    agent_id = uuid4()
    with Session(db_engine) as db:
        db.add(
            DeviceAgent(
                id=agent_id,
                installation_id=uuid4(),
                display_name="TEST_policy",
                os="windows",
                agent_version="TEST_1",
            )
        )
        db.commit()
    admin = FastAPI()

    @admin.middleware("http")
    async def identity(request, call_next):
        request.scope.update(
            api_key_role="admin",
            user_id=7,
            auth_method="cookie",
            user_pages={"page:daily-video-devices"},
        )
        return await call_next(request)

    admin.include_router(device_agents.router)
    client = TestClient(admin, headers={"X-Requested-With": "tts-erp"})

    def assign(source, expected):
        return client.put(
            f"/v2/device-agents/{agent_id}/policy",
            json={
                "sourceKey": source,
                "requestId": str(uuid4()),
                "expectedAssignmentVersion": expected,
            },
        )

    def refresh(_):
        with Session(db_engine) as db, db.begin():
            node = db.get(DeviceAgent, agent_id, with_for_update=True)
            state = materialize(db, node)
            return state.target_version, state.is_available

    headers = {
        "Authorization": "Bearer " + readwrite_key,
        "X-Requested-With": "tts-erp",
    }

    assert api_client.post(
        f"{ROOT}/{DEVICE_DEFAULT_KEY}/retire", json={}, headers=headers
    ).status_code == 409

    def post(path, body):
        response = api_client.post(ROOT + path, json=body, headers=headers)
        assert response.status_code in (200, 201), response.text
        return response.json()

    keys = ["device.agent.v1.test_" + uuid4().hex[:12] for _ in range(2)]
    for key in keys:
        draft = post(
            "",
            {
                "configKey": key,
                "displayName": "TEST_agent",
                "jsonSchema": DEVICE_SCHEMA,
                "draftPayload": DEFAULT,
            },
        )
        assert not draft["publishedVersion"]
        assert assign(key, 0).status_code == 409
        post("/" + key + "/publish", {"expectedDraftVersion": draft["draftVersion"]})
    a, b = keys
    assert assign(a, 0).json() == {"assignmentVersion": 1, "targetVersion": 1}
    assert assign(a, 1).json()["targetVersion"] == 1
    assert assign(b, 1).json()["targetVersion"] == 2
    url = ROOT + "/" + b

    def version():
        return api_client.get(url, headers=headers).json()["draftVersion"]

    saved = api_client.put(
        url + "/draft",
        headers=headers,
        json={
            "expectedDraftVersion": version(),
            "payload": DEFAULT | {"presenceSeconds": 15},
        },
    )
    assert saved.status_code == 200
    assert refresh(0) == (2, True)
    post("/" + b + "/publish", {"expectedDraftVersion": version()})
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(refresh, range(2))) == [(3, True), (3, True)]
    post("/" + b + "/rollback", {"expectedDraftVersion": version(), "targetVersion": 1})
    assert refresh(0) == (4, True)
    post("/" + b + "/retire", {})
    assert refresh(0) == (4, False)
    post("/" + b + "/restore", {})
    assert refresh(0) == (5, True)
    with Session(db_engine) as db:
        rows = db.scalars(
            select(DeviceAgentRevision)
            .where(DeviceAgentRevision.agent_id == agent_id)
            .order_by(DeviceAgentRevision.version)
        ).all()
        assert [r.payload["presenceSeconds"] for r in rows] == [30, 30, 15, 30, 30]


def test_initial_draft(api_client, readwrite_key):
    sample = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "docs/video-publish/daily/device-agent-draft.json"
        ).read_text(encoding="utf-8")
    )
    assert sample["jsonSchema"] == DEVICE_SCHEMA and sample["draftPayload"] == DEFAULT
    response = api_client.post(
        ROOT,
        json=sample,
        headers={
            "Authorization": "Bearer " + readwrite_key,
            "X-Requested-With": "tts-erp",
        },
    )
    assert response.status_code == 201
    assert (
        response.json()["publishedVersion"] is None
        and response.json()["draftPayload"] == DEFAULT
    )
