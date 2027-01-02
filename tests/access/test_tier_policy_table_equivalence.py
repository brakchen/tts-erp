"""tier 门规则表等价性护栏：规则表实现必须逐条等于冻结的旧 if 链。

``_frozen_required_role`` 是 refactor/tier-policy-rule-table 之前
``tts_erp_v2/access/_policy.py::required_role`` 的完整 if 链副本，
**冻结快照，勿改**：它是指纹，不是待维护的第二份实现。

本文件只证明「重构前后对同一 (method, path) 判定完全一致」，不新增业务
期望；要改档位请改 ``tests/access/test_policy.py`` 里的显式断言。
"""

from __future__ import annotations

from collections.abc import Iterable

import pytest

from tts_erp_v2.access._policy import required_role
from tts_erp_v2.access._types import Role
from tts_erp_v2.accounts.route_pages import RULES as PAGE_RULES

pytestmark = [pytest.mark.layer_integration]

# ── 冻结快照（重构前的 if 链原文，勿改）─────────────────────────────────

_FROZEN_EXEMPT_PATHS = {
    "/healthz",
    "/endpoints",
    "/openapi.json",
    "/docs",
    "/redoc",
    "/docs/oauth2-redirect",
    "/v2/auth/login",
    "/v2/auth/logout",
    "/v2/auth/me",
    "/v2/browser-security/reports",
    "/v2/oauth/tiktok/callback",
    "/static/",
}

_FROZEN_READONLY_PREFIXES = (
    "/v2/commerce/",
    "/v2/reporting/",
    "/v2/fx/",
    "/v2/sync/",
    "/v2/pages/",
    "/v2/bi/",
    "/v2/spu-images/",
    "/v2/config/",
    "/v2/tiktok-shop/",
    "/v2/intercept/configs",
    "/v2/intercept/requests",
)

_FROZEN_READWRITE_EXACT = {
    "/v2/reporting/purchase-prices",
    "/v2/reporting/purchase-prices/import",
    "/v2/reporting/purchase-prices/import/preview",
    "/v2/reporting/purchase-prices/import/confirm",
    "/v2/reporting/manual-costs",
    "/v2/reporting/manual-costs/import",
    "/v2/reporting/manual-costs/import/preview",
    "/v2/reporting/manual-costs/import/confirm",
    "/v2/video-search/drive-link",
}

_FROZEN_READWRITE_PREFIXES = (
    "/v2/plugin/shops/",
    "/v2/intercept/configs",
    "/v2/intercept/sync",
)

_FROZEN_READONLY_EXACT = {
    "/v2/llm-context",
    "/v2/spu-images",
    "/v2/analytics/spu-roi",
    "/v2/intercept/config",
    "/v2/intercept/requests/stats",
    "/v2/oauth/tiktok/onboard",
    "/v2/oauth/tiktok/authorize",
    "/v2/video-search/seed",
    "/v2/video-search/thumbnail",
    "/v2/video-search/rank",
    "/v2/video-search/upload",
    "/v2/frontend/bootstrap",
    "/v2/auth/change-password",
}


