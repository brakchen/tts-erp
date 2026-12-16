from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tts_erp_v2.api.v2 import browser_security
from tts_erp_v2.middleware.auth import AuthMiddleware

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


def test_csp_report_is_accepted_and_sanitized(caplog):
    app = FastAPI()
    app.include_router(browser_security.router)
    app.add_middleware(AuthMiddleware)
    client = TestClient(app)
    caplog.set_level(logging.INFO, logger="tts_erp_v2.browser_security")
    response = client.post(
        "/v2/browser-security/reports",
        json=[{
            "type": "csp-violation",
            "body": {
                "effective-directive": "script-src",
                "blocked-uri": "https://evil.example/payload.js?token=TEST_secret",
                "document-uri": "https://erp.example/v2/pages?session=TEST_secret",
            },
        }],
        headers={"Content-Type": "application/reports+json"},
    )
    assert response.status_code == 204
    assert "script-src" in caplog.text
    assert "TEST_secret" not in caplog.text
    assert "payload.js" in caplog.text


def test_legacy_csp_report_and_oversize_body():
    app = FastAPI()
    app.include_router(browser_security.router)
    client = TestClient(app)
    response = client.post(
        "/v2/browser-security/reports",
        json={"csp-report": {"effective-directive": "img-src", "blocked-uri": "https://evil.example/x"}},
        headers={"Content-Type": "application/csp-report"},
    )
    assert response.status_code == 204
    malformed = client.post(
        "/v2/browser-security/reports",
        json={"csp-report": {"effective-directive": "script-src", "blocked-uri": "https://evil.example:badport/x"}},
        headers={"Content-Type": "application/csp-report"},
    )
    assert malformed.status_code == 204
    response = client.post(
        "/v2/browser-security/reports",
        content=b"x" * 16_385,
        headers={"Content-Type": "application/reports+json"},
    )
    assert response.status_code == 413
