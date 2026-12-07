"""bootstrap 契约（方案 §4.4-6）。

/v2/frontend/bootstrap 在 P2 才上线。本文件现在只钉住 P1 已经预留的两条
policy 契约（tier 只读 + 无页面语义），真实响应契约留一条 skip 占位。
"""

from __future__ import annotations

import pytest

from tts_erp_v2.access import Role
from tts_erp_v2.access._policy import required_role
from tts_erp_v2.accounts.route_pages import classify, required_pages

pytestmark = [pytest.mark.layer_unit]


def test_bootstrap_is_reserved_as_readonly_in_the_tier_matrix() -> None:
    """P2 若不登记，readonly 用户会被「未知路径默认 READWRITE」挡成 403。"""

    assert required_role("GET", "/v2/frontend/bootstrap") is Role.READONLY


def test_bootstrap_has_no_page_semantics() -> None:
    assert required_pages("GET", "/v2/frontend/bootstrap", {}) == ()
    rule = classify("GET", "/v2/frontend/bootstrap", {})
    assert rule is not None
    assert rule.pages == ()


@pytest.mark.skip(reason="P2 上线 GET /v2/frontend/bootstrap 后启用（方案 §4.4-6）")
def test_bootstrap_contract_keys_navigation_and_cache_headers() -> None:
    """P2 实现后替换为真实断言：键集合、导航按权限过滤、未登录 401、
    Cache-Control: private, no-store。"""

    raise AssertionError("P2 实现后替换本占位")
