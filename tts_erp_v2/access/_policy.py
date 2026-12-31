"""Route classification for the access policy module.

tier 门（API 档位）用一张规则表描述：按 ``RULES`` 的**声明顺序 first-match**，
命中即返回该规则的 ``min_role``；没有命中任何规则时返回 ``Role.READWRITE``
（未知路径的 fail-closed 默认值）。豁免路径用 ``min_role=None`` 显式写在表里。

规则语义
--------
- ``methods``：命中的方法集合（匹配前统一转大写）；``ANY_METHODS`` 空集合表示
  不限制方法，对应旧 if 链里没有方法条件的分支。
- ``path``：结尾 ``/`` 表示目录前缀（startswith）；结尾 ``*`` 表示裸前缀
  （startswith 去掉 ``*``，对应旧 if 链里不带结尾斜杠的 startswith 字面量，
  例如 ``/v2/users`` 也会命中有 ``/v2/usersX`` 前缀的路径）；否则精确匹配。
- ``allow_trailing_slash``：精确匹配时容忍结尾斜杠，等价于旧代码的
  ``path.rstrip("/") == 规则路径``。
- ``contains`` / ``suffixes``：附加的「路径必须包含 / 必须以…结尾」条件。
- ``note``：这条规则的业务理由。

同一路径的读/写分档写成相邻两条规则（读在前、任意方法兜底在后），求值顺序由
声明顺序表达，不再依靠集合并集里先后命中的隐式优先级。新增规则必须插在会被它
抢走的规则之前（first-match）。

本表只管 tier 门；页面门在 ``tts_erp_v2/accounts/route_pages.py`` 的 ``RULES``，
两者独立生效，同一条请求必须同时通过（方案 §4.2 原则 4）。
"""

from __future__ import annotations

from dataclasses import dataclass

from tts_erp_v2.access._types import Role

READ_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS"})
# 空集合 = 不限制方法（旧 if 链里没有方法条件的那些分支）。
ANY_METHODS: frozenset[str] = frozenset()
_GET: frozenset[str] = frozenset({"GET"})
_POST: frozenset[str] = frozenset({"POST"})
_PATCH: frozenset[str] = frozenset({"PATCH"})
_DELETE: frozenset[str] = frozenset({"DELETE"})
# Streamable HTTP 用 POST 做发现和只读工具调用。
_MCP_METHODS: frozenset[str] = frozenset({"POST", "GET", "HEAD"})


@dataclass(frozen=True, slots=True)
class TierRule:
    """一条「方法 + 路径（+ 包含/结尾）→ 最低角色」规则."""

    methods: frozenset[str]
    path: str
    min_role: Role | None
    contains: str = ""
    suffixes: tuple[str, ...] = ()
    allow_trailing_slash: bool = False
    note: str = ""