def _frozen_required_role(method: str, route_path: str) -> Role | None:
    """冻结快照（勿改）：重构前 required_role 的逐字副本。"""

    normalized_method = method.upper()
    path = route_path.split("?", 1)[0]
    if path.rstrip("/") == "/v2/pages/github-download" or path.startswith(("/v2/github-downloads/", "/v2/github-git/")):
        return Role.ADMIN
    # Streamable HTTP uses POST even for discovery and read-only tool calls.
    if path == "/mcp" and normalized_method in {"POST", "GET", "HEAD"}:
        return Role.READONLY
    if normalized_method == "GET" and (path == "/v2/alibaba/refunds" or path.startswith("/v2/alibaba/refunds/")):
        return Role.READONLY
    if path in _FROZEN_EXEMPT_PATHS or path.startswith("/static/"):
        return None
    if path.startswith("/v2/db/"):
        if normalized_method in {"GET", "HEAD", "OPTIONS"}:
            return Role.READONLY
        return Role.READWRITE
    if path.startswith(("/v2/analytics/sync", "/v2/order-sync", "/v2/alibaba-sync")):
        return Role.READWRITE
    if path.rstrip("/") == "/v2/buy-assistant/suppliers":
        if normalized_method in {"GET", "HEAD", "OPTIONS"}:
            return Role.READONLY
        return Role.READWRITE
    # 售后管理页数据 API：查询只读；"已处理"人工标注为写操作（页面权限
    # 由 route_pages 的 page:after-sales 门约束）。
    if path.startswith("/v2/video-qc/nodes/"):
        return Role.ADMIN
    if path.startswith("/v2/video-qc/"):
        return Role.READONLY if normalized_method in {"GET", "HEAD", "OPTIONS"} else Role.READWRITE
    if path.startswith("/v2/after-sales/"):
        if normalized_method in {"GET", "HEAD", "OPTIONS"}:
            return Role.READONLY
        return Role.READWRITE
    if path == "/v2/pages/runtime-configs":
        return Role.READWRITE
    if path == "/v2/config/runtime" or path.startswith("/v2/config/runtime/"):
        return Role.READWRITE
    if (
        normalized_method == "POST"
        and path.startswith("/v2/admin/sync-jobs/")
        and "/runs/" in path
        and path.endswith(("/review", "/resolve", "/replay"))
    ):
        return Role.ADMIN
    if path.startswith("/v2/admin/shops/"):
        return Role.READWRITE
    if (
        normalized_method == "POST"
        and path.startswith("/v2/admin/sync-jobs/")
        and path.endswith("/trigger")
    ):
        return Role.READWRITE
    if normalized_method == "PATCH" and path.startswith("/v2/reporting/focused-spus/"):
        return Role.READWRITE
    if path.startswith("/miaoshou/callback"):
        return None
    if (normalized_method, path) in {
        ("POST", "/v2/device-agents/register"),
        ("GET", "/v2/device-agents/register/shops"),
    }:
        return Role.READWRITE
    if path == "/v2/device-agents" or path.startswith("/v2/device-agents/"):
        return Role.ADMIN
    if path.startswith("/v2/daily-video/"):
        if path.startswith(("/v2/daily-video/executor-grants", "/v2/daily-video/controls")):
            return Role.READWRITE
        return Role.READONLY if normalized_method in {"GET", "HEAD", "OPTIONS"} else Role.READWRITE
    if normalized_method == "POST" and path in _FROZEN_READWRITE_EXACT:
        return Role.READWRITE
    if path.startswith(_FROZEN_READWRITE_PREFIXES):
        return Role.READWRITE
    if normalized_method == "POST" and path == "/v2/spu-images/upload-url":
        return Role.READWRITE
    if (
        normalized_method == "POST"
        and path.startswith("/v2/spu-images/")
        and path.endswith("/confirm")
    ):
        return Role.READWRITE
    if normalized_method == "DELETE" and path.startswith("/v2/spu-images/"):
        return Role.READWRITE
    if path.startswith("/v2/video-generation/"):
        if normalized_method in {"GET", "HEAD", "OPTIONS"}:
            return Role.READONLY
        return Role.READWRITE
    if path.startswith("/v2/media/"):
        if normalized_method in {"GET", "HEAD", "OPTIONS"}:
            return Role.READONLY
        return Role.READWRITE
    # 显式化用户/角色管理档位，避免依赖「未知路径默认 READWRITE」（方案 §4.3 B）。
    if path.startswith(("/v2/users", "/v2/roles")):
        return Role.READWRITE
    if path.startswith("/v2/finance/") and normalized_method == "GET":
        return Role.READONLY
    if path in _FROZEN_READONLY_EXACT or path.startswith(_FROZEN_READONLY_PREFIXES):
        return Role.READONLY
    return Role.READWRITE


# ── 输入集合 ───────────────────────────────────────────────────────────

_METHODS: tuple[str, ...] = (
    "GET",
    "HEAD",
    "OPTIONS",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
)

