"""Route classification for the access policy module."""

from __future__ import annotations

from tts_erp_v2.access._types import Role

_EXEMPT_PATHS = {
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

_READONLY_PREFIXES = (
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

_READWRITE_EXACT = {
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

_READWRITE_PREFIXES = (
    "/v2/plugin/shops/",
    "/v2/intercept/configs",
    "/v2/intercept/sync",
)

_READONLY_EXACT = {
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
    # P2 上线的 bootstrap 接口（方案 §3.5）：只读；页面门侧由 route_pages 显式豁免。
    "/v2/frontend/bootstrap",
    # 改自己的密码：任何登录用户可调（handler 自校验会话 cookie，
    # API key 凭据无会话 → 401）；不落入默认 ADMIN。
    "/v2/auth/change-password",
}


def required_role(method: str, route_path: str) -> Role | None:
    """Return the minimum role for a route-relative path."""

    normalized_method = method.upper()
    path = route_path.split("?", 1)[0]
    if path.rstrip("/") == "/v2/pages/github-download" or path.startswith(("/v2/github-downloads/", "/v2/github-git/")):
        return Role.ADMIN
    # Streamable HTTP uses POST even for discovery and read-only tool calls.
    if path == "/mcp" and normalized_method in {"POST", "GET", "HEAD"}:
        return Role.READONLY
    if normalized_method == "GET" and (path == "/v2/alibaba/refunds" or path.startswith("/v2/alibaba/refunds/")):
        return Role.READONLY
    if path in _EXEMPT_PATHS or path.startswith("/static/"):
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
    if normalized_method == "POST" and path in _READWRITE_EXACT:
        return Role.READWRITE
    if path.startswith(_READWRITE_PREFIXES):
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
    if path.startswith("/v2/media/"):
        if normalized_method in {"GET", "HEAD", "OPTIONS"}:
            return Role.READONLY
        return Role.READWRITE
    if path.startswith("/v2/video-generation/"):
        return Role.READONLY if normalized_method in {"GET", "HEAD", "OPTIONS"} else Role.READWRITE
    if path.startswith("/v2/runninghub/"):
        if normalized_method != "GET" and (path.endswith(("/config", "/account", "/workflow/check", "/resolve", "/dispatch/resume"))):
            return Role.READWRITE
        return Role.READONLY if normalized_method in {"GET", "HEAD", "OPTIONS"} else Role.READWRITE
    # 显式化用户/角色管理档位，避免依赖「未知路径默认 READWRITE」（方案 §4.3 B）。
    if path.startswith(("/v2/users", "/v2/roles")):
        return Role.READWRITE
    if path.startswith("/v2/finance/") and normalized_method == "GET":
        return Role.READONLY
    if path in _READONLY_EXACT or path.startswith(_READONLY_PREFIXES):
        return Role.READONLY
    return Role.READWRITE
