"""页面门开关的默认值与回退语义（2026-12-07 决策：默认 enforce）。

生产默认必须是 enforce：P1 新增的页面门立即生效，不再有影子观察期。
TTS_ERP_PAGE_GATE_MODE=shadow 保留为紧急回退开关——新增门放行但写
page_gate_shadow / would_deny 日志；非法值 fail-closed 为 enforce。

注意：tests/conftest.py 为既有套件把该变量钉成 shadow，所以这里必须先
delenv 才能验证生产默认值。
"""

from __future__ import annotations

import asyncio
import contextlib
import io

import pytest

from tts_erp_v2.access import (
    AccessDecision,
    AccessEffect,
    AccessRequest,
    AuthMode,
    PageGateMode,
    Role,
    UserCredential,
    evaluate_access,
    page_gate_mode,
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
                mode=AuthMode.ENFORCE,
            )
        )
    return decision, buffer.getvalue()


def test_production_default_is_enforce(monkeypatch) -> None:
    monkeypatch.delenv("TTS_ERP_PAGE_GATE_MODE", raising=False)
    assert page_gate_mode() is PageGateMode.ENFORCE


def test_explicit_enforce_is_accepted(monkeypatch) -> None:
    monkeypatch.setenv("TTS_ERP_PAGE_GATE_MODE", "enforce")
    assert page_gate_mode() is PageGateMode.ENFORCE


def test_shadow_is_still_available_as_the_rollback_switch(monkeypatch) -> None:
    monkeypatch.setenv("TTS_ERP_PAGE_GATE_MODE", "shadow")
    assert page_gate_mode() is PageGateMode.SHADOW


def test_invalid_value_fails_closed_to_enforce(monkeypatch) -> None:
    monkeypatch.setenv("TTS_ERP_PAGE_GATE_MODE", "bogus")
    buffer = io.StringIO()
    with contextlib.redirect_stderr(buffer):
        mode = page_gate_mode()
    assert mode is PageGateMode.ENFORCE
    assert "failing closed" in buffer.getvalue()


def test_default_denies_a_new_gate_without_shadow_logging(monkeypatch) -> None:
    monkeypatch.delenv("TTS_ERP_PAGE_GATE_MODE", raising=False)
    decision, log = _decide("/v2/reporting/coverage", ("page:users",), monkeypatch)
    assert decision.effect is AccessEffect.DENY
    assert decision.status == 403
    assert "page_gate_shadow" not in log


def test_shadow_rollback_allows_and_logs(monkeypatch) -> None:
    monkeypatch.setenv("TTS_ERP_PAGE_GATE_MODE", "shadow")
    decision, log = _decide("/v2/reporting/coverage", ("page:users",), monkeypatch)
    assert decision.effect is AccessEffect.ALLOW
    assert "page_gate_shadow" in log
    assert "would_deny" in log


def test_legacy_parity_gate_stays_enforced_even_in_shadow(monkeypatch) -> None:
    monkeypatch.setenv("TTS_ERP_PAGE_GATE_MODE", "shadow")
    decision, log = _decide("/v2/users", ("page:dashboard",), monkeypatch)
    assert decision.effect is AccessEffect.DENY
    assert decision.status == 403
    assert "page_gate_shadow" not in log
