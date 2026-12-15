"""query 变体的差异化页面门（方案 §4.4-4）。

原则 5 要求 query 敏感必须显式表达，否则按最宽路径放行。本文件钉住
view=management 与 scope=focused 两条已实现的 query 规则。
"""

from __future__ import annotations

import asyncio

import pytest

from tts_erp_v2.access import (
    AccessEffect,
    AccessRequest,
    Role,
    UserCredential,
    evaluate_access,
)
from tts_erp_v2.accounts.route_pages import MAPPED_RULES, classify

pytestmark = [pytest.mark.layer_unit]


@pytest.fixture(autouse=True)
def _no_rate_limit():
    from tts_erp_v2.middleware.rate_limit import reset_shared

    reset_shared(limit=100_000)
    yield
    reset_shared()


def _decide(path: str, query: dict[str, str], pages: tuple[str, ...], monkeypatch):
    from tts_erp_v2.access import _access

    token = "TEST_query_" + ("_".join(sorted(pages)) or "none")
    store = getattr(_access, "_TEST_SESSIONS", None)
    if store is None:
        store = {}
        monkeypatch.setattr(_access, "_TEST_SESSIONS", store, raising=False)
    store[token] = UserCredential(
        user_id=1,
        username="TEST_query_user",
        display_name="TEST query user",
        role=Role.ADMIN,
        pages=frozenset(pages),
    )
    monkeypatch.setattr(
        _access, "authenticate_session_cookie", lambda value: store.get(value), raising=False
    )
    return asyncio.run(
        evaluate_access(
            AccessRequest(
                method="GET",
                route_path=path,
                accepts_html=False,
                client_ip="127.0.0.1",
                session_cookie=token,
                query=query,
            ),
        )
    )


def test_management_view_narrows_channel_accounts_to_two_pages() -> None:
    rule = classify("GET", "/v2/commerce/channel-accounts", {"view": "management"})
    assert rule is not None
    assert set(rule.pages) == {"page:shops", "page:daily-video-devices"}


def test_plain_channel_accounts_keeps_the_seven_page_any_of() -> None:
    rule = classify("GET", "/v2/commerce/channel-accounts", {})
    assert rule is not None
    assert set(rule.pages) == {
        "page:dashboard", "page:bi-cockpit", "page:spu-roi", "page:focused-spus",
        "page:manual-costs", "page:shops", "page:daily-video-devices",
    }


def test_management_view_denies_a_dashboard_only_user(monkeypatch) -> None:
    decision = _decide(
        "/v2/commerce/channel-accounts",
        {"view": "management"},
        ("page:dashboard",),
        monkeypatch,
    )
    assert decision.effect is AccessEffect.DENY
    assert decision.status == 403


def test_management_view_allows_shops_and_devices(monkeypatch) -> None:
    for page in ("page:shops", "page:daily-video-devices"):
        decision = _decide(
            "/v2/commerce/channel-accounts", {"view": "management"}, (page,), monkeypatch
        )
        assert decision.effect is AccessEffect.ALLOW, page


def test_extra_query_params_do_not_defeat_the_query_rule() -> None:
    rule = classify(
        "GET",
        "/v2/commerce/channel-accounts",
        {"view": "management", "platform": "tiktok", "limit": "50"},
    )
    assert rule is not None
    assert set(rule.pages) == {"page:shops", "page:daily-video-devices"}


def test_unknown_view_value_falls_back_to_the_base_rule() -> None:
    rule = classify("GET", "/v2/commerce/channel-accounts", {"view": "other"})
    assert rule is not None
    base = classify("GET", "/v2/commerce/channel-accounts", {})
    assert base is not None and rule.pages == base.pages


def test_management_view_also_applies_to_the_detail_path() -> None:
    rule = classify("GET", "/v2/commerce/channel-accounts/41", {"view": "management"})
    assert rule is not None
    assert set(rule.pages) == {"page:shops", "page:daily-video-devices"}


def test_only_versioned_focus_allows_focus_role() -> None:
    from tts_erp_v2.accounts.pages import navigation_pages, page_capabilities

    for query in ({}, {"scope": "focused"}, {"scope": "all"}, {"report_version": "2"}):
        rule = classify("GET", "/v2/analytics/spu-roi", query)
        assert rule and set(rule.pages) == {"page:spu-roi"}
    rule = classify("GET", "/v2/analytics/spu-roi", {"scope": "focused", "report_version": "2"})
    assert rule and set(rule.pages) == {"page:spu-roi", "page:focused-spus"}
    allowed = frozenset({"page:focused-spus"})
    assert [page.page_id for page in navigation_pages(allowed)] == ["spu-roi"]
    assert page_capabilities(allowed)["spuFocus"]
    assert not page_capabilities(allowed)["spuStore"]


def test_only_two_query_rules_exist_today() -> None:
    """新增 query 规则必须同步补测试；本条钉住当前数量，防止静默漂移。"""

    with_query = [rule for rule in MAPPED_RULES if rule.query]
    assert {(rule.path, rule.query) for rule in with_query} == {
        ("/v2/commerce/channel-accounts", (("view", "management"),)),
        ("/v2/commerce/channel-accounts/", (("view", "management"),)),
        ("/v2/analytics/spu-roi", (("scope", "focused"), ("report_version", "2"))),
    }