RULES: tuple[TierRule, ...] = (
    # ── 管理员下载 / Git（先于豁免与默认档位）───────────────────────────
    TierRule(
        ANY_METHODS,
        "/v2/pages/github-download",
        Role.ADMIN,
        allow_trailing_slash=True,
        note="管理员下载页（旧行为容忍结尾斜杠）",
    ),
    TierRule(ANY_METHODS, "/v2/github-downloads/", Role.ADMIN, note="管理员下载及 Git 令牌"),
    TierRule(ANY_METHODS, "/v2/github-git/", Role.ADMIN, note="Git 令牌与管理员下载同级"),
    # ── MCP ────────────────────────────────────────────────────────────
    TierRule(_MCP_METHODS, "/mcp", Role.READONLY, note="Streamable HTTP：POST 也用于只读工具调用"),
    # ── 1688 退款核对（只有 GET 只读）──────────────────────────────────
    TierRule(_GET, "/v2/alibaba/refunds", Role.READONLY, note="退款核对列表"),
    TierRule(_GET, "/v2/alibaba/refunds/", Role.READONLY, note="退款详情及日志"),
    # ── 公开 / 豁免（min_role=None）────────────────────────────────────
    TierRule(ANY_METHODS, "/healthz", None, note="存活探针（公开）"),
    TierRule(ANY_METHODS, "/endpoints", None, note="运维路由索引（公开）"),
    TierRule(ANY_METHODS, "/openapi.json", None, note="OpenAPI 文档（DocsAuthMiddleware 保护）"),
    TierRule(ANY_METHODS, "/docs", None, note="Swagger UI"),
    TierRule(ANY_METHODS, "/redoc", None, note="ReDoc"),
    TierRule(ANY_METHODS, "/docs/oauth2-redirect", None, note="Swagger OAuth 回调"),
    TierRule(ANY_METHODS, "/v2/auth/login", None, note="登录（handler 自校验凭据）"),
    TierRule(ANY_METHODS, "/v2/auth/logout", None, note="登出"),
    TierRule(ANY_METHODS, "/v2/auth/me", None, note="当前会话（handler 自校验会话 cookie）"),
    TierRule(ANY_METHODS, "/v2/browser-security/reports", None, note="浏览器 CSP 违规上报"),
    TierRule(ANY_METHODS, "/v2/oauth/tiktok/callback", None, note="公开 OAuth 回调"),
    # 旧集合里 "/static/" 既是精确条目又有 startswith("/static/")，两者都返回
    # None，这里收敛成一条前缀规则。
    TierRule(ANY_METHODS, "/static/", None, note="静态资源挂载（页面 chunk 本来就公开）"),
    # ── /v2/db：查询只读，写方法 readwrite（处理器再按具体表校验页面权限）──
    TierRule(READ_METHODS, "/v2/db/", Role.READONLY, note="目录 / 列详情 / 查询"),
    TierRule(ANY_METHODS, "/v2/db/", Role.READWRITE, note="其余方法"),
    # ── 同步插件端点（旧行为按不带斜杠的字面量做前缀匹配）────────────────
    TierRule(ANY_METHODS, "/v2/analytics/sync*", Role.READWRITE, note="ads-data-sync 插件上传"),
    TierRule(ANY_METHODS, "/v2/order-sync*", Role.READWRITE, note="order-data-sync 插件端点"),
    TierRule(ANY_METHODS, "/v2/alibaba-sync*", Role.READWRITE, note="alibaba-collector 插件端点"),
    # ── 采购助手供应商台账 ────────────────────────────────────────────
    TierRule(
        READ_METHODS,
        "/v2/buy-assistant/suppliers",
        Role.READONLY,
        allow_trailing_slash=True,
        note="查询只读（旧行为容忍结尾斜杠）",
    ),
    TierRule(
        ANY_METHODS,
        "/v2/buy-assistant/suppliers",
        Role.READWRITE,
        allow_trailing_slash=True,
        note="其余方法",
    ),
    # ── 视频质检 ──────────────────────────────────────────────────────
    TierRule(ANY_METHODS, "/v2/video-qc/nodes/", Role.ADMIN, note="边缘节点管理只给管理员"),
    TierRule(READ_METHODS, "/v2/video-qc/", Role.READONLY, note="质检查询"),
    TierRule(ANY_METHODS, "/v2/video-qc/", Role.READWRITE, note="质检写入"),
    # ── 售后管理页数据 API：查询只读；"已处理"人工标注为写操作（页面权限
    # 由 route_pages 的 page:after-sales 门约束）──────────────────────────
    TierRule(READ_METHODS, "/v2/after-sales/", Role.READONLY, note="售后案例列表 / 状态选项"),
    TierRule(ANY_METHODS, "/v2/after-sales/", Role.READWRITE, note="售后事件跟进与人工标注"),
    # ── 运行时配置 ────────────────────────────────────────────────────
    TierRule(ANY_METHODS, "/v2/pages/runtime-configs", Role.READWRITE, note="运行时配置页面写入口"),
    TierRule(ANY_METHODS, "/v2/config/runtime", Role.READWRITE, note="运行配置读写"),
    TierRule(ANY_METHODS, "/v2/config/runtime/", Role.READWRITE, note="运行配置读写子路径"),
    # ── 同步任务：POST 且路径含 /runs/ 且以审核动作结尾 → 管理员 ──────────
    TierRule(
        _POST,
        "/v2/admin/sync-jobs/",
        Role.ADMIN,
        contains="/runs/",
        suffixes=("/review", "/resolve", "/replay"),
        note="同步批次审核 / 裁决 / 重放",
    ),
    TierRule(ANY_METHODS, "/v2/admin/shops/", Role.READWRITE, note="店铺注册 / 资料更新"),
    TierRule(
        _POST,
        "/v2/admin/sync-jobs/",
        Role.READWRITE,
        suffixes=("/trigger",),
        note="手动触发批次",
    ),
    TierRule(_PATCH, "/v2/reporting/focused-spus/", Role.READWRITE, note="重点关注 SPU 写入"),
    TierRule(ANY_METHODS, "/miaoshou/callback*", None, note="妙手回调（公开）"),
    # ── 设备助手：注册两个接口先放开到 readwrite，其余管理只给管理员 ──────
    TierRule(_POST, "/v2/device-agents/register", Role.READWRITE, note="设备注册"),
    TierRule(_GET, "/v2/device-agents/register/shops", Role.READWRITE, note="注册可选店铺"),
    TierRule(ANY_METHODS, "/v2/device-agents", Role.ADMIN, note="设备助手管理"),
    TierRule(ANY_METHODS, "/v2/device-agents/", Role.ADMIN, note="设备助手管理子路径"),
    # ── 每日发布 ──────────────────────────────────────────────────────
    TierRule(ANY_METHODS, "/v2/daily-video/executor-grants*", Role.READWRITE, note="执行器授权"),
    TierRule(ANY_METHODS, "/v2/daily-video/controls*", Role.READWRITE, note="执行器控制"),
    TierRule(READ_METHODS, "/v2/daily-video/", Role.READONLY, note="每日发布查询"),
    TierRule(ANY_METHODS, "/v2/daily-video/", Role.READWRITE, note="每日发布写入"),
    # ── 采购价 / 人工成本导入：只有 POST 提档到 readwrite ──────────────────
    TierRule(_POST, "/v2/reporting/purchase-prices", Role.READWRITE, note="采购价写入"),
    TierRule(_POST, "/v2/reporting/purchase-prices/import", Role.READWRITE, note="采购价导入"),
    TierRule(
        _POST,
        "/v2/reporting/purchase-prices/import/preview",
        Role.READWRITE,
        note="采购价导入预览",
    ),
    TierRule(
        _POST,
        "/v2/reporting/purchase-prices/import/confirm",
        Role.READWRITE,
        note="采购价导入确认",
    ),
    TierRule(_POST, "/v2/reporting/manual-costs", Role.READWRITE, note="人工成本写入"),
    TierRule(_POST, "/v2/reporting/manual-costs/import", Role.READWRITE, note="人工成本导入"),
    TierRule(
        _POST,
        "/v2/reporting/manual-costs/import/preview",
        Role.READWRITE,
        note="人工成本导入预览",
    ),
    TierRule(
        _POST,
        "/v2/reporting/manual-costs/import/confirm",
        Role.READWRITE,
        note="人工成本导入确认",
    ),
    TierRule(
        _POST,
        "/v2/video-search/drive-link",
        Role.READWRITE,
        note="按单个作品创建 Drive 分享链接",
    ),
    # ── 插件端点 ──────────────────────────────────────────────────────
    TierRule(ANY_METHODS, "/v2/plugin/shops/", Role.READWRITE, note="插件店铺发现 / 遥测"),
    TierRule(ANY_METHODS, "/v2/intercept/configs*", Role.READWRITE, note="拦截配置列表读写"),
    TierRule(ANY_METHODS, "/v2/intercept/sync*", Role.READWRITE, note="拦截数据同步"),
    # ── SPU 图片 ──────────────────────────────────────────────────────
    TierRule(_POST, "/v2/spu-images/upload-url", Role.READWRITE, note="预签名上传地址"),
    TierRule(
        _POST,
        "/v2/spu-images/",
        Role.READWRITE,
        suffixes=("/confirm",),
        note="上传确认",
    ),
    TierRule(_DELETE, "/v2/spu-images/", Role.READWRITE, note="删除图片"),
    # ── 换装视频与媒体 ────────────────────────────────────────────────
    TierRule(READ_METHODS, "/v2/video-generation/", Role.READONLY, note="换装视频查询"),
    TierRule(ANY_METHODS, "/v2/video-generation/", Role.READWRITE, note="换装视频写入"),
    TierRule(READ_METHODS, "/v2/media/", Role.READONLY, note="媒体资产查询"),
    TierRule(ANY_METHODS, "/v2/media/", Role.READWRITE, note="媒体资产写入"),
    # 显式化用户/角色管理档位，避免依赖「未知路径默认 READWRITE」（方案 §4.3 B）。
    TierRule(ANY_METHODS, "/v2/users*", Role.READWRITE, note="用户管理"),
    TierRule(ANY_METHODS, "/v2/roles*", Role.READWRITE, note="角色管理"),
    # 财务中心只读：旧行为只有 GET 只读，其余方法落到后面的默认档位。
    TierRule(_GET, "/v2/finance/", Role.READONLY, note="财务中心只读查询"),
    # ── 只读精确路径 ──────────────────────────────────────────────────
    TierRule(ANY_METHODS, "/v2/llm-context", Role.READONLY, note="LLM agent 自描述端点"),
    TierRule(ANY_METHODS, "/v2/spu-images", Role.READONLY, note="SPU 图片读取"),
    TierRule(ANY_METHODS, "/v2/analytics/spu-roi", Role.READONLY, note="SPU ROI 主表"),
    TierRule(ANY_METHODS, "/v2/intercept/config", Role.READONLY, note="插件读取生效配置"),
    TierRule(ANY_METHODS, "/v2/intercept/requests/stats", Role.READONLY, note="拦截统计"),
    TierRule(ANY_METHODS, "/v2/oauth/tiktok/onboard", Role.READONLY, note="授权说明辅助页"),
    TierRule(ANY_METHODS, "/v2/oauth/tiktok/authorize", Role.READONLY, note="发起 TikTok 授权"),
    TierRule(ANY_METHODS, "/v2/video-search/seed", Role.READONLY, note="同款检索种子查询"),
    TierRule(ANY_METHODS, "/v2/video-search/thumbnail", Role.READONLY, note="同款检索原片缩略图"),
    TierRule(ANY_METHODS, "/v2/video-search/rank", Role.READONLY, note="同款检索反馈重排"),
    TierRule(ANY_METHODS, "/v2/video-search/upload", Role.READONLY, note="现场编码检索"),
    # P2 上线的 bootstrap 接口（方案 §3.5）：只读；页面门侧由 route_pages 显式豁免。
    TierRule(ANY_METHODS, "/v2/frontend/bootstrap", Role.READONLY, note="前端 bootstrap"),
    # 改自己的密码：任何登录用户可调（handler 自校验会话 cookie，
    # API key 凭据无会话 → 401）；不落入默认 ADMIN。
    TierRule(ANY_METHODS, "/v2/auth/change-password", Role.READONLY, note="改自己的密码"),
    # ── 只读前缀 ──────────────────────────────────────────────────────
    # 注意：旧只读前缀集合里的 "/v2/intercept/configs" 已删除。它是死条目：
    # 上面 "/v2/intercept/configs*" 的 readwrite 前缀规则对任何方法都先命中，
    # 只读那条分支永远不可达，删掉不改变任何 (method, path) 的判定。
    TierRule(ANY_METHODS, "/v2/commerce/", Role.READONLY, note="commerce 查询只读"),
    TierRule(ANY_METHODS, "/v2/reporting/", Role.READONLY, note="reporting 查询只读"),
    TierRule(ANY_METHODS, "/v2/fx/", Role.READONLY, note="汇率缓存读取"),
    TierRule(ANY_METHODS, "/v2/sync/", Role.READONLY, note="同步状态查询"),
    TierRule(ANY_METHODS, "/v2/pages/", Role.READONLY, note="页面文档路由"),
    TierRule(ANY_METHODS, "/v2/bi/", Role.READONLY, note="经营驾驶舱聚合读模型"),
    TierRule(ANY_METHODS, "/v2/spu-images/", Role.READONLY, note="SPU 图片读取（未被前面方法提档的）"),
    TierRule(ANY_METHODS, "/v2/config/", Role.READONLY, note="配置读取"),
    TierRule(ANY_METHODS, "/v2/tiktok-shop/", Role.READONLY, note="TikTok Shop 读透传"),
    TierRule(ANY_METHODS, "/v2/intercept/requests*", Role.READONLY, note="拦截记录查询"),
)


def _validate() -> None:
    """Fail at import time on a typo'd path or a rule without a reason."""

    for rule in RULES:
        if not rule.path.startswith("/"):
            raise ValueError(f"tier_policy: path must be absolute: {rule.path!r}")
        if not rule.note:
            raise ValueError(f"tier_policy: rule without note: {rule.path!r}")


_validate()


def _matches(rule: TierRule, method: str, path: str) -> bool:
    if rule.methods and method not in rule.methods:
        return False
    if rule.contains and rule.contains not in path:
        return False
    if rule.suffixes and not path.endswith(rule.suffixes):
        return False
    target = rule.path
    if target.endswith("*"):
        return path.startswith(target[:-1])
    if target.endswith("/"):
        return path.startswith(target)
    if rule.allow_trailing_slash:
        return path.rstrip("/") == target
    return path == target


def required_role(method: str, route_path: str) -> Role | None:
    """Return the minimum role for a route-relative path."""

    normalized_method = method.upper()
    path = route_path.split("?", 1)[0]
    for rule in RULES:
        if _matches(rule, normalized_method, path):
            return rule.min_role
    return Role.READWRITE
