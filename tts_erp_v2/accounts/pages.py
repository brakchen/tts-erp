"""页面权限点注册表（设计：docs/design/user-account-authz-design.md §7.3）。

权限点（``page:<page_id>``）的唯一清单。合并页的原功能权限仍各自保留；
侧边栏通过 navigation_pages 聚合入口，alembic 种子与角色表单共用原清单。
新增页面时在此登记 + migration/CLI 补 permissions 行 + 给角色授权。
"""

from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True, slots=True)
class PageDef:
    page_id: str
    icon: str
    label: str
    group: str

    @property
    def permission_code(self) -> str:
        return f"page:{self.page_id}"


# 顺序 = 侧边栏渲染顺序（分组内自上而下）。
PAGES: tuple[PageDef, ...] = (
    PageDef("dashboard", "台", "控制台", "总览"),
    PageDef("bi-cockpit", "舱", "经营驾驶舱", "经营分析"),
    PageDef("finance", "财", "财务中心", "经营分析"),
    PageDef("focused-spus", "关", "重点关注 SPU", "经营分析"),
    PageDef("spu-roi", "益", "SPU 管理", "经营分析"),
    PageDef("ad-daily", "广", "广告日明细", "经营分析"),
    PageDef("after-sales", "售", "售后管理", "售后"),
    PageDef("manual-costs", "采", "采购工作台", "基础设置"),
    PageDef("shops", "店", "店铺注册", "基础设置"),
    PageDef("runtime-configs", "运", "运行配置", "基础设置"),
    PageDef("sync-jobs", "时", "定时任务", "基础设置"),
    PageDef("users", "员", "用户管理", "基础设置"),
    PageDef("intercept-configs", "配", "拦截配置", "数据工具"),
    PageDef("intercept-requests", "录", "拦截记录", "数据工具"),
    PageDef("intercept-stats", "计", "拦截统计", "数据工具"),
    # 供应商台账仅有插件接口，没有独立 HTML 页面。
    PageDef("buy-assistant-suppliers", "供", "采购助手供应商接口", "数据工具"),
    PageDef("alibaba-refunds", "核", "1688 退款核对", "数据工具"),
    PageDef("github-download", "下", "GitHub 下载", "数据工具"),
    PageDef("daily-video", "日", "每日发布", "数据工具"),
    PageDef("daily-video-devices", "机", "设备绑定", "数据工具"),
    PageDef("media-assets", "资", "资产管理", "内容资产"),
    PageDef("digital-humans", "人", "数字人", "内容资产"),
    PageDef("runninghub", "换", "换装视频", "内容资产"),
    PageDef("video-generation", "视", "视频生成", "内容资产"),
    PageDef("video-qc", "质", "视频质检", "内容资产"),
    PageDef("video-search", "检", "同款检索", "内容资产"),
)

PAGE_BY_ID: dict[str, PageDef] = {p.page_id: p for p in PAGES}

ALL_PERMISSION_CODES: tuple[str, ...] = tuple(p.permission_code for p in PAGES)

# Shared URLs do not merge existing grants. Legacy permission codes remain
# independently editable, including for custom roles with only one section.
_COMBINED_PAGES: dict[str, tuple[str, ...]] = {
    "spu-roi": ("spu-roi", "focused-spus"),
    "focused-spus": ("spu-roi", "focused-spus"),
    "runtime-configs": ("runtime-configs", "intercept-configs"),
    "intercept-stats": ("intercept-stats", "intercept-requests"),
}


def navigation_pages(allowed: frozenset[str] | None) -> list[PageDef]:
    pages = []
    for page in PAGES:
        if page.page_id in {"focused-spus", "intercept-configs", "intercept-requests", "buy-assistant-suppliers"}:
            continue
        members = _COMBINED_PAGES.get(page.page_id, (page.page_id,))
        if allowed is not None and not any(
            f"page:{item}" in allowed for item in members
        ):
            continue
        pages.append(
            replace(page, label="拦截监控")
            if page.page_id == "intercept-stats"
            else page
        )
    return pages