# 重构前 _policy.py 里出现的每一个路径字面量与前缀（集合条目 + if 链内联）。
_POLICY_LITERALS: tuple[str, ...] = (
    # _EXEMPT_PATHS
    "/healthz",
    "/endpoints",
    "/openapi.json",
    "/docs",
    "/redoc",
    "/docs/oauth2-redirect",
    "/v2/auth/login",
    "/v2/auth/logout",
    "/v2/auth/me",
    "/v2/browser-security/reports",
    "/v2/oauth/tiktok/callback",
    "/static/",
    # _READONLY_PREFIXES
    "/v2/commerce/",
    "/v2/reporting/",
    "/v2/fx/",
    "/v2/sync/",
    "/v2/pages/",
    "/v2/bi/",
    "/v2/spu-images/",
    "/v2/config/",
    "/v2/tiktok-shop/",
    "/v2/intercept/configs",
    "/v2/intercept/requests",
    # _READWRITE_EXACT
    "/v2/reporting/purchase-prices",
    "/v2/reporting/purchase-prices/import",
    "/v2/reporting/purchase-prices/import/preview",
    "/v2/reporting/purchase-prices/import/confirm",
    "/v2/reporting/manual-costs",
    "/v2/reporting/manual-costs/import",
    "/v2/reporting/manual-costs/import/preview",
    "/v2/reporting/manual-costs/import/confirm",
    "/v2/video-search/drive-link",
    # _READWRITE_PREFIXES
    "/v2/plugin/shops/",
    "/v2/intercept/sync",
    # _READONLY_EXACT
    "/v2/llm-context",
    "/v2/spu-images",
    "/v2/analytics/spu-roi",
    "/v2/intercept/config",
    "/v2/intercept/requests/stats",
    "/v2/oauth/tiktok/onboard",
    "/v2/oauth/tiktok/authorize",
    "/v2/video-search/seed",
    "/v2/video-search/thumbnail",
    "/v2/video-search/rank",
    "/v2/video-search/upload",
    "/v2/frontend/bootstrap",
    "/v2/auth/change-password",
    # if 链内联字面量与前缀
    "/v2/pages/github-download",
    "/v2/github-downloads/",
    "/v2/github-git/",
    "/mcp",
    "/v2/alibaba/refunds",
    "/v2/alibaba/refunds/",
    "/v2/db/",
    "/v2/analytics/sync",
    "/v2/order-sync",
    "/v2/alibaba-sync",
    "/v2/buy-assistant/suppliers",
    "/v2/video-qc/nodes/",
    "/v2/video-qc/",
    "/v2/after-sales/",
    "/v2/pages/runtime-configs",
    "/v2/config/runtime",
    "/v2/config/runtime/",
    "/v2/admin/sync-jobs/",
    "/v2/admin/shops/",
    "/v2/reporting/focused-spus/",
    "/miaoshou/callback",
    "/v2/device-agents/register",
    "/v2/device-agents/register/shops",
    "/v2/device-agents",
    "/v2/device-agents/",
    "/v2/daily-video/",
    "/v2/daily-video/executor-grants",
    "/v2/daily-video/controls",
    "/v2/spu-images/upload-url",
    "/v2/video-generation/",
    "/v2/media/",
    "/v2/users",
    "/v2/roles",
    "/v2/finance/",
)

# tests/access/test_policy.py 的合成路径 + 任务指定的固定补充。
_EXTRA_PATHS: tuple[str, ...] = (
    # tests/access/test_policy.py
    "/v2/reporting/focused-spus/42",
    "/v2/reporting/other/42",
    "/v2/db/tables",
    "/v2/db/query/commerce/shops",
    "/v2/admin/sync-jobs/tiktok.orders/trigger",
    "/v2/admin/sync-jobs/tiktok.orders/enabled",
    "/v2/future-endpoint",
    "/v2/commerce/sales-orders",
    # 固定补充
    "/mcp",
    "/miaoshou/callback",
    "/healthz",
    "/static/x.js",
    "/v2/pages/runtime-configs",
    "/v2/users",
    "/v2/roles",
    "/v2/config/runtime",
    "/v2/intercept/configs",
    "/v2/intercept/requests",
    "/v2/intercept/requests/stats",
    "/v2/intercept/sync",
    "/v2/auth/change-password",
    "/v2/auth/me",
)

