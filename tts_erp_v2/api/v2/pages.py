"""Authenticated page routes; every route renders through the React frontend.

Registered pages use the manifest-backed React renderer; HTTP route and role
gates remain here. Both profitability URLs load one shared React module.
Their former Jinja shell and global DOM-owning scripts are retired, and the
legacy Jinja document renderer is gone — no route here serves a Jinja document.

Frontend assets and API URLs respect the server-provided root_path.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from tts_erp_v2.api.deps import require_role_at_least
from tts_erp_v2.api.v2 import frontend_pages
from tts_erp_v2.api.v2.alibaba_refunds import require_session
from tts_erp_v2.api.v2.finance import require_finance
from tts_erp_v2.api.v2.github_downloads import require_admin_session

router = APIRouter(prefix="/v2/pages", tags=["pages"])


def _require_readwrite(request: Request) -> None:
  """Operational consoles with manual job controls require readwrite+."""
  require_role_at_least(request, "readwrite")


@router.get("/shops", response_class=HTMLResponse)
def shops_page(request: Request) -> HTMLResponse:
  """店铺注册台（feature/shop-registration）。

  用途：Chrome 插件同步的店铺没有 API credential，OAuth callback 不会给
  它们建 commerce.shops 行，spu-roi 等 LEFT JOIN shops 的查询关联不上。
  本页让运营人工注册这类店铺（credential_id=NULL, status='registered'）。
  注册只影响查询关联，数据同步不依赖注册状态。

  两段式：注册表单 / 已注册列表（GET /v2/commerce/channel-accounts）。
  已迁移行为在 frontend/src/pages/shops/；写入端点 POST /v2/admin/shops/register 要 readwrite
  会话（readonly 会话降级只读展示）。注：「待注册候选」section 已于
  2026-10-31：候选端点移除；插件直接登记 commerce.shops 元数据。
  """
  return frontend_pages.render_frontend_page(request, "shops")


@router.get("/spu-roi", response_class=HTMLResponse)
def spu_roi_page(request: Request) -> HTMLResponse:
  """Shared React profitability page; all business values remain API-owned."""
  return frontend_pages.render_frontend_page(request, "spu-roi")


@router.get("/focused-spus", response_class=HTMLResponse)
def focused_spus_page(request: Request) -> RedirectResponse:
  """Shared React profitability page; all business values remain API-owned."""
  prefix = request.scope.get("root_path", "").rstrip("/")
  params = {"scope": "focused"}
  for key in ("shop_pk", "w_start", "w_end", "q", "sort", "order", "limit"):
    if key in request.query_params:
      params[key] = request.query_params[key]
  return RedirectResponse(f"{prefix}/v2/pages/spu-roi?{urlencode(params)}",
                          status_code=307, headers={"Cache-Control": "private, no-store"})


@router.get("/manual-costs", response_class=HTMLResponse)
def manual_costs_page(request: Request) -> HTMLResponse:
  """Manual cost workbench; existing APIs own identities, currency and persistence."""
  return frontend_pages.render_frontend_page(request, "manual-costs")


# Marker for the legacy token-paste UI — kept as a comment so future
# agents know NOT to reintroduce it. The page now relies on session-cookie
# auth (see docs/archive/browser-login-design.md).
#
# NOT TO ADD BACK: <details>API token (paste once; stored in localStorage)</details>


@router.get("/github-download", response_class=HTMLResponse, dependencies=[Depends(require_admin_session)])
def github_download_page(request: Request) -> HTMLResponse:
  return frontend_pages.render_frontend_page(request, "github-download")


@router.get("/finance", response_class=HTMLResponse, dependencies=[Depends(require_finance)])
def finance_page(request: Request) -> HTMLResponse:
  return frontend_pages.render_frontend_page(request, "finance")


@router.get("/bi-cockpit", response_class=HTMLResponse)
def bi_cockpit_page(request: Request) -> HTMLResponse:
  """经营驾驶舱；窗口汇总、日趋势与店铺拆分均由 /v2/bi/cockpit 服务端计算。"""
  return frontend_pages.render_frontend_page(request, "bi-cockpit")


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard_page(request: Request) -> HTMLResponse:
  """主页仪表板 — 快速导航 + 店铺概览 + 数据摘要。

  用途：运营入口页，提供：
  1. 快速跳转到三个现有页面（采购工作台/ROI 看板/店铺注册）
  2. 已注册店铺列表（精简版）
  3. 关键业务指标摘要（待录成本/SPU 总数/店铺数量）
  4. 系统状态指示

  设计风格：延续工业操作台视觉语言（暖纸/等宽/细线），
  但更轻量 — 卡片式布局，适合快速扫描和点击。
  """
  return frontend_pages.render_frontend_page(request, "dashboard")


def _redirect_combined_page(
  request: Request, page_id: str, *, section: str | None = None, anchor: str = "",
) -> RedirectResponse:
  allowed = {"domain", "enabled", "endpoint_host", "endpoint_path", "method", "status",
             "is_whitelisted", "from", "to", "allTime", "hasError", "offset", "requestId", "range"}
  params = {key: value for key, value in request.query_params.items() if key in allowed}
  if section:
    params["section"] = section
  elif not any(key in params for key in ("from", "to", "allTime")):
    # The former records page defaulted to an unbounded query.
    params["allTime"] = "true"
  prefix = request.scope.get("root_path", "").rstrip("/")
  location = f"{prefix}/v2/pages/{page_id}"
  if params:
    location += "?" + urlencode(params)
  if anchor:
    location += "#" + anchor
  return RedirectResponse(location, status_code=302, headers={"Cache-Control": "private, no-store"})


@router.get("/intercept-configs")
def intercept_configs_page(request: Request) -> RedirectResponse:
  """拦截配置管理页面。

  功能：配置列表、新增/编辑弹窗、批量操作、导入导出、筛选分页。
  行为在 frontend/src/pages/intercept-configs/。
  """
  return _redirect_combined_page(request, "runtime-configs", section="intercept")


@router.get("/intercept-requests")
def intercept_requests_page(request: Request) -> RedirectResponse:
  """拦截记录查询页面。

  功能：记录列表、详情弹窗、筛选（域名/路径/状态码/白名单/时间）、分页。
  行为在 frontend/src/pages/intercept-requests/。
  """
  return _redirect_combined_page(request, "intercept-stats", anchor="records")


@router.get("/intercept-stats", response_class=HTMLResponse)
def intercept_stats_page(request: Request) -> HTMLResponse:
  """拦截统计概览页面。

  功能：总览统计卡片、按域名/方法/状态码分布、最近 7 天每日趋势。
  已迁移内容在 frontend/src/pages/intercept-stats/。
  """
  return frontend_pages.render_frontend_page(request, "intercept-stats")


@router.get("/alibaba-refunds", response_class=HTMLResponse, dependencies=[Depends(require_session)])
def alibaba_refunds_page(request: Request) -> HTMLResponse:
  return frontend_pages.render_frontend_page(request, "alibaba-refunds")


@router.get("/runtime-configs", response_class=HTMLResponse)
def runtime_configs_page(request: Request) -> HTMLResponse:
  """Versioned runtime configuration and encrypted secret-reference console."""
  return frontend_pages.render_frontend_page(request, "runtime-configs")


@router.get(
  "/sync-jobs", response_class=HTMLResponse, dependencies=[Depends(_require_readwrite)]
)
def sync_jobs_page(request: Request) -> HTMLResponse:
  """定时任务管理页：启停周期调度，或手动触发系统/店铺级任务。"""
  return frontend_pages.render_frontend_page(request, "sync-jobs")


@router.get("/daily-video", response_class=HTMLResponse)
def daily_video_page(request: Request) -> HTMLResponse:
  return frontend_pages.render_frontend_page(request, "daily-video")


@router.get("/daily-video-devices", response_class=HTMLResponse)
def daily_video_devices_page(request: Request) -> HTMLResponse:
  """设备绑定管理页：店铺 ↔ 发布设备序列号的绑定、改绑与启停。"""
  return frontend_pages.render_frontend_page(request, "daily-video-devices")


@router.get("/after-sales", response_class=HTMLResponse)
def after_sales_page(request: Request) -> HTMLResponse:
  """售后管理页：退货/取消/退款案例列表浏览（含售后原因）。

  功能：按店铺/类型/状态/原因筛选售后案例，分页浏览；数据 API 为
  /v2/after-sales/*（数据源自 after_sales.cases / case_lines，由
  tiktok.after_sales 同步任务每 15 分钟更新）。
  已迁移内容在 frontend/src/pages/after-sales/。
  """
  return frontend_pages.render_frontend_page(request, "after-sales")


@router.get("/users", response_class=HTMLResponse)
def users_page(request: Request) -> HTMLResponse:
  """用户管理（设计 §9）：用户 + 角色权限两页签。

  入口受 ``page:users`` 权限点控制（access 层按路由判定）；页面行为在
  frontend/src/pages/users/，数据 API 为 /v2/users* 与 /v2/roles*。
  """
  return frontend_pages.render_frontend_page(request, "users")


@router.get("/media-assets", response_class=HTMLResponse)
def media_assets_page(request: Request) -> HTMLResponse:
  """Global media asset library: upload, browse, preview and delete media."""
  return frontend_pages.render_frontend_page(request, "media-assets")


@router.get("/video-qc", response_class=HTMLResponse)
def video_qc_page(request: Request) -> HTMLResponse:
    return frontend_pages.render_frontend_page(request, "video-qc")


@router.get("/video-search", response_class=HTMLResponse)
def video_search_page(request: Request) -> HTMLResponse:
    return frontend_pages.render_frontend_page(request, "video-search")


@router.get("/runninghub", response_class=HTMLResponse)
def runninghub_page(request: Request) -> HTMLResponse:
  """Outfit generation uses the shared authorized application shell."""
  return frontend_pages.render_frontend_page(request, "runninghub")


@router.get("/video-generation", response_class=HTMLResponse)
def video_generation_page(request: Request) -> HTMLResponse:
  return frontend_pages.render_frontend_page(request, "video-generation")


@router.get("/digital-humans", response_class=HTMLResponse)
def digital_humans_page(request: Request) -> HTMLResponse:
  """Digital human (persona) console: manage personas and their assets."""
  return frontend_pages.render_frontend_page(request, "digital-humans")


