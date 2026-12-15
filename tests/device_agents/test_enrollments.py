from __future__ import annotations

from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tts_erp_v2.access._policy import required_role
from tts_erp_v2.accounts.route_pages import required_pages
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import device_agents
from tts_erp_v2.db.models.device_agents import DeviceAgentEnrollment

URL = "/v2/device-agents/enrollments"
PAGE = "page:daily-video-devices"


def test_issue(db_session: Session) -> None:
    assert required_role("POST", URL) == "admin"
    assert required_pages("POST", URL) == (PAGE,)
    app = FastAPI()
    identity = {
        "api_key_role": "admin",
        "user_id": 42,
        "auth_method": "cookie",
        "user_pages": {PAGE},
    }

    @app.middleware("http")
    async def authenticated(request, call_next):
        request.scope.update(identity)
        return await call_next(request)

    app.include_router(device_agents.router)
    app.dependency_overrides[get_session] = lambda: db_session
    client = TestClient(app)
    shop = db_session.scalar(
        text(
            "INSERT INTO commerce.shops (platform,shop_id) VALUES ('miaoshou','TEST_agent_code') RETURNING id"
        )
    )
    body = {
        "requestId": str(uuid4()),
        "displayName": " TEST_WIN ",
        "shopPks": [shop, shop],
    }
    assert client.post(URL, json=body).status_code == 403
    client.headers["X-Requested-With"] = "tts-erp"
    for key, value in (
        ("api_key_role", "readwrite"),
        ("auth_method", "bearer"),
        ("user_pages", set()),
    ):
        old = identity[key]
        identity[key] = value
        assert client.post(URL, json=body).status_code == 403
        identity[key] = old
    for bad in ([], [True], [0], ["1"]):
        assert client.post(URL, json=body | {"shopPks": bad}).status_code == 422
    assert (
        client.post(
            URL, json=body | {"shopPks": [shop, 9223372036854775807]}
        ).status_code
        == 403
    )
    first = client.post(URL, json=body)
    assert first.status_code == 201, first.text
    issued = first.json()
    assert set(issued) == {"enrollmentId", "code", "expiresAt"}
    row = db_session.scalar(
        select(DeviceAgentEnrollment).where(
            DeviceAgentEnrollment.display_name == "TEST_WIN"
        )
    )
    assert row.shop_pks == [shop] and row.code_hash != issued["code"]
    replay = client.post(URL, json=body)
    assert replay.status_code == 409 and issued["code"] not in replay.text
    assert replay.json()["detail"] == {
        "code": "CODE_ALREADY_ISSUED",
        "enrollmentId": issued["enrollmentId"],
    }
    assert (
        client.post(URL, json=body | {"displayName": "TEST_other"}).json()["detail"][
            "code"
        ]
        == "IDEMPOTENCY_CONFLICT"
    )
    assert client.post(URL, json=body | {"requestId": str(uuid4())}).status_code == 201
    db_session.refresh(row)
    assert row.expires_at <= db_session.scalar(select(text("clock_timestamp()")))