# 逐条打中各分支细节的合成路径：结尾斜杠容忍、后缀/包含条件、裸前缀字面量。
_BRANCH_PATHS: tuple[str, ...] = (
    "/v2/pages/github-download",
    "/v2/pages/github-download/",
    "/v2/pages/github-download//",
    "/v2/pages/github-download/x",
    "/v2/github-downloads/1",
    "/v2/github-git/x",
    "/v2/buy-assistant/suppliers",
    "/v2/buy-assistant/suppliers/",
    "/v2/buy-assistant/suppliers/1",
    "/v2/admin/sync-jobs/tiktok.orders/runs/7/review",
    "/v2/admin/sync-jobs/tiktok.orders/runs/7/resolve",
    "/v2/admin/sync-jobs/tiktok.orders/runs/7/replay",
    "/v2/admin/sync-jobs/tiktok.orders/runs/7/review/extra",
    "/v2/admin/sync-jobs/tiktok.orders/review",
    "/v2/admin/sync-jobs/tiktok.orders/trigger",
    "/v2/admin/sync-jobs/tiktok.orders/enabled",
    "/v2/admin/shops/1",
    "/v2/admin/shops/1/register",
    "/v2/analytics/sync",
    "/v2/analytics/sync/",
    "/v2/analytics/sync/x",
    "/v2/analytics/syncX",
    "/v2/order-sync",
    "/v2/order-sync/x",
    "/v2/alibaba-sync",
    "/v2/alibaba-sync/x",
    "/miaoshou/callback",
    "/miaoshou/callback/",
    "/miaoshou/callbackX",
    "/v2/users",
    "/v2/users/",
    "/v2/users/1",
    "/v2/usersX",
    "/v2/roles",
    "/v2/roles/1",
    "/v2/rolesX",
    "/v2/plugin/shops/a",
    "/v2/intercept/configs",
    "/v2/intercept/configs/1",
    "/v2/intercept/config",
    "/v2/intercept/requests",
    "/v2/intercept/requests/1",
    "/v2/intercept/requests/stats",
    "/v2/intercept/sync",
    "/v2/intercept/sync/1",
    "/v2/daily-video/batches",
    "/v2/daily-video/executor-grants",
    "/v2/daily-video/executor-grants/1",
    "/v2/daily-video/controls",
    "/v2/daily-video/controls/pause",
    "/v2/daily-video/controlsX",
    "/v2/spu-images",
    "/v2/spu-images/",
    "/v2/spu-images/abc",
    "/v2/spu-images/abc/confirm",
    "/v2/spu-images/abc/confirm/x",
    "/v2/spu-images/upload-url",
    "/v2/device-agents",
    "/v2/device-agents/",
    "/v2/device-agents/register",
    "/v2/device-agents/register/shops",
    "/v2/device-agents/1/approve",
    "/v2/reporting/focused-spus/42",
    "/v2/config/runtime",
    "/v2/config/runtime/",
    "/v2/config/runtime/snapshot",
    "/v2/media/x",
    "/v2/video-generation/x",
    "/v2/video-qc/nodes",
    "/v2/video-qc/nodes/1",
    "/v2/video-qc/x",
    "/v2/after-sales/x",
    "/v2/finance/x",
    "/v2/pages/dashboard",
    "/",
    "/app/dashboard",
    "/static/",
    "/static/x.js",
    "/mcp?x=1",
    "/v2/commerce/sales-orders?limit=1",
    "/v2/db/tables/1",
)

# accounts/route_pages.py 的 RULES 里出现的每个 path。
_ROUTE_PAGE_PATHS: tuple[str, ...] = tuple(
    dict.fromkeys(rule.path for rule in PAGE_RULES)
)


def _sample(path: str) -> str:
    """Route template -> concrete path（与 test_route_page_coverage 同规则）。"""

    return "/".join(
        "1" if segment.startswith("{") and segment.endswith("}") else segment
        for segment in path.split("/")
    )


def _slash_variants(literals: Iterable[str]) -> tuple[str, ...]:
    """每个字面量带 / 不带结尾斜杠各取一次（前缀再补一个子路径）。"""

    probes: list[str] = []
    for literal in literals:
        probes.append(literal)
        probes.append(literal + "/")
        stripped = literal.rstrip("/")
        if stripped:
            probes.append(stripped)
    return tuple(dict.fromkeys(probes))


def _check(pairs: Iterable[tuple[str, str]]) -> None:
    mismatches: list[str] = []
    for method, path in pairs:
        frozen = _frozen_required_role(method, path)
        table = required_role(method, path)
        if table is not frozen:
            mismatches.append(f"{method} {path}: frozen={frozen!r} table={table!r}")
    assert not mismatches, (
        f"{len(mismatches)} 条输入与冻结快照不一致：\n" + "\n".join(mismatches)
    )


def _pairs(paths: Iterable[str], methods: tuple[str, ...] = _METHODS) -> list[tuple[str, str]]:
    return [(method, path) for path in paths for method in methods]


def test_policy_literals_match_frozen() -> None:
    _check(_pairs(_slash_variants(_POLICY_LITERALS)))


def test_extra_paths_match_frozen() -> None:
    _check(_pairs(_EXTRA_PATHS))


def test_conditional_branch_paths_match_frozen() -> None:
    _check(_pairs(_BRANCH_PATHS))


def test_route_page_rule_paths_match_frozen() -> None:
    _check(_pairs(_slash_variants(_ROUTE_PAGE_PATHS)))


@pytest.fixture(scope="module")
def v2_route_probes() -> list[tuple[str, tuple[str, ...]]]:
    from tts_erp_v2.app import _walk_v2_routes, build_app

    probes: list[tuple[str, tuple[str, ...]]] = []
    for row in _walk_v2_routes(build_app().routes):
        if not row["path"].startswith("/v2/"):
            continue
        methods = tuple(dict.fromkeys((*_METHODS, *row["methods"])))
        probes.append((_sample(row["path"]), methods))
    return probes


def test_v2_routes_match_frozen(v2_route_probes: list[tuple[str, tuple[str, ...]]]) -> None:
    _check(
        (method, path)
        for path, methods in v2_route_probes
        for method in methods
    )
