import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tts_erp_v2.access._policy import required_role
from tts_erp_v2.access import Role
from tts_erp_v2.api.deps import get_session
from tts_erp_v2.api.v2 import daily_video as api

pytestmark = [pytest.mark.domain_api]


def client(db_session, *, role="readwrite", method="bearer"):
    app = FastAPI()
    @app.middleware("http")
    async def authenticated(request, call_next):
        request.scope.update(api_key_role=role, api_key_hash="TEST_key_hash", auth_method=method)
        return await call_next(request)
    app.include_router(api.router)
    app.dependency_overrides[get_session] = lambda: db_session
    return TestClient(app)


def test_role_matrix():
    assert required_role("GET", "/v2/daily-video/batches") == Role.READONLY
    assert required_role("POST", "/v2/daily-video/executor/claim") == Role.READWRITE
    assert required_role("POST", "/v2/daily-video/executor-grants") == Role.ADMIN


def test_cookie_commands_require_csrf_before_service(db_session, monkeypatch):
    monkeypatch.setattr(api.service, "claim_work", lambda *a: pytest.fail("unprotected command"))
    result = client(db_session, method="cookie").post("/v2/daily-video/executor/claim", json={})
    assert result.status_code == 403


def test_readonly_cannot_claim(db_session):
    assert client(db_session, role="readonly").post("/v2/daily-video/executor/claim", json={}).status_code == 403


def test_executor_grant_requires_admin(db_session):
    assert client(db_session).post("/v2/daily-video/executor-grants", json={}).status_code == 403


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
