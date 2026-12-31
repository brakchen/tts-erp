"""路由 → 页面权限点映射表（设计：完全前后端分离方案 §4）。

P1 权限下沉：把页面级权限从 '/v2/pages/<id>' 文档路由下沉到数据接口。
页面路由退役（P4）后 accounts.pages.required_page_permissions 的
'/v2/pages/' 分支失效，本表是页面粒度授权的唯一真相源。

规则语义
--------
- pages 非空：**any-of**，持有任一权限点即通过页面门；tier 门
  （access._policy.required_role）独立生效，两者必须同时通过
  （方案 §4.2 原则 4）。
- pages 为空：**显式豁免**（无页面语义，只按 tier），note 必须写理由。
  方案 §4.3 C 要求「不要默默留空」。
- query 非空：只有这些 query 键值全部命中时本规则才生效；同一路径的
  query 规则优先于基础规则（见 _specificity）。
- path 以 '/' 结尾表示前缀匹配（startswith），否则精确匹配。

未映射的 '/v2/*' 接口不做运行时拒绝（方案 §4.2 原则 7），由
tests/access/test_route_page_coverage.py 在 CI 阻断新增缺口。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from tts_erp_v2.accounts.pages import PAGE_BY_ID, required_page_permissions

READ_METHODS: frozenset[str] = frozenset({"GET"})
WRITE_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
ALL_METHODS: frozenset[str] = READ_METHODS | WRITE_METHODS

# 双轨期仍由 accounts.pages 处理的页面文档路由前缀（P4 退役后删除本分支）。
LEGACY_PAGE_PREFIX = "/v2/pages/"


@dataclass(frozen=True, slots=True)
class RoutePageRule:
    """一条「方法 + 路径（+ query）→ any-of 页面权限点」规则."""

    methods: frozenset[str]
    path: str
    query: tuple[tuple[str, str], ...] = ()
    pages: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True, slots=True)
class PageRequirement:
    """一次请求解析出的页面门要求."""

    pages: tuple[str, ...]
    source: Literal["table", "legacy"]
    note: str = ""


def _codes(*page_ids: str) -> tuple[str, ...]:
    return tuple(f"page:{page_id}" for page_id in page_ids)


# ── 共享接口的 any-of 页面集合（方案 §4.3 A / B）────────────────────────

_CHANNEL_ACCOUNT_PAGES = _codes(
    "dashboard",
    "bi-cockpit",
    "spu-roi",
    "focused-spus",
    "manual-costs",
    "shops",
    "daily-video-devices",
)
_CHANNEL_ACCOUNT_MANAGEMENT_PAGES = _codes("shops", "daily-video-devices")
_REPORTING_READ_PAGES = _codes("dashboard", "bi-cockpit", "ad-daily", "manual-costs")
_SYNC_STATUS_PAGES = _codes("dashboard", "bi-cockpit", "spu-roi", "focused-spus")
_SPU_ROI_PAGES = _codes("spu-roi", "focused-spus")
_MEDIA_PAGES = _codes("media-assets", "runninghub")
_OUTFIT_GENERATION_PAGES = _codes("runninghub", "video-generation")
_OUTFIT_QC_PAGES = _codes("runninghub", "video-qc")
_OUTFIT_PROVIDER_PAGES = _codes("runninghub", "video-generation", "video-providers")
_INTERCEPT_CONFIG_PAGES = _codes("runtime-configs", "intercept-configs")
_INTERCEPT_REQUEST_PAGES = _codes("intercept-stats", "intercept-requests")
_DAILY_VIDEO_DEVICE_PAGES = _codes("daily-video", "daily-video-devices")


RULES: tuple[RoutePageRule, ...] = (
    RoutePageRule(ALL_METHODS, "/v2/github-downloads/", (), _codes("github-download"), "管理员下载及 Git 令牌"),
    RoutePageRule(ALL_METHODS, "/v2/github-git/", (), _codes("github-download"), "Git 只读拉取"),
    RoutePageRule(READ_METHODS, "/v2/finance/", (), _codes("finance"), "财务中心只读查询"),
    RoutePageRule(ALL_METHODS, "/v2/video-generation/providers", (), _OUTFIT_PROVIDER_PAGES, "供应商管理页与换装视频共用的供应商配置"),
    RoutePageRule(ALL_METHODS, "/v2/video-generation/providers/", (), _OUTFIT_PROVIDER_PAGES, "供应商 SKU、workflow 绑定与凭证写入"),
    RoutePageRule(ALL_METHODS, "/v2/video-generation/", (), _OUTFIT_GENERATION_PAGES, "换装视频生成与下载"),
    RoutePageRule(ALL_METHODS, "/v2/video-qc/", (), _OUTFIT_QC_PAGES, "边缘节点和视频质检"),
    RoutePageRule(READ_METHODS, "/v2/video-search/seed", (), _codes("video-search"), "同款检索种子查询"),
    RoutePageRule(READ_METHODS, "/v2/video-search/thumbnail", (), _codes("video-search"), "同款检索原片缩略图"),
    RoutePageRule(WRITE_METHODS, "/v2/video-search/rank", (), _codes("video-search"), "同款检索反馈重排（不持久化）"),
    RoutePageRule(WRITE_METHODS, "/v2/video-search/upload", (), _codes("video-search"), "上传图片或视频现场编码检索（不持久化）"),
    RoutePageRule(WRITE_METHODS, "/v2/video-search/drive-link", (), _codes("video-search"), "按单个作品创建 Drive 分享链接"),
    # ── /v2/commerce ──────────────────────────────────────────────────
    RoutePageRule(
        READ_METHODS,
        "/v2/commerce/channel-accounts",
        (("view", "management"),),
        _CHANNEL_ACCOUNT_MANAGEMENT_PAGES,
        "店铺管理视图：仅 shops / daily-video-devices 两页使用（方案 §4.3 B）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/commerce/channel-accounts",
        (),
        _CHANNEL_ACCOUNT_PAGES,
        "7 页共享店铺列表（利润劣化告警退役后移除其访问入口）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/commerce/channel-accounts/",
        (("view", "management"),),
        _CHANNEL_ACCOUNT_MANAGEMENT_PAGES,
        "店铺详情管理视图（shops 页按 id 读取）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/commerce/channel-accounts/",
        (),
        _CHANNEL_ACCOUNT_PAGES,
        "店铺详情 / by-external / order-stats",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/commerce/channel-products",
        (),
        _CHANNEL_ACCOUNT_PAGES,
        "manual-costs「全部商品」视图",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/commerce/channel-products/",
        (),
        _CHANNEL_ACCOUNT_PAGES,
        "商品详情 / variants",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/commerce/channel-product-options",
        (),
        _CHANNEL_ACCOUNT_PAGES,
        "spu-roi 重点 SPU 选择器",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/commerce/sales-orders",
        (),
        (),
        "豁免：源数据浏览，无任何页面调用（方案 §4.3 C）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/commerce/sales-orders/",
        (),
        (),
        "豁免：同上（订单详情 / 明细行）",
    ),
    # ── /v2/reporting ─────────────────────────────────────────────────
    RoutePageRule(
        READ_METHODS,
        "/v2/reporting/coverage",
        (),
        _REPORTING_READ_PAGES,
        "成本覆盖率（dashboard / bi-cockpit 卡片）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/reporting/ad-daily",
        (),
        _REPORTING_READ_PAGES,
        "广告日明细列表",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/reporting/ad-daily/options",
        (),
        _REPORTING_READ_PAGES,
        "广告日明细筛选项",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/reporting/missing-cost-products",
        (),
        _REPORTING_READ_PAGES,
        "缺成本商品（manual-costs）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/reporting/purchase-prices",
        (),
        _REPORTING_READ_PAGES,
        "采购价读取",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/reporting/manual-costs",
        (),
        _REPORTING_READ_PAGES,
        "人工成本读取",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/reporting/purchase-prices",
        (),
        _codes("manual-costs"),
        "采购价写入（方案 §4.3 A 第 3 行）",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/reporting/purchase-prices/import",
        (),
        _codes("manual-costs"),
        "采购价导入",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/reporting/purchase-prices/import/preview",
        (),
        _codes("manual-costs"),
        "采购价导入预览",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/reporting/purchase-prices/import/confirm",
        (),
        _codes("manual-costs"),
        "采购价导入确认",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/reporting/manual-costs",
        (),
        _codes("manual-costs"),
        "人工成本写入",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/reporting/manual-costs/import",
        (),
        _codes("manual-costs"),
        "人工成本导入",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/reporting/manual-costs/import/preview",
        (),
        _codes("manual-costs"),
        "人工成本导入预览",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/reporting/manual-costs/import/confirm",
        (),
        _codes("manual-costs"),
        "人工成本导入确认",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/reporting/focused-spus/",
        (),
        _SPU_ROI_PAGES,
        "重点关注 SPU 读写：spu-roi 与 focused-spus 共用同一前端组件",
    ),
    # ── /v2/sync ──────────────────────────────────────────────────────
    RoutePageRule(
        READ_METHODS,
        "/v2/sync/status",
        (),
        _SYNC_STATUS_PAGES,
        "数据同步状态卡片",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/sync/freshness",
        (),
        _SYNC_STATUS_PAGES,
        "数据新鲜度（spu-roi 顶部提示）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/sync/freshness-overview",
        (),
        _SYNC_STATUS_PAGES,
        "数据同步进度总览（bi-cockpit 顶部区块）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/sync/jobs",
        (),
        _codes("sync-jobs"),
        "定时任务列表（handler 另加 readwrite）",
    ),
    # ── /v2/bi + /v2/analytics ────────────────────────────────────────
    RoutePageRule(
        READ_METHODS, "/v2/bi/outstanding-profit", (), _codes("bi-cockpit"), "经营驾驶舱未结清利润",
    ),
    RoutePageRule(
        READ_METHODS, "/v2/bi/business", (), _codes("bi-cockpit"), "经营驾驶舱经营数据",
    ),
    RoutePageRule(
        READ_METHODS, "/v2/bi/roi-daily", (), _codes("bi-cockpit"), "经营驾驶舱每日 ROI",
    ),
    RoutePageRule(
        READ_METHODS, "/v2/bi/shop-comparison", (), _codes("bi-cockpit"), "经营驾驶舱店铺对比",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/bi/cockpit",
        (),
        _codes("bi-cockpit"),
        "经营驾驶舱聚合读模型",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/analytics/spu-roi",
        (("scope", "focused"), ("report_version", "2")),
        _SPU_ROI_PAGES,
        "仅 V2 关注汇总对原关注角色开放",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/analytics/spu-roi",
        (),
        _codes("spu-roi"),
        "SPU ROI 主表",
    ),
    # ── /v2/config ────────────────────────────────────────────────────
    RoutePageRule(
        READ_METHODS,
        "/v2/config/enum-map",
        (),
        _SPU_ROI_PAGES,
        "枚举映射（spu-roi / focused-spus 渲染列与筛选项）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/config/runtime/snapshot",
        (),
        (),
        "豁免：运行时配置快照无页面调用（方案 §4.3 C）",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/config/runtime/",
        (),
        _INTERCEPT_CONFIG_PAGES,
        "运行配置读写：合并页 any-of（方案 §4.3 B）",
    ),
    # ── /v2/intercept ─────────────────────────────────────────────────
    RoutePageRule(
        READ_METHODS,
        "/v2/intercept/config",
        (),
        (),
        "豁免：插件读取生效配置，无页面调用",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/intercept/sync",
        (),
        (),
        "豁免：拦截数据同步（插件 / worker 端点）",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/intercept/configs",
        (),
        _INTERCEPT_CONFIG_PAGES,
        "拦截配置列表读写：合并页 any-of（方案 §4.3 B）",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/intercept/configs/",
        (),
        _INTERCEPT_CONFIG_PAGES,
        "拦截配置详情 / 导出 / 导入 / 批量 / 启停",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/intercept/requests",
        (),
        _INTERCEPT_REQUEST_PAGES,
        "拦截记录列表",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/intercept/requests/stats",
        (),
        _INTERCEPT_REQUEST_PAGES,
        "拦截统计（intercept-stats 页）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/intercept/requests/",
        (),
        _INTERCEPT_REQUEST_PAGES,
        "拦截记录详情",
    ),
    # ── /v2/media ─────────────────────────────────────────────────────
    RoutePageRule(
        ALL_METHODS,
        "/v2/media/",
        (),
        _MEDIA_PAGES,
        "资产与公共素材包：media-assets 页面使用",
    ),
    # ── /v2/after-sales ────────────────────────────────────────────────
    RoutePageRule(
        READ_METHODS,
        "/v2/after-sales/",
        (),
        _codes("after-sales"),
        "售后案例列表 / 状态选项（售后管理页数据 API，只读）",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/after-sales/events/",
        (),
        _codes("after-sales"),
        "售后事件跟进",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/after-sales/cases/",
        (),
        _codes("after-sales"),
        "售后案例人工处理标注（售后管理页命令）",
    ),
    # ── /v2/admin ─────────────────────────────────────────────────────
    RoutePageRule(
        WRITE_METHODS,
        "/v2/admin/shops/",
        (),
        _codes("shops"),
        "店铺注册 / 资料更新（shops 页命令）",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/admin/sync-jobs/",
        (),
        _codes("sync-jobs"),
        "定时任务启停、触发与批次管理",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/admin/rate-limit",
        (),
        (),
        "豁免：运维端点，无页面语义",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/admin/reset-rate-limit",
        (),
        (),
        "豁免：运维端点，无页面语义",
    ),
    RoutePageRule(
        WRITE_METHODS,
        "/v2/admin/purge-plugin-data",
        (),
        (),
        "豁免：运维端点，无页面语义",
    ),
    RoutePageRule(READ_METHODS, "/v2/alibaba/refunds", (), _codes("alibaba-refunds"), "1688 退款核对"),
    RoutePageRule(READ_METHODS, "/v2/alibaba/refunds/", (), _codes("alibaba-refunds"), "退款详情及日志"),
    RoutePageRule(
        ALL_METHODS, "/v2/buy-assistant/suppliers", (), _codes("buy-assistant-suppliers"),
        "采购助手供应商台账，站点会话独立授权",
    ),
    # ── /v2/oauth ─────────────────────────────────────────────────────
    RoutePageRule(
        READ_METHODS,
        "/v2/oauth/tiktok/authorize",
        (),
        _codes("shops"),
        "店铺注册页发起 TikTok 授权",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/oauth/tiktok/callback",
        (),
        (),
        "豁免：公开 OAuth 回调（tier 侧已 exempt）",
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/oauth/tiktok/onboard",
        (),
        (),
        "豁免：授权说明辅助页（服务端渲染 HTML），无页面权限语义",
    ),
    # ── /v2/users + /v2/roles ─────────────────────────────────────────
    RoutePageRule(
        ALL_METHODS,
        "/v2/users",
        (),
        _codes("users"),
        "用户管理（复刻 P1 前页面门）",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/users/",
        (),
        _codes("users"),
        "用户详情 / 改密 / 会话吊销（复刻 P1 前页面门）",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/roles",
        (),
        _codes("users"),
        "角色管理（复刻 P1 前页面门）",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/roles/",
        (),
        _codes("users"),
        "角色编辑 / 删除（复刻 P1 前页面门）",
    ),
    RoutePageRule(ALL_METHODS, "/v2/device-agents", (), _codes("daily-video-devices"), "设备助手列表"),
    RoutePageRule(ALL_METHODS, "/v2/device-agents/", (), _codes("daily-video-devices"), "设备助手管理"),
    # ── /v2/daily-video ───────────────────────────────────────────────
    RoutePageRule(
        ALL_METHODS,
        "/v2/daily-video/device-bindings",
        (),
        _codes("daily-video-devices"),
        "设备绑定列表（复刻 P1 前页面门）",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/daily-video/device-bindings/",
        (),
        _codes("daily-video-devices"),
        "设备绑定新增 / 改绑 / 批量软删除（复刻 P1 前页面门）",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/daily-video/device-control/",
        (),
        _DAILY_VIDEO_DEVICE_PAGES,
        "设备控制对话框：daily-video 与 daily-video-devices 两页共用（方案 §4.3 B）",
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/daily-video/",
        (),
        _codes("daily-video"),
        "每日发布全族（复刻 P1 前页面门）。含 executor* / executor-grants / "
        "controls / actions/reconcile / device-presence：方案 §4.2 原则 8 把 "
        "executor* 列入豁免，但这些路径 P1 前已有 page:daily-video 门，豁免会放宽"
        "既有授权，故保留（与「纯收紧」一致）",
    ),
    # ── 显式豁免：公开 / 插件 / 同步 worker / 运维 ────────────────────
    RoutePageRule(READ_METHODS, "/healthz", (), (), "豁免：存活探针（公开）"),
    RoutePageRule(READ_METHODS, "/endpoints", (), (), "豁免：运维路由索引（公开）"),
    RoutePageRule(
        READ_METHODS,
        "/openapi.json",
        (),
        (),
        "豁免：OpenAPI 文档（DocsAuthMiddleware 保护）",
    ),
    RoutePageRule(READ_METHODS, "/docs", (), (), "豁免：Swagger UI"),
    RoutePageRule(READ_METHODS, "/redoc", (), (), "豁免：ReDoc"),
    RoutePageRule(
        READ_METHODS, "/docs/oauth2-redirect", (), (), "豁免：Swagger OAuth 回调"
    ),
    RoutePageRule(
        ALL_METHODS, "/static/", (), (), "豁免：静态资源挂载（页面 chunk 本来公开）"
    ),
    RoutePageRule(
        ALL_METHODS,
        "/v2/auth/",
        (),
        (),
        "豁免：登录 / 登出 / 会话 / 改密（handler 自校验会话）",
    ),
    RoutePageRule(
        frozenset({"POST"}),
        "/v2/browser-security/reports",
        (),
        (),
        "豁免：浏览器 CSP 违规上报，无页面语义且仅记录脱敏日志",
    ),
    RoutePageRule(
        ALL_METHODS, "/v2/order-sync/", (), (), "豁免：order-data-sync 插件端点"
    ),
    RoutePageRule(
        ALL_METHODS, "/v2/alibaba-sync/", (), (), "豁免：alibaba-collector 插件端点"
    ),
    RoutePageRule(
        ALL_METHODS, "/v2/plugin/shops/", (), (), "豁免：插件店铺发现 / 遥测"
    ),
    RoutePageRule(
        ALL_METHODS, "/v2/analytics/sync/", (), (), "豁免：ads-data-sync 插件上传端点"
    ),
    RoutePageRule(
        ALL_METHODS, "/v2/fx/", (), (), "豁免：汇率缓存读取，无页面直接调用"
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/db/",
        (),
        (),
        "路由层豁免：目录、列详情和查询在处理器中按具体表检查业务页面权限",
    ),
    RoutePageRule(
        READ_METHODS, "/v2/llm-context", (), (), "豁免：LLM agent 自描述端点"
    ),
    RoutePageRule(
        ALL_METHODS, "/v2/spu-images", (), (), "豁免：SPU 图片预签名上传，无页面调用"
    ),
    RoutePageRule(ALL_METHODS, "/v2/spu-images/", (), (), "豁免：同上"),
    RoutePageRule(
        ALL_METHODS, "/v2/tiktok-shop/", (), (), "豁免：TikTok Shop 读透传，无页面调用"
    ),
    RoutePageRule(
        READ_METHODS,
        "/v2/frontend/bootstrap",
        (),
        (),
        "豁免（预留）：P2 上线的 bootstrap 接口，无页面语义（方案 §3.5）",
    ),
    RoutePageRule(
        ALL_METHODS, "/miaoshou/callback", (), (), "豁免：妙手回调（tier 侧已 exempt）"
    ),
)

MAPPED_RULES: tuple[RoutePageRule, ...] = tuple(rule for rule in RULES if rule.pages)
EXEMPT_RULES: tuple[RoutePageRule, ...] = tuple(rule for rule in RULES if not rule.pages)


def _validate() -> None:
    """Fail at import time on a typo'd page id or a rule without a reason."""

    for rule in RULES:
        if not rule.path.startswith("/"):
            raise ValueError(f"route_pages: path must be absolute: {rule.path!r}")
        if not rule.methods:
            raise ValueError(f"route_pages: rule without methods: {rule.path!r}")
        if not rule.note:
            raise ValueError(f"route_pages: rule without note: {rule.path!r}")
        for code in rule.pages:
            page_id = code.removeprefix("page:")
            if page_id not in PAGE_BY_ID:
                raise ValueError(
                    f"route_pages: unknown page id {page_id!r} in {rule.path!r}"
                )


