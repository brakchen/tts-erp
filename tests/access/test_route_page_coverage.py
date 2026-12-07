"""路由覆盖测试（方案 §4.4-1）：每个 /v2 路由必须映射或显式豁免。

这是防「未来新增接口漏门」的唯一硬护栏。未映射的 /v2/* 接口在运行时**不会**
被拒绝（方案 §4.2 原则 7），所以缺口只能靠这条测试在 CI 阻断。
"""

from __future__ import annotations

import pytest

from tts_erp_v2.accounts.pages import PAGES, required_page_permissions
from tts_erp_v2.accounts.route_pages import (
    EXEMPT_RULES,
    MAPPED_RULES,
    classify,
    page_requirement,
)

pytestmark = [pytest.mark.layer_integration]


def _sample(path: str) -> str:
    """Route template -> concrete path ('{spu_pk:int}' -> '1')."""

    return "/".join(
        "1" if segment.startswith("{") and segment.endswith("}") else segment
        for segment in path.split("/")
    )


@pytest.fixture(scope="module")
def v2_routes() -> list[dict]:
    from tts_erp_v2.app import _walk_v2_routes, build_app

    rows: list[dict] = []
    for row in _walk_v2_routes(build_app().routes):
        if row["path"].startswith("/v2/"):
            rows.append(row)
    return rows


def test_every_v2_route_is_mapped_or_explicitly_exempt(v2_routes) -> None:
    gaps: list[str] = []
    for row in v2_routes:
        sample = _sample(row["path"])
        for method in row["methods"]:
            if classify(method, sample, {}) is not None:
                continue
            if page_requirement(method, sample, {}) is not None:
                continue
            gaps.append(f"{method} {row['path']}")
    assert not gaps, (
        "以下 /v2 路由既没有 route_pages 规则也没有 legacy 页面门，"
        "请在 tts_erp_v2/accounts/route_pages.py 补映射或补显式豁免:\n"
        + "\n".join(sorted(gaps))
    )


def test_no_exemption_shadows_a_legacy_page_gate() -> None:
    """豁免规则不得覆盖 P1 之前已经生效的页面门（否则等于静默放宽）。"""

    offenders: list[str] = []
    for rule in EXEMPT_RULES:
        probes = [rule.path.rstrip("/") or "/"]
        if rule.path.endswith("/"):
            probes.append(rule.path + "1")
        for probe in probes:
            legacy = required_page_permissions(probe)
            if legacy:
                offenders.append(f"{rule.path} -> {probe} (legacy={legacy})")
    assert not offenders, "\n".join(offenders)


def test_every_registered_page_has_at_least_one_data_rule() -> None:
    """页面权限点必须在数据接口上有落点，否则页面退役后该权限点形同虚设。"""

    covered = {code for rule in MAPPED_RULES for code in rule.pages}
    missing = {page.permission_code for page in PAGES} - covered
    assert not missing, f"以下页面权限点没有任何数据接口规则: {sorted(missing)}"


def test_legacy_page_routes_still_resolve_through_the_old_gate() -> None:
    """双轨期 /v2/pages/<id> 仍由 accounts.pages 处理，P4 之前不得改动。"""

    assert page_requirement("GET", "/v2/pages/dashboard", {}) is not None
    assert page_requirement("GET", "/v2/pages/dashboard", {}).source == "legacy"
    assert page_requirement("GET", "/v2/pages/runtime-configs", {}).pages == (
        "page:runtime-configs",
        "page:intercept-configs",
    )