def page_capabilities(allowed: frozenset[str] | None) -> dict[str, bool]:
    """Display projection only; data endpoints keep their own access gates."""
    return {
        name: allowed is None or f"page:{page_id}" in allowed
        or (name == "spuFocus" and "page:spu-roi" in allowed)
        for name, page_id in (
            ("spuStore", "spu-roi"),
            ("spuFocus", "focused-spus"),
            ("runtimeConfigs", "runtime-configs"),
            ("interceptConfigs", "intercept-configs"),
            ("interceptStats", "intercept-stats"),
            ("interceptRequests", "intercept-requests"),
        )
    }


def required_page_permissions(route_path: str) -> tuple[str, ...]:
    path = route_path.split("?", 1)[0].rstrip("/")
    for page_id, members in _COMBINED_PAGES.items():
        if path == f"/v2/pages/{page_id}":
            return tuple(f"page:{member}" for member in members)
    permission = required_page_permission(route_path)
    return (permission,) if permission else ()


def permission_catalog() -> list[dict]:
    """全部页面权限点目录（角色编辑表单的勾选清单，同源于侧边栏注册表）."""
    return [
        {"code": p.permission_code, "label": p.label + ("（全部采购账号）" if p.page_id == "alibaba-refunds" else ""), "group": p.group} for p in PAGES
    ]


# 预置角色（§2.1）：code → (api_tier, 页面 id 集合)。`users` 页面仅 admin。
BUILTIN_ROLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "admin": ("admin", tuple(p.page_id for p in PAGES)),
    "operator": (
        "readwrite",
        tuple(p.page_id for p in PAGES if p.page_id not in {"users", "daily-video", "finance", "alibaba-refunds", "github-download"}),
    ),
    "viewer": (
        "readonly",
        (
            "dashboard",
            "bi-cockpit",
            "focused-spus",
            "spu-roi",
            "ad-daily",
            "intercept-stats",
        ),
    ),
}

BUILTIN_ROLE_NAMES: dict[str, str] = {
    "admin": "系统管理员",
    "operator": "运营",
    "viewer": "只读分析",
}

# 页面 id → 该页面写操作所需的最低 api_tier（§7.2 提示用；只读页面无此约束）。
PAGE_MIN_WRITE_TIER: dict[str, str] = {
    "github-download": "admin",
    "manual-costs": "readwrite",
    "shops": "readwrite",
    "runtime-configs": "readwrite",
    "sync-jobs": "readwrite",
    "users": "readwrite",
    "intercept-configs": "readwrite",
    "intercept-requests": "readwrite",
    "daily-video": "readwrite",
    "daily-video-devices": "readwrite",
    "media-assets": "readwrite",
    "digital-humans": "readwrite",
    "runninghub": "readwrite",
    "video-generation": "readwrite",
}


def required_page_permission(route_path: str) -> str | None:
    """路由 → 页面权限点（无页面语义的路由返回 None，走 api_tier 矩阵）.

    - ``/v2/pages/<id>``   → ``page:<id>``
    - ``/v2/users*`` ``/v2/roles*`` → ``page:users``（用户管理页的配套 API）
    - ``/v2/daily-video/device-bindings*`` → ``page:daily-video-devices``（设备绑定管理）
    - ``/v2/after-sales*`` → ``page:after-sales``（售后管理页的数据 API）
    - 其余数据 API → None：由会话的 api_tier 走既有路由角色矩阵兜底。
    """
    path = route_path.split("?", 1)[0]
    if path.startswith("/v2/pages/"):
        page_id = path[len("/v2/pages/") :].strip("/")
        if "/" in page_id or not page_id:
            return None
        return f"page:{page_id}"
    if path.startswith(("/v2/users", "/v2/roles")):
        return "page:users"
    if path.startswith("/v2/daily-video/device-bindings"):
        return "page:daily-video-devices"
    if path.startswith("/v2/daily-video/"):
        return "page:daily-video"
    if path.startswith("/v2/runninghub/"):
        return "page:runninghub"
    if path.startswith("/v2/after-sales"):
        return "page:after-sales"
    return None
