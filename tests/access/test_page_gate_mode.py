"""Page permissions are enforced even if retired environment flags remain."""

from __future__ import annotations

import asyncio
import contextlib
import io

import pytest

from tts_erp_v2.access import (
    AccessDecision,
    AccessEffect,
    AccessRequest,
    Role,
    UserCredential,
    evaluate_access,
)

pytestmark = [pytest.mark.layer_unit]


@pytest.fixture(autouse=True)
def _no_rate_limit():
    from tts_erp_v2.middleware.rate_limit import reset_shared

    reset_shared(limit=100_000)
    yield
    reset_shared()


def _decide(
    path: str, pages: tuple[str, ...], monkeypatch
) -> tuple[AccessDecision, str]:
    from tts_erp_v2.access import _access

    credential = UserCredential(
        user_id=1,
        username="TEST_page_gate_mode",
        display_name="TEST page gate mode",
        role=Role.ADMIN,
        pages=frozenset(pages),
    )
    monkeypatch.setattr(
        _access, "authenticate_session_cookie", lambda value: credential, raising=False
    )
    buffer = io.StringIO()
    with contextlib.redirect_stderr(buffer):
        decision = asyncio.run(
            evaluate_access(
                AccessRequest(
                    method="GET",
                    route_path=path,
                    accepts_html=False,
                    client_ip="127.0.0.1",
                    session_cookie="TEST_page_gate_mode_token",
                    query={},
                ),
            )
        )
    return decision, buffer.getvalue()


@pytest.mark.parametrize("value", [None, "off", "shadow", "enforce", "bogus"])
@pytest.mark.parametrize("path", ["/v2/reporting/coverage", "/v2/users"])
def test_page_permissions_are_always_enforced(monkeypatch, value, path) -> None:
    if value is None:
        monkeypatch.delenv("TTS_ERP_PAGE_GATE_MODE", raising=False)
    else:
        monkeypatch.setenv("TTS_ERP_PAGE_GATE_MODE", value)
    decision, log = _decide(path, ("page:shops",), monkeypatch)
    assert decision.effect is AccessEffect.DENY
    assert decision.status == 403
    assert "page_gate_shadow" not in log


def test_page_permission_allows_the_matching_user(monkeypatch) -> None:
    decision, _ = _decide("/v2/reporting/coverage", ("page:bi-cockpit",), monkeypatch)
    assert decision.effect is AccessEffect.ALLOW
