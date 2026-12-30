"""FastAPI app factory for tts-erp v2.

Composition rule: include_router + middleware only. Business logic lives
in ``tts_erp_v2/api/v2/*.py``.

Middleware order (FastAPI ``add_middleware`` wraps in REVERSE order,
so the LAST ``add_middleware`` call is the OUTERMOST layer):

    registration order = RateLimit → Auth → DocsAuth → CORS → AccessLog
    resulting order    = AccessLog → CORS → DocsAuth → Auth → RateLimit

AccessLog is the outermost layer on purpose: it needs to see the
FINAL response status and total request duration (after RateLimit
short-circuits, after Auth sets the role context). It logs ONE
structured line per request to stdout with the NGINX-equivalent
context (real client IP via X-Forwarded-For, X-Forwarded-Proto,
X-Forwarded-Prefix) plus the auth state, so operators don't have
to ``docker exec nginx-gw cat /var/log/nginx/access.log`` to
correlate a browser request to its handler outcome. See
``tts_erp_v2/middleware/access_log.py`` for the format.

Public routes:
- ``GET /healthz`` — liveness probe (no auth)
- ``GET /endpoints`` — operator index of v2 routes (no auth)
- ``GET /openapi.json`` / ``/docs`` — Swagger UI (no auth)

All other routes go through v2 routers and require auth.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any, ClassVar

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from tts_erp_v2.access import DeploymentPathInput, canonicalize_path
from tts_erp_v2.api.mcp import McpEndpoint, mcp_lifespan
from tts_erp_v2.api.v2 import (
    ad_daily,
    admin,
    after_sales,
    alibaba_refunds,
    alibaba_sync,
    analytics,
    auth,
    browser_security,
    buy_assistant,
    commerce,
    daily_video,
    db_query,
    device_agents,
    finance,
    focused_spus,
    fx,
    github_downloads,
    intercept,
    llm_context,
    media,
    oauth,
    order_sync,
    outfit_video,
    pages,
    plugin_shops,
    reporting,
    spu_images,
    sync_status,
    tiktok_shop,
    users,
    video_generation,
    video_qc,
    video_search,
)
from tts_erp_v2.api.v2 import config as config_router
from tts_erp_v2.middleware.access_log import AccessLogMiddleware
from tts_erp_v2.middleware.auth import AuthMiddleware
from tts_erp_v2.middleware.rate_limit import RateLimitMiddleware

# The production ads-data-sync extension has a stable signed ID. Keep this
# narrow instead of enabling every chrome-extension origin; operators can
# replace it entirely with TTS_ERP_CORS_ALLOW_ORIGINS when deploying a
# different signed extension build or additional browser clients.
DEFAULT_CORS_ORIGINS = [
    "chrome-extension://obpgdepgjmchplabmkoeboceddbmlbok",
]
DEFAULT_CORS_ALLOW_HEADERS = [
    "Authorization",
    "X-API-Key",
    "X-Request-Id",
    "X-Protocol-Version",
    "MCP-Protocol-Version",
    "Mcp-Method",
    "Mcp-Name",
    "X-Device-Id",
    "X-Plugin-Version",
    "X-Plugin-Instance-Id",
    "X-Collection-Generation",
    "Content-Type",
]


def _build_routes(app: FastAPI) -> None:
    app.include_router(browser_security.router)
    app.include_router(commerce.router)
    # 通用只读数据库表查询（GET /v2/db/*，readonly；供 MCP 服务器调用）。
    app.include_router(db_query.router)
    app.include_router(reporting.router)
    # Read-only source-shaped browser for plugin.ad_daily advertising facts.
    app.include_router(ad_daily.router)
    app.include_router(focused_spus.router)
    # 售后管理页数据 API（/v2/after-sales/*，只读；权限映射 page:after-sales）。
    app.include_router(after_sales.router)
    app.include_router(finance.router)
    app.include_router(github_downloads.router)
    app.include_router(github_downloads.git_router)
    app.include_router(
        fx.router
    )  # cached exchange rates + local conversion (readonly; never dials upstream)
    app.include_router(spu_images.router)  # SPU image upload (presigned MinIO)
    app.include_router(media.router)  # global media asset library and shared video packs
    app.include_router(video_generation.router)
    app.include_router(outfit_video.router)
    app.include_router(video_qc.router)
    app.include_router(video_search.router)
    app.include_router(pages.router)
    app.include_router(llm_context.router)
    app.include_router(
        tiktok_shop.router
    )  # TikTok Shop Partner API read-through (live, no DB caching)
    app.include_router(
        oauth.router
    )  # TikTok seller OAuth onboarding (authorize + public callback)
    app.include_router(auth.router)  # browser login + session cookie
    app.include_router(users.router)  # 用户/角色管理 API（需 page:users）
    app.include_router(daily_video.router)
    app.include_router(device_agents.registration)
    app.include_router(device_agents.router)
    # Operational endpoints (rate-limit hot-reload, etc.).
    # All paths under /v2/admin are gated to readwrite role both by the
    # auth middleware (default deny for unknown paths) and by an
    # explicit ``require_role_at_least(request, "readwrite")`` in the
    # handler for defense-in-depth. See tts_erp_v2/api/v2/admin.py.
    app.include_router(admin.router, prefix="/v2/admin")
    # analytics (Chrome extension ad-data upload + coverage + cursor)。
    # ⚠ 命名历史：URL 前缀 /v2/analytics/sync/* 是 Chrome 扩展的 stable 契约，
    # 改路径需扩展同步发版，故保留 analytics 命名。
    # 实际数据 2026-09-11 起全部写入 plugin schema（plugin.ad_* 等），
    # 存储层已迁到 tts_erp_v2/plugin/ads/repository.py；
    # 路由 handler 仍在 tts_erp_v2/api/v2/analytics/（包目录，仅命名层面残留）。
    # Auth + rate-limit 继承父 app 中间件栈；handler 读
    # `request.scope["api_key_hash"]` / `request.scope["api_key_scopes"]`。
    app.include_router(analytics.router)
    # HTTP 请求拦截配置管理和数据接收
    # 详见 docs/intercept-design.md
    app.include_router(intercept.router)
    # Chrome 扩展订单/物流/结算数据同步（readwrite；与 analytics 同级）。
    # 详见 docs/archive/chrome-ext-order-sync-design.md。
    app.include_router(order_sync.router)
    app.include_router(alibaba_refunds.router)
    # buy-assistant 插件（妙手 ERP 采购助手）支揽率供应商台账（GET readonly，写 readwrite）。
    app.include_router(buy_assistant.router)
    # alibaba-collector 插件（1688 买家订单采集）数据同步（readwrite；与 order-sync 同级）。
    # 接口逆向分析见 miaoshou 仓库 docs/1688-order-api.md。
    app.include_router(alibaba_sync.router)
    app.include_router(plugin_shops.router)
    # config schema 枚举映射 CRUD（GET readonly；PUT/DELETE readwrite）。
    # 现行枚举字段清单见 docs/reference/enums/README.md。
    app.include_router(config_router.router)
    # SPU 实际 ROI 看板主表(GET /v2/analytics/spu-roi, readonly)——
    # 读 plugin.ad_* 表；URL 保持 /v2/analytics/ 前缀与 sync 端点同域。
    # 模块 tts_erp_v2/analytics/spu_roi/ 名称同理为历史残留。
    app.include_router(analytics.roi_router)
    # 经营驾驶舱聚合读模型（GET /v2/bi/cockpit, readonly）——
    # 窗口汇总/Top SPU 复用 spu_profitability 引擎，日趋势读 commerce + plugin.ad_daily。
    app.include_router(analytics.cockpit_router)
    # sync-worker 周期作业同步状态（GET /v2/sync/status, readonly）——
    # dashboard「数据同步状态」卡片数据源，只读 integration.sync_jobs。
    app.include_router(sync_status.router)

    # Operator-console static assets (vendor/bootstrap.min.css / js/console.js / js/console-render.js)
    # are public. Business data remains protected at API endpoints; public assets
    # keep an expired browser session from degrading every page into CSS/JS 401s.
    app.mount(
        "/static",
        StaticFiles(directory=Path(__file__).parent / "static"),
        name="static",
    )


def _downgrade_nullable(obj: Any) -> None:
    """Recursively rewrite OpenAPI 3.1 anyOf+null to 3.0 nullable:true.

    ``anyOf: [{…schema…}, {type: "null"}]``  →  ``{…schema…, nullable: true}``
    Only applies when the anyOf has exactly 2 members and one is {type:"null"}.
    """
    if isinstance(obj, dict):
        any_of = obj.get("anyOf")
        if isinstance(any_of, list) and len(any_of) == 2:
            null_idx = next(
                (
                    i
                    for i, m in enumerate(any_of)
                    if isinstance(m, dict) and m.get("type") == "null"
                ),
                None,
            )
            if null_idx is not None:
                other = any_of[1 - null_idx]
                if isinstance(other, dict):
                    # Merge the non-null schema into the parent, mark nullable
                    obj.clear()
                    obj.update(other)
                    obj["nullable"] = True
        for v in obj.values():
            _downgrade_nullable(v)
    elif isinstance(obj, list):
        for item in obj:
            _downgrade_nullable(item)


class DocsAuthMiddleware(BaseHTTPMiddleware):
    """HTTP Basic Auth for /docs, /openapi.json, /redoc.

    Only activates when TTS_ERP_DOCS_USER and TTS_ERP_DOCS_PASSWORD are
    both set in the environment.  When unset, docs remain public.
    """

    _PROTECTED: ClassVar[set[str]] = {
        "/docs",
        "/openapi.json",
        "/redoc",
        "/docs/oauth2-redirect",
    }

    def __init__(self, app):  # type: ignore[no-untyped-def]
        super().__init__(app)
        self._user = os.environ.get("TTS_ERP_DOCS_USER", "")
        self._password = os.environ.get("TTS_ERP_DOCS_PASSWORD", "")
        self._enabled = bool(self._user and self._password)

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        canonical = canonicalize_path(
            DeploymentPathInput(
                path=request.scope.get("path", ""),
                raw_path=request.scope.get("raw_path"),
                root_path=request.scope.get("root_path", ""),
            )
        )
        if not self._enabled or canonical.route_path not in self._PROTECTED:
            return await call_next(request)

        auth_header = request.headers.get("authorization", "")
        if auth_header.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth_header[6:]).decode("utf-8")
                user, password = decoded.split(":", 1)
                if user == self._user and password == self._password:
                    return await call_next(request)
            except (ValueError, UnicodeDecodeError):
                pass  # malformed Basic header — fall through to 401

        return Response(
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="tts-erp docs"'},
            content="Unauthorized",
        )


def build_app() -> FastAPI:
    """Construct the v2 FastAPI app.

    Idempotent: tests call this per TestClient. Production uses uvicorn
    with ``tts_erp_v2.app:build_app()`` (the factory; uvicorn picks the
    returned instance).
    """
    # root_path 是外部挂载前缀的唯一真相源（2026-09-28 收敛）：仅在此处
    # 读一次 TTS_ERP_EXTERNAL_PREFIX，下游（auth middleware 分类 / 302
    # Location / cookie path / oauth redirect hint / StaticFiles）一律从
    # scope["root_path"] 派生，不再各自读 env。nginx 侧契约：/tts/ 必须
    # 透传完整前缀（proxy_pass 不带尾斜杠），见 ~/setup/nginx/conf.d/services.conf。
    root_path = os.environ.get("TTS_ERP_EXTERNAL_PREFIX", "")
    app = FastAPI(
        title="tts-erp v2",
        version="2.0.0",
        description="Refactored tts-erp API — see docs/archive/refactor-tech-plan-v2.md",
        root_path=root_path,
        lifespan=mcp_lifespan,
    )
    # --- OpenAPI 3.1 → 3.0.3 down-conversion ---
    # Pydantic v2 + FastAPI 0.141 default to OpenAPI 3.1 which uses
    # ``anyOf: [{…}, {type: "null"}]`` for nullable fields.  Swagger
    # UI 5.x (loaded from CDN for /docs) has incomplete 3.1 support
    # and renders these as broken schemas.  We force 3.0.3 and
    # post-process to rewrite anyOf+null → nullable:true.
    _original_openapi = app.openapi

    def _openapi_30_compat() -> dict[str, Any]:
        from fastapi.openapi.utils import get_openapi

        if not app.openapi_schema:
            app.openapi_schema = get_openapi(
                title=app.title,
                version=app.version,
                openapi_version="3.0.3",
                summary=app.summary,
                description=app.description,
                terms_of_service=app.terms_of_service,
                contact=app.contact,
                license_info=app.license_info,
                routes=app.routes,
                webhooks=app.webhooks.routes,
                tags=app.openapi_tags,
                servers=app.servers,
                separate_input_output_schemas=app.separate_input_output_schemas,
                external_docs=app.openapi_external_docs,
            )
            _downgrade_nullable(app.openapi_schema)
        return app.openapi_schema

    app.openapi = _openapi_30_compat  # type: ignore[method-assign]

    # --- Middleware registration (LAST = OUTERMOST) ---
    # Innermost first, then Auth (next layer out), then CORS, then
    # AccessLog on the outside so it sees the final status + total
    # duration. Auth must sit between RateLimit
    # and the handler so the limiter can bucket by authenticated key.
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(AuthMiddleware)
    # Basic Auth for /docs, /openapi.json, /redoc when
    # TTS_ERP_DOCS_USER + TTS_ERP_DOCS_PASSWORD are set.
    app.add_middleware(DocsAuthMiddleware)
    # CORS: allow only the signed production extension by default. Operators
    # can replace that list with TTS_ERP_CORS_ALLOW_ORIGINS (comma-list) or
    # the token "wildcard" for explicitly managed internal deployments.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_parse_cors_origins(),
        allow_credentials=True,
        allow_methods=["GET", "POST"],
        allow_headers=DEFAULT_CORS_ALLOW_HEADERS,
        max_age=600,
    )
    # Outermost: one structured line per request to stdout. The
    # matching uvicorn default access log is suppressed at the
    # systemd unit (--no-access-log) so we get exactly one line per
    # request with every field an operator needs.
    app.add_middleware(AccessLogMiddleware)

    # Exact ASGI route. The SDK owns JSON-RPC and the Streamable HTTP response.
    app.router.routes.append(Route("/mcp", McpEndpoint(), methods=["POST"], name="mcp"))
    _build_routes(app)
    _register_public_routes(app)
    return app


def _parse_cors_origins() -> list[str]:
    raw = _env_cors()
    if not raw:
        return DEFAULT_CORS_ORIGINS.copy()
    if raw.strip() == "wildcard":
        return ["*"]
    return [o.strip() for o in raw.split(",") if o.strip()]


def _env_cors() -> str:
    import os

    return os.environ.get("TTS_ERP_CORS_ALLOW_ORIGINS", "")


def _register_public_routes(app: FastAPI) -> None:
    @app.get("/healthz", include_in_schema=False)
    def healthz() -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "service": "tts-erp-v2",
                "auth_mode": "enforce",
            }
        )

    @app.get("/endpoints", include_in_schema=True)
    def endpoints_index() -> JSONResponse:
        """Operator index — v2 routes only.

        The legacy public ``/db/*``, ``/orders/*``, ``/sync/*``, and
        ``/token/*`` endpoints are intentionally NOT exposed in v2
        (hard switch — see docs/refactor-tech-plan-v2 §6).

        Walks ``app.routes`` recursively so routers mounted via
        ``include_router`` (commerce / reporting / pages /
        llm_context / auth / analytics_sync) all surface. FastAPI 0.141
        wraps every ``include_router`` child in a lazy ``_IncludedRouter``
        proxy that has no ``path`` attribute — a flat walk would
        silently drop every business route. See
        ``tests/api/test_endpoints_index.py`` for the regression
        guard.
        """
        items = sorted(_walk_v2_routes(app.routes), key=lambda x: x["path"])
        return JSONResponse({"endpoints": items, "count": len(items)})


def _walk_v2_routes(routes, prefix=""):
    """Yield ``{path, methods, name}`` for every routable entry under v2.

    Recurses into ``_IncludedRouter.original_router.routes`` so business
    routers mounted via ``include_router`` (``commerce``, ``reporting``,
    ``pages``, ``llm_context``, ``auth``,
    ``analytics_sync``) all surface in the operator-facing /endpoints
    index. FastAPI 0.141 wraps every include_router child in a lazy
    ``_IncludedRouter`` proxy that has no ``path`` attribute — a flat
    walk would silently drop every business route.

    Tracks the prefix stack: ``include_router(router, prefix="/foo")``
    stores ``prefix="/foo"`` on ``_IncludedRouter.include_context``
    but leaves the child APIRoute ``.path`` un-prefixed. We re-apply
    the prefix here so the operator sees the *public* path
    (``/v1/analytics/sync/cursor``) rather than the *internal* one
    (``/cursor``).

    The recursion lives here (not on the app object) so it stays a pure
    helper that tests can import without booting the whole app.
    """
    for r in routes:
        # FastAPI 0.141+ lazy router wrapper from include_router().
        if hasattr(r, "original_router") and hasattr(r.original_router, "routes"):
            ctx = getattr(r, "include_context", None)
            extra = getattr(ctx, "prefix", "") if ctx is not None else ""
            child_prefix = prefix + extra
            yield from _walk_v2_routes(r.original_router.routes, child_prefix)
            continue
        path = getattr(r, "path", None) or getattr(r, "path_format", None)
        if not path:
            continue
        methods = getattr(r, "methods", None) or set()
        if not methods:
            continue
        yield {
            "path": prefix + path,
            "methods": sorted(methods - {"HEAD"}),
            "name": getattr(r, "name", None),
        }


# Module-level app for ``uvicorn tts_erp_v2.app:app``.
# Eagerly build so uvicorn gets a real FastAPI instance — a lazy
# ``__getattr__`` shim works for test imports (``from app import app``)
# but uvicorn's middleware stack re-imports / re-attributes the module
# attr and ends up seeing ``None`` (the annotation default) instead of
# the FastAPI callable, which crashes the ASGI dispatch with
# ``TypeError: 'NoneType' object is not callable``.
app: FastAPI = build_app()
