"""共享接口的 any-of 语义（方案 §4.4-3）。

一个接口被多页使用时，持有任一页面权限即放行；全部没有才 403。
"""

from __future__ import annotations

import asyncio

import pytest

from tts_erp_v2.access import (
    AccessEffect,
    AccessRequest,
    AuthMode,
    PageGateMode,
    Role,
    UserCredential,
    evaluate_access,
)
from tts_erp_v2.accounts.route_pages import MAPPED_RULES, RoutePageRule

pytestmark = [pytest.mark.layer_unit]

_SHARED = [rule for rule in MAPPED_RULES if len(rule.pages) > 1]


@pytest.fixture(autouse=True)
def _no_rate_limit():
    """拒绝路径会走限流桶；矩阵用例会连续拒绝，必须把上限抬高。"""

    from tts_erp_v2.middleware.rate_limit import reset_shared

    reset_shared(limit=100_000)
    yield
    reset_shared()


def _token_for(pages: tuple[str, ...], monkeypatch) -> str:
    """Register a synthetic session user; no DB needed for the page gate."""

    from tts_erp_v2.access import _access

    token = "TEST_token_" + ("_".join(sorted(pages)) or "none")
    credential = UserCredential(
        user_id=1,
        username="TEST_shared_user",
        display_name="TEST shared user",
        role=Role.ADMIN,  # tier 门恒过，隔离出页面门本身
        pages=frozenset(pages),
    )
    store = getattr(_access, "_TEST_SESSIONS", None)
    if store is None:
        store = {}
        monkeypatch.setattr(_access, "_TEST_SESSIONS", store, raising=False)
    store[token] = credential
    monkeypatch.setattr(
        _access,
        "authenticate_session_cookie",
        lambda value: store.get(value),
        raising=False,
    )
    return token


def _probe(rule: RoutePageRule) -> tuple[str, str]:
    method = "GET" if "GET" in rule.methods else min(rule.methods)
    path = rule.path + "1" if rule.path.endswith("/") else rule.path
    return method, path


def _decide(rule: RoutePageRule, pages: tuple[str, ...], monkeypatch):
    method, path = _probe(rule)
    token = _token_for(pages, monkeypatch)
    return asyncio.run(
        evaluate_access(
            AccessRequest(
                method=method,
                route_path=path,
                accepts_html=False,
                client_ip="127.0.0.1",
                session_cookie=token,
                query=dict(rule.query),
            ),
            mode=AuthMode.ENFORCE,
            page_gate=PageGateMode.ENFORCE,
        )
    )


def test_there_are_shared_rules_to_guard() -> None:
    assert _SHARED, "映射表里应当存在被多页共用的接口"


@pytest.mark.parametrize(
    "rule", _SHARED, ids=[f"{min(rule.methods)} {rule.path}" for rule in _SHARED]
)
def test_holding_any_single_listed_page_is_enough(rule: RoutePageRule, monkeypatch) -> None:
    for page in rule.pages:
        decision = _decide(rule, (page,), monkeypatch)
        assert decision.effect is AccessEffect.ALLOW, f"{rule.path} with only {page}"


@pytest.mark.parametrize(
    "rule", _SHARED, ids=[f"{min(rule.methods)} {rule.path}" for rule in _SHARED]
)
def test_holding_none_of_the_listed_pages_is_denied(
    rule: RoutePageRule, monkeypatch
) -> None:
    decision = _decide(rule, (), monkeypatch)
    assert decision.effect is AccessEffect.DENY
    assert decision.status == 403


def test_channel_accounts_accept_the_eight_page_any_of(monkeypatch) -> None:
    rule = next(
        item
        for item in MAPPED_RULES
        if item.path == "/v2/commerce/channel-accounts" and not item.query
    )
    assert len(rule.pages) == 8
    for page in ("page:dashboard", "page:shops", "page:daily-video-devices"):
        assert _decide(rule, (page,), monkeypatch).effect is AccessEffect.ALLOW
    assert _decide(rule, ("page:users",), monkeypatch).effect is AccessEffect.DENY


def test_device_control_accepts_both_daily_video_pages(monkeypatch) -> None:
    rule = next(
        item for item in MAPPED_RULES if item.path == "/v2/daily-video/device-control/"
    )
    assert set(rule.pages) == {"page:daily-video", "page:daily-video-devices"}
    for page in rule.pages:
        assert _decide(rule, (page,), monkeypatch).effect is AccessEffect.ALLOW
    assert _decide(rule, ("page:shops",), monkeypatch).effect is AccessEffect.DENY


def test_combined_intercept_pages_use_any_of(monkeypatch) -> None:
    configs = next(
        item for item in MAPPED_RULES if item.path == "/v2/intercept/configs"
    )
    assert set(configs.pages) == {"page:runtime-configs", "page:intercept-configs"}
    requests = next(
        item for item in MAPPED_RULES if item.path == "/v2/intercept/requests"
    )
    assert set(requests.pages) == {"page:intercept-stats", "page:intercept-requests"}
