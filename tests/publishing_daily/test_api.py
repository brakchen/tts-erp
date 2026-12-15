from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.access import Role
from tts_erp_v2.access._policy import required_role
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import daily_video as api
from tts_erp_v2.db.models import ChannelAccount
from tts_erp_v2.db.models.publishing_daily import (
    DailyDeviceBinding,
    DailyExecutionSession,
)

pytestmark = [pytest.mark.domain_api]


def client(db_session, *, role="readwrite", method="bearer", key_hash="TEST_key_hash"):
    app = FastAPI()
    @app.middleware("http")
    async def authenticated(request, call_next):
        request.scope.update(api_key_role=role, api_key_hash=key_hash, auth_method=method)
        return await call_next(request)
    app.include_router(api.router)
    app.dependency_overrides[get_session] = lambda: db_session
    return TestClient(app)


def test_role_matrix():
    assert required_role("GET", "/v2/daily-video/batches") == Role.READONLY
    assert required_role("POST", "/v2/daily-video/executor/claim") == Role.READWRITE
    assert required_role("POST", "/v2/daily-video/executor-grants") == Role.READWRITE
    assert required_role("GET", "/v2/daily-video/executor-grants") == Role.READWRITE
    assert required_role("GET", "/v2/daily-video/controls") == Role.READWRITE
    assert required_role("POST", "/v2/daily-video/controls/pause") == Role.READWRITE
    assert required_role("POST", "/v2/daily-video/controls/resume") == Role.READWRITE


def test_cookie_commands_require_csrf_before_service(db_session, monkeypatch):
    monkeypatch.setattr(api.service, "claim_work", lambda *a: pytest.fail("unprotected command"))
    result = client(db_session, method="cookie").post("/v2/daily-video/executor/claim", json={})
    assert result.status_code == 403


def test_readonly_cannot_claim(db_session):
    assert client(db_session, role="readonly").post("/v2/daily-video/executor/claim", json={}).status_code == 403


@pytest.mark.parametrize("role", ["readonly", "readwrite", "admin"])
def test_executor_grant_requires_readwrite_before_payload_validation(
    db_session: Session, role: str,
) -> None:
    with client(db_session, role=role) as browser:
        result = browser.post("/v2/daily-video/executor-grants", json={})
    if role == "readonly":
        assert result.status_code == 403
        assert result.json()["detail"] == "requires readwrite"
    else:
        assert result.status_code == 422
        assert result.json()["detail"]["code"] == "INVALID_GRANT"


@pytest.mark.parametrize("role", ["readonly", "readwrite", "admin"])
@pytest.mark.parametrize("method,path,body,error", [
    ("GET", "/executor-grants", None, None),
    ("GET", "/controls", None, None),
    ("POST", "/controls/pause", {"scopeType": "TEST_invalid", "scopeKey": "TEST_scope"}, "INVALID_CONTROL_SCOPE"),
    ("POST", "/controls/resume", {}, "EXPECTED_VERSION_REQUIRED"),
])
def test_executor_grant_reads_and_controls_keep_role_and_payload_guards(
    db_session: Session, role: str, method: str, path: str,
    body: dict[str, str] | None, error: str | None,
) -> None:
    with client(db_session, role=role) as browser:
        result = browser.request(method, "/v2/daily-video" + path, json=body)
    if role == "readonly":
        assert result.status_code == 403
        assert result.json()["detail"] == "requires readwrite"
    elif error is None:
        assert result.status_code == 200
    else:
        assert result.status_code == 422
        assert result.json()["detail"]["code"] == error