_validate()


def _normalize_path(route_path: str) -> str:
    path = route_path.split("?", 1)[0]
    if len(path) > 1:
        path = path.rstrip("/")
    return path or "/"


def _normalize_method(method: str) -> str:
    upper = method.upper()
    # HEAD / OPTIONS 走与 GET 相同的读门；CORS 预检在 Auth 外层已被拦截。
    return "GET" if upper in {"HEAD", "OPTIONS"} else upper


def _specificity(rule: RoutePageRule, index: int) -> tuple[int, int, int, int]:
    return (
        0 if rule.query else 1,
        0 if not rule.path.endswith("/") else 1,
        -len(rule.path),
        index,
    )


_ORDERED_RULES: tuple[RoutePageRule, ...] = tuple(
    rule
    for _, rule in sorted(
        enumerate(RULES), key=lambda item: _specificity(item[1], item[0])
    )
)


def _matches(
    rule: RoutePageRule, method: str, path: str, query: Mapping[str, str]
) -> bool:
    if method not in rule.methods:
        return False
    if rule.path.endswith("/"):
        if not path.startswith(rule.path):
            return False
    elif path != rule.path:
        return False
    return all(query.get(key) == value for key, value in rule.query)


def classify(
    method: str, route_path: str, query: Mapping[str, str] | None = None
) -> RoutePageRule | None:
    """Return the most specific matching rule, or None when unmapped."""

    normalized_method = _normalize_method(method)
    path = _normalize_path(route_path)
    params: Mapping[str, str] = query if query is not None else {}
    for rule in _ORDERED_RULES:
        if _matches(rule, normalized_method, path, params):
            return rule
    return None


def page_requirement(
    method: str, route_path: str, query: Mapping[str, str] | None = None
) -> PageRequirement | None:
    """Resolve the page gate for one request.

    Table first (so P1 can widen device-control to any-of), then the legacy
    '/v2/pages/*' branch that stays in force until P4.
    """

    rule = classify(method, route_path, query)
    if rule is not None:
        if not rule.pages:
            return None
        return PageRequirement(
            pages=rule.pages,
            source="table",
            note=rule.note,
        )
    legacy = required_page_permissions(route_path)
    if legacy:
        return PageRequirement(
            pages=legacy,
            source="legacy",
            note="accounts.pages.required_page_permissions",
        )
    return None


def required_pages(
    method: str, route_path: str, query: Mapping[str, str] | None = None
) -> tuple[str, ...]:
    """any-of 页面权限点；空元组 = 无页面门（显式豁免或未映射）."""

    requirement = page_requirement(method, route_path, query)
    return requirement.pages if requirement is not None else ()
