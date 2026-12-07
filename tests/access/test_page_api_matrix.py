"""页面 × 角色矩阵（方案 §4.4-2）。

参数化数据直接由 route_pages 映射表生成（单一真相源，避免测试与实现漂移）。
断言落在授权层（evaluate_access 的 ALLOW / DENY+403），不依赖具体 handler 数据，
因此不需要为每条规则准备业务夹具。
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
from tts_erp_v2.accounts.pages import BUILTIN_ROLES
from tts_erp_v2.accounts.route_pages import MAPPED_RULES, RoutePageRule

pytestmark = [pytest.mark.layer_unit]

_IDS = [
    f"{min(rule.methods)} {rule.path}"
    + ("?" + "&".join(f"{k}={v}" for k, v in rule.query) if rule.query else "")
    for rule in MAPPED_RULES
]


@pytest.fixture(autouse=True)
def _no_rate_limit():
    from tts_erp_v2.middleware.rate_limit import reset_shared

    reset_shared(limit=100_000)
    yield
    reset_shared()


def _register(pages: tuple[str, ...], monkeypatch) -> str:
    from tts_erp_v2.access import _access

    token = "TEST_matrix_" + ("_".join(sorted(pages)) or "none")
    store = getattr(_access, "_TEST_SESSIONS", None)
    if store is None:
        store = {}
        monkeypatch.setattr(_access, "_TEST_SESSIONS", store, raising=False)
    store[token] = UserCredential(
        user_id=1,
        username="TEST_matrix_user",
        display_name="TEST matrix user",
        role=Role.ADMIN,  # tier 门恒过，只观察页面门
        pages=frozenset(pages),
    )
    monkeypatch.setattr(
        _access, "authenticate_session_cookie", lambda value: store.get(value), raising=False
    )
    return token


def _decide(rule: RoutePageRule, pages: tuple[str, ...], monkeypatch):
    method = "GET" if "GET" in rule.methods else min(rule.methods)
    path = rule.path + "1" if rule.path.endswith("/") else rule.path
    return asyncio.run(
        evaluate_access(
            AccessRequest(
                method=method,
                route_path=path,
                accepts_html=False,
                client_ip="127.0.0.1",
                session_cookie=_register(pages, monkeypatch),
                query=dict(rule.query),
            ),
            mode=AuthMode.ENFORCE,
            page_gate=PageGateMode.ENFORCE,
        )
    )


def _unrelated(rule: RoutePageRule) -> str:
    for candidate in ("page:users", "page:dashboard", "page:shops"):
        if candidate not in rule.pages:
            return candidate
    raise AssertionError("no unrelated page available")


@pytest.mark.parametrize("rule", MAPPED_RULES, ids=_IDS)
def test_credential_holding_every_listed_page_is_allowed(
    rule: RoutePageRule, monkeypatch
) -> None:
    assert _decide(rule, rule.pages, monkeypatch).effect is AccessEffect.ALLOW


@pytest.mark.parametrize("rule", MAPPED_RULES, ids=_IDS)
def test_credential_holding_only_an_unrelated_page_is_denied(
    rule: RoutePageRule, monkeypatch
) -> None:
    decision = _decide(rule, (_unrelated(rule),), monkeypatch)
    assert decision.effect is AccessEffect.DENY
    assert decision.status == 403
    assert decision.detail is not None and decision.detail.startswith("requires page:")


@pytest.mark.parametrize("rule", MAPPED_RULES, ids=_IDS)
def test_credential_without_any_page_is_denied(
    rule: RoutePageRule, monkeypatch
) -> None:
    decision = _decide(rule, (), monkeypatch)
    assert decision.effect is AccessEffect.DENY
    assert decision.status == 403


def _role_pages(role: str) -> tuple[str, ...]:
    return tuple(f"page:{page_id}" for page_id in BUILTIN_ROLES[role][1])


def _rule_for(path: str) -> RoutePageRule:
    """该路径的基础规则（不带 query 收窄）。

    角色对照针对「普通读取」：同一路径的 view/scope 变体由
    tests/access/test_page_api_query_rules.py 单独覆盖，这里不能误取。
    """
    return next(
        rule for rule in MAPPED_RULES if rule.path == path and not rule.query
    )


@pytest.mark.parametrize(
    "role,path,expected",
    [
        ("viewer", "/v2/commerce/channel-accounts", True),
        ("viewer", "/v2/users", False),
        ("viewer", "/v2/media/", False),
        ("operator", "/v2/media/", True),
        ("operator", "/v2/video-publish/", False),
        ("operator", "/v2/users", False),
        ("admin", "/v2/users", True),
        ("admin", "/v2/video-publish/", True),
    ],
)
def test_builtin_roles_reach_the_expected_data_rules(
    role: str, path: str, expected: bool, monkeypatch
) -> None:
    rule = _rule_for(path)
    decision = _decide(rule, _role_pages(role), monkeypatch)
    if expected:
        assert decision.effect is AccessEffect.ALLOW
    else:
        assert decision.effect is AccessEffect.DENY
        assert decision.status == 403