@pytest.mark.parametrize("field,extra", [
    ("resources", "device:TESTOTHER"),
    ("operations", "publish_one"),
    ("shopPks", None),
])
def test_readwrite_executor_grant_keeps_requested_scope_boundaries(
    db_session: Session, field: str, extra: str | None,
) -> None:
    key_hash = "TEST_grant_" + uuid4().hex
    actor = "key:" + key_hash
    shop = ChannelAccount(
        platform="tiktok", shop_id="TEST_GRANT_" + uuid4().hex,
        account_name="TEST executor grant", region="VN",
    )
    db_session.add(shop)
    db_session.flush()
    for index, serial in enumerate(("TESTGRANTED", "TESTOTHER"), start=1):
        db_session.add(DailyDeviceBinding(
            device_serial=serial, shop_pk=shop.id, machine_index=index,
            machine_label=f"TEST machine {index}", enabled=True, version=1,
            created_by="TEST", updated_by="TEST",
        ))
    db_session.commit()
    scope = {"resources": ["device:TESTGRANTED"], "operations": ["precheck_device"], "shopPks": [shop.id]}
    registration = {
        **scope, "sessionToken": "TEST_token_" + uuid4().hex,
        "clientInstance": "TEST_client_" + uuid4().hex, "protocolVersion": "1",
    }
    with client(db_session, key_hash=key_hash) as browser:
        missing = browser.post("/v2/daily-video/executor/sessions", json={
            **registration, "requestId": str(uuid4()),
        })
        assert missing.status_code == 403
        assert missing.json()["detail"]["code"] == "EXECUTOR_GRANT_REQUIRED"
        granted = browser.post("/v2/daily-video/executor-grants", json={
            **scope, "requestId": str(uuid4()), "expectedVersion": 0, "actor": actor,
        })
        assert granted.status_code == 200, granted.text
        assert granted.json() == {"actor": actor, **scope, "enabled": True, "rowVersion": 1}

        denied = browser.post("/v2/daily-video/executor/sessions", json={
            **registration, field: [*scope[field], shop.id + 1 if extra is None else extra],
            "requestId": str(uuid4()),
        })
        assert denied.status_code == 403
        assert denied.json()["detail"]["code"] == "EXECUTOR_SCOPE_FORBIDDEN"
        assert list(db_session.scalars(select(DailyExecutionSession).where(
            DailyExecutionSession.actor == actor,
        ))) == []

        allowed = browser.post("/v2/daily-video/executor/sessions", json={
            **registration, "requestId": str(uuid4()),
        })
        assert allowed.status_code == 200
        assert {name: allowed.json()[name] for name in scope} == scope
        assert allowed.json()["executionSessionId"]


def test_invalid_body_never_reflects_session_secret(db_session):
    result = client(db_session).post("/v2/daily-video/executor/claim", json=["TEST_SECRET_SESSION_TOKEN"])
    assert result.status_code == 422
    assert "TEST_SECRET_SESSION_TOKEN" not in result.text


def test_get_action_secret_is_header_only(db_session, monkeypatch):
    seen = []
    monkeypatch.setattr(api.service, "get_action", lambda s, a, p: seen.append(p) or {"status": "queued"})
    result = client(db_session).get("/v2/daily-video/executor/actions/test?executionSessionId=TEST_session",
                                  headers={"X-Daily-Session-Token": "TEST_secret"})
    assert result.status_code == 200
    assert seen[0]["sessionToken"] == "TEST_secret"


def test_read_events_defaults_missing_cursor(db_session):
    result = api.service.read_events(db_session, "key:TEST_hash", {"cursor": None, "batchId": None, "limit": None})
    assert result["items"] == []
    assert result["nextCursor"] == "0"


def test_read_events_rejects_non_numeric_cursor(db_session):
    with pytest.raises(api.service.DailyError) as excinfo:
        api.service.read_events(db_session, "key:TEST_hash", {"cursor": "TEST_bad"})
    assert excinfo.value.code == "INVALID_CURSOR"


def test_coordinator_grant_is_admin_only(db_session):
    body = {"actor": "key:TEST_coordinator", "operations": ["coordinate_daily"], "resources": [],
            "shopPks": [97121], "expectedVersion": 0, "requestId": "TEST_grant_coord"}
    with client(db_session) as browser:
        assert browser.post("/v2/daily-video/executor-grants", json=body).status_code == 403
    with client(db_session, role="admin") as browser:
        assert browser.post("/v2/daily-video/executor-grants", json=body).status_code == 200
        assert browser.post("/v2/daily-video/executor-grants", json={**body, "actor": "key:TEST_key_hash"}).status_code == 403
