# tts-erp External API Guide

This document is the **stable public API contract** for the tts-erp FastAPI
service. The live route list is available at `GET /endpoints`;
this document explains semantics, auth, and conventions.

> **2026-08-29 hard switch**: all legacy v1 endpoints — `/db/*`, `/orders/*`,
> `/finance/*`, `/sync/*`, `/token/*`, `/miaoshou/*` — were **deleted** and
> now return 404. This guide covers only the live v2 contract. The v1-era
> version of this document is in git history.

## GitHub 下载与 Git 只读拉取

管理员从 `/v2/pages/github-download` 进入。浏览器接口限登录的 admin 账号，
POST 需要 `X-Requested-With: tts-erp`。通用 API Key 不能调用。

- `POST /v2/github-downloads/resolve` 接受 `{"source":"Genymobile/scrcpy"}`、公开仓库网址、版本页或文件链接。
  返回 repository、tag 和 files。文件包含 name、可空的 size（字节）和一小时内有效的会话专用 ticket。
- `GET` 或 `HEAD /v2/github-downloads/files/{ticket}` 下载文件，支持单段 Range。单文件最多 512 MiB。
- `GET /v2/github-downloads/tokens` 列出本账号有效的 Git 令牌。POST 在同一路径签发 90 天令牌，仅返回一次明文。
  `POST /v2/github-downloads/tokens/{token_id}/revoke` 吊销令牌。账号失去 admin 权限后，授权缓存刷新即拒绝访问。
- Git HTTPS 远端为 `/v2/github-git/{owner}/{repo}.git`。仅接受 Basic 用户名 `git` 和专用令牌，
  支持 `GET info/refs?service=git-upload-pack` 和 `POST git-upload-pack`。每次数据响应上限 2 GiB。
  不支持推送、私有仓库、SSH、LFS 或改写子模块地址。浏览器 Cookie 与 Git 令牌分开校验。

## TL;DR — quick reference for agents

Use `https://chen.daqiangplatform.com/tts` as the production base URL. Nginx
preserves the `/tts` prefix when forwarding to `127.0.0.1:9878` on the production host (`85.189.59.112`).
For a developer's local instance, use its configured loopback base URL.
See the [deployment runbook](../ops/tts-erp.md#部署拓扑) for environment details.

Most ERP endpoints accept the credential types below. Some routes require a site user, a device credential or additional checks. The route role alone does not establish access. See [access rules](../design/access-policy-module.md).

- **Programmatic access (unchanged)** — an API key via
  `Authorization: Bearer <key>` or `X-API-Key: <key>` (Chrome extension,
  scripts, integrations).
- **Human / browser access** — username + password login that mints a
  server-side session cookie `tts_erp_session` (see
  [Browser session login](#browser-session-login)). The old browser API-key
  login (`POST /v2/auth/login` with `{"key": ...}`) has been **removed**.

| What you want | Endpoint | Role |
| --- | --- | --- |
| Service liveness / fingerprint | `GET /healthz` | public |
| Discover every route | `GET /endpoints` | public |
| Browser CSP violation reports | `POST /v2/browser-security/reports` | public，限制 16 KiB 并限流；只记录脱敏指令和来源，不保存原始报告或查询串 |
| Auto-generated schema | `GET /openapi.json`, `/docs`, `/redoc` | Exempt from ERP key checks. HTTP Basic Auth applies when both documentation credentials are configured. |
| LLM-oriented system + data dictionary | `GET /v2/llm-context` | readonly |
| MCP Streamable HTTP | `POST /mcp` | readonly — [ERP 会话或 API Key，按目标 GET 重新检查权限](../guides/mcp-server.md) |
| List queryable database tables | `GET /v2/db/tables` | readonly + 逐表授权，目录可搜索、分页；见[通用只读表查询](#通用只读表查询v2db)与 [MCP 服务器](../guides/mcp-server.md) |
| Describe one database table | `GET /v2/db/tables/{schema}/{table}` | readonly + 逐表授权，分页查看可读列 |
| Query one database table | `GET /v2/db/query/{schema}/{table}` | readonly — 单表等值过滤、排序、分页（默认 100 / 最大 500）；不支持 raw SQL 或写操作；见[通用只读表查询](#通用只读表查询v2db) |
| Register an Android device agent or list eligible shops | `POST /v2/device-agents/register`, `GET /v2/device-agents/register/shops` | **readwrite** or admin API key only. Existing seller scope applies. Agent administration still requires an admin session and device page access. |
| List shops (→ internal `shop_pk`) | `GET /v2/commerce/channel-accounts` | readonly |
| Look up shop by upstream shop_id | `GET /v2/commerce/channel-accounts/by-external/{shop_id}` | readonly — see [`docs/api/channel-accounts-by-external.md`](channel-accounts-by-external.md) |
| List / get TikTok products (SPU) | `GET /v2/commerce/channel-products[/{id}[/variants]]` | readonly |
| List / get orders (+ lines) | `GET /v2/commerce/sales-orders[/{id}[/lines]]` | readonly |
| TikTok Shop product detail (read-through) | `GET /v2/tiktok-shop/products/{product_id}` | readonly — see [`docs/api/tiktok-shop-get-product.md`](tiktok-shop-get-product.md) |
| Per-shop order aggregate | `GET /v2/commerce/channel-accounts/{id}/order-stats` | readonly |
| Advertising daily facts | `GET /v2/reporting/ad-daily` | readonly; includes persisted plugin facts regardless of shop OAuth authorization |
| Advertising filter metadata | `GET /v2/reporting/ad-daily/options` | readonly; registered TikTok shops (including zero-row shops) plus observed Sellers |
| Coverage / health snapshot | `GET /v2/reporting/coverage` | readonly |
| Active SPUs missing a cost | `GET /v2/reporting/missing-cost-products` | readonly |
| Search recent purchase prices | `GET /v2/reporting/purchase-prices` | readonly |
| Submit a purchase price | `POST /v2/reporting/purchase-prices` | readwrite |
| Import XLSX purchase prices | `POST /v2/reporting/purchase-prices/import` | readwrite |
| List focused SPUs for one shop | `GET /v2/reporting/focused-spus/{shop_pk}` | readonly |
| Add/remove focused SPUs | `PATCH /v2/reporting/focused-spus/{shop_pk}` | readwrite |
| Latest cached FX rates | `GET /v2/fx/latest` | readonly |
| Currency conversion (local, cached) | `GET /v2/fx/convert` | readonly |
| Operator console (HTML) | `GET /v2/pages/manual-costs` | readonly (browser → 302 login) |
| SPU 盈利看板主表 | `GET /v2/analytics/spu-roi` | readonly — 实现/接口见 [`../design/spu-profitability-technical-design.md`](../design/spu-profitability-technical-design.md)；业务公式/日期口径见 [`../business/spu-profitability.md`](../business/spu-profitability.md) |
| SPU 管理页面 (HTML) | `GET /v2/pages/spu-roi` | readonly (browser → 302 login) |
| 经营驾驶舱概览 | `GET /v2/bi/business`、`GET /v2/bi/roi-daily` | readonly，站点会话需 `page:bi-cockpit`。页面并行读取[经营趋势与 ROI](#经营驾驶舱概览) |
| 兼容聚合与店铺对比 | `GET /v2/bi/cockpit`、`GET /v2/bi/shop-comparison` | readonly。聚合窗口、Top SPU 和独立店铺对比见[驾驶舱设计](../design/bi-cockpit.md) |
| 经营驾驶舱未结清利润 | `GET /v2/bi/outstanding-profit` | readonly — [日末快照、批次选择与原订单核对](#经营驾驶舱未结清利润) |
| 重点关注旧书签 | `GET /v2/pages/focused-spus` | 已授权会话 307 转至统一 SPU 管理关注视图 |
| SPU image list / upload / delete | `GET /v2/spu-images`, `POST /v2/spu-images/upload-url`, `POST /v2/spu-images/{id}/confirm`, `DELETE /v2/spu-images/{id}` | readonly / readwrite |
| Media asset library | `GET /v2/media/assets[?kind=&status=&keyword=&tag=&digitalHumanId=&excludeDigitalHumanId=]`, `GET /v2/media/assets/tags`, `GET/PATCH/DELETE /v2/media/assets/{id}`, `POST /v2/media/assets/upload-url`, `POST /v2/media/assets/{id}/confirm` | readonly / readwrite |
| Media video captions | `POST /v2/media/assets/{id}/caption/upload-url`, `POST /v2/media/assets/{id}/caption/confirm` | readwrite；单份 WebVTT ≤1 MiB，读取资产返回 `captionUrl` / `captionLanguage` |
| RunningHub artifact captions | `POST /v2/runninghub/jobs/{jobId}/artifacts/{artifactId}/caption/upload-url`, `POST /v2/runninghub/jobs/{jobId}/artifacts/{artifactId}/caption/confirm` | readwrite；仅当前 attempt 的 `final` 成片，契约同 WebVTT 字幕 |
| Digital humans (personas) | `GET/POST /v2/media/digital-humans`, `GET/PATCH/DELETE /v2/media/digital-humans/{id}`, `POST /v2/media/digital-humans/{id}/assets`, `DELETE /v2/media/digital-humans/{id}/assets/{assetId}` | readonly / readwrite |
| Shared video packs | `GET/POST /v2/media/packs`, `GET /v2/media/packs/{id}`, ordered pack-video reads/reordering and persona-pack associations | readonly / readwrite |
| RunningHub outfit generation | `/v2/runninghub/*`, page `/v2/pages/runninghub` | session `page:runninghub`; GET readonly, all commands (含 config/account/workflow/reconciliation) readwrite; [protocol and recovery](runninghub.md) |
| Multi-provider video generation | `/v2/video-generation/*`, page `/v2/pages/video-generation` | session `page:video-generation`; GET readonly, commands readwrite；[workflow、GPU 预估与资源恢复](video-generation.md) |
| Media asset / digital human pages (HTML) | `GET /v2/pages/media-assets`, `GET /v2/pages/digital-humans` | readonly (browser → 302 login)；页面权限点 `page:media-assets` / `page:digital-humans` |
| Same-style video search | `POST /v2/video-search/upload`, `GET /v2/video-search/seed`, `POST /v2/video-search/rank`, page `GET /v2/pages/video-search` | readonly + `page:video-search`；上传 JPEG/PNG/WebP/MP4/WebM/MOV ≤64 MiB，选中后自动编码检索且不入库；[契约与冻结排序](../design/video-search-page.md) |
| Drive result thumbnail | `GET /v2/video-search/thumbnail?awemeId=<作品号>` | readonly + `page:video-search`；读取已回填 fileId 对应的 `thumbnailLink`，代理 JPEG/PNG/WebP ≤5 MiB；无映射或预览未生成返回 404 |
| Drive single-file share link | `POST /v2/video-search/drive-link` | readwrite + `page:video-search`；按单个作品读取已回填 fileId，点击后创建 `anyone/reader` 权限并返回 `driveUrl`、`permissionCreated` |
| Browser login / logout / whoami | `GET\|POST /v2/auth/login`, `POST /v2/auth/logout`, `GET /v2/auth/me` | public |
| Change own password | `POST /v2/auth/change-password` | session user (cookie) |
| User & role administration | `GET\|POST /v2/users`, `GET\|PATCH /v2/users/{id}`, `POST /v2/users/{id}/password`, `GET\|DELETE /v2/users/{id}/sessions[/{sessionId}]`, `GET\|POST /v2/roles`, `PATCH\|DELETE /v2/roles/{code}` | **readwrite** + `page:users` 权限点 |
| Intercept request statistics | `GET /v2/intercept/requests/stats` | readonly |
| Analytics coverage / dump ingest (Chrome ext) | `GET /v2/analytics/sync/coverage`, `POST /v2/analytics/sync/dumps`, `POST /v2/analytics/sync/today-runs[/{snapshotId}/complete]` | readwrite + scope |
| Order / logistics reconcile and dump ingest (Chrome ext) | `POST /v2/order-sync/{reconcile,has-data,dumps}` | readwrite + scope |
| alibaba-collector 1688 买家订单采集 dump ingest (Chrome ext) | `POST /v2/alibaba-sync/{has-data,dumps}` | readwrite |
| [财务中心](#财务中心) | `GET /v2/pages/finance`、`GET /v2/finance/*` | 站点会话，readonly 及以上并持有 `page:finance`。API key 单独访问被拒绝 |
| [售后管理](#售后管理) | `/v2/after-sales/*` | 读取 readonly，跟进 readwrite，站点会话需 `page:after-sales` |
| 1688 退款核对 | GET `/v2/alibaba/refunds`、`/detail`、`/logs`、`/reconciliation`（后三项为子路径） | 仅站点会话，readonly 及以上且有 `page:alibaba-refunds`，可见全部采购账号，拒绝 API key 和服务凭据 |
| Monitor 遥测 | `POST /v2/plugin/shops/{shop_id}/telemetry` | readwrite、店铺范围和 Monitor 登记，见 [ERP 转发至 Zabbix](../plugins/monitor/zabbix-monitor.md) |
| buy-assistant 支揽率供应商台账（1688 图搜页） | `GET\|POST /v2/buy-assistant/suppliers` | GET readonly；写 readwrite；全站共享一份台账 |
| Start TikTok seller authorization | `GET /v2/oauth/tiktok/authorize` | **readwrite** or above (handler-enforced) |
| TikTok OAuth redirect target (new-shop onboarding) | `GET /v2/oauth/tiktok/callback?code&state` | **public** — see [`docs/api/tiktok-shop-oauth.md`](tiktok-shop-oauth.md) |

店铺展示优先使用非空 `shop_alias`，否则使用 `account_name`。店铺接口继续分别返回这两个字段；广告明细/筛选的 `shop_name` 及盈利接口 `meta.fee.per_shop[].shop_name` 返回按此规则解析的展示名，广告店铺排序也采用该名称。

未指定 `stage` 的调用继续读取完整 overview，单店用 `GET /v2/analytics/spu-roi?shop_pk=...&profit_basis=model`，全部店铺用 `scope=all` 并省略 `shop_pk`。响应含 `items`、`total`、`totals`、预测与覆盖统计及 `meta`。

标准页在同一路径并发发送 `stage=forecast` 与 `stage=current`，均要求 `profit_basis=model`、同一 `batch`（16–64 字符的新随机查询标识）和相同店铺、日期、历史样本参数。仅支持单店或全部店铺，不与 `q`、重点关注或旧 table 视图组合。forecast 拥有只读事务，current 等待同一批次完成当前经营计算。预览不可用时前端仍可使用完整计算结果。

- `meta.forecast_pending=true` 时，`current_net_profit` 已就绪，预测金额为空，按预测利润排序时暂不出行。最终响应整页替换预览，禁止将当前净利润当作模型值。分阶段模式仅返回展示列、必要标识和行级质量，商品预测净利润取 `items[].net_profit`。
- `stage=rows` 复用批次，支持切换商品 ID、上下架、投广、排序与分页。汇总仍覆盖授权范围。批次按用户、授权店铺与日期隔离，每次重读校验授权，完成后最多保留 60 秒、每进程 16 批。失效时 rows 自动重算。点击查询（包括应用新商品 ID）换新标识，保证显式刷新读取最新数据。跨进程不共享缓存，多进程部署需要同批次粘性路由才能保证预览和复用。
- 新建批次仅在本次只读事务内使用 PostgreSQL 自定义执行计划，按实际商品范围和日期选择查询计划。翻页命中时无需重估。

完整 overview 兼容契约如下。

### SPU ROI 报表 V2

接口固定 V2 契约：`GET /v2/analytics/spu-roi?view=overview&profit_basis=model`，另选下表一组参数。`report_version=2` 仍可传入并为旧客户端保留，省略与传 2 等价，其他版本值返回 422。下表权限针对站点会话，另须满足店铺授权。

| 范围 | 追加参数 | 页面权限 | `totals` 统计对象 |
| --- | --- | --- | --- |
| 单店全店 | `shop_pk=7` | `page:spu-roi` | 该店完整经营范围，临时 `spu_ids` 只筛明细 |
| 单店关注 | `shop_pk=7&scope=focused` | `page:spu-roi` 或 `page:focused-spus` | 按当前完整关注名单回看指定日期 |
| 全部店铺 | `scope=all&focus=include` | `page:spu-roi` | 全部已授权 TikTok 店铺的经营数据，返回关注总数和星标 |
| 全部店铺关注 | `scope=all&focus=only` | `page:spu-roi` | 按各店当前关注名单汇总，保留无活动商品，使用完整 overview |

`spu_ids` 只用于单店全店，不得同时传 `q`。未知版本、冲突参数以及 `view=table` 返回 422；`profit_basis=model_projection` 仅用于 `scope=focused`，其他范围返回 422；`through_yesterday` 参数已于 2026-12-18 移除。完整示例见[请求与响应](../design/spu-profitability-technical-design.md)。

响应含 `items`、`total`、`totals` 与 `meta`。`meta.reportScope` 含 `version`、`kind`、`shopPk`（单店为字符串）、`focusedCount`、`baseCount`、`idleCount`、`emptyFocus`。跨店不传 `shop_pk`，范围的 `shopPk` 为 null。`focus` 仅用于 V2 跨店查询。传入后返回数字 `focusedCount`、布尔值 `items[].isFocused` 和所属店铺内部主键字符串 `items[].shopPk`。`include` 返回 `kind=all`，`only` 返回 `kind=focused` 且不支持 `stage`。省略 `focus` 时保留原跨店响应，关注数和星标为 null。明细另含 `hasActivity`。空关注清单返回 `items=[]`、`total=0`、`totals={}` 和 `emptyFocus=true`，无需估值。非空报表汇总另含 `returnRefundOrderCount` 与 `returnRefundRate`。

`current_net_profit` 是当前净利润。传 `profit_basis=model` 时，明细与汇总的 `net_profit` 和 `projected_net_profit` 是同一份[模型预测净利润](../business/spu-profitability.md#标准页的-v15-预测净利润)，以人民币四位小数字符串返回。用 `forecast_quality` 核对覆盖，有订单但全部缺估值时金额为 null，`profit_status=unavailable`。V2 当前利润排序用 `sort=current_net_profit`，预测排序用 `sort=net_profit`，均先排序再分页。30/90 天历史样本影响风险指标，不改变 V15 预计收支。

**版本参数。** `report_version` 已不切换契约：省略或传 `2` 都按 V2 返回，其他值 422。旧无版本兼容分支（旧 `page:spu-roi` 兼容契约、`view=table` 精简列表、无版本 `model_projection` 整店汇总）已于 2026-12-18 下线。仅有 `page:focused-spus` 的会话仍须显式传 `report_version=2&scope=focused` 才能通过访问规则。

SPU 盈利时间口径：`GET /v2/analytics/spu-roi` 的 `w_start` / `w_end` 以及共享盈利引擎的日级事实与预测固定使用越南时间（UTC+7），不受店铺 region 或跨店查询影响。非空概览响应在 `meta.window.timezone` 声明 `Asia/Ho_Chi_Minh`（旧统计投影已下线，V15 估值覆盖另查 `forecast_quality`）。日期边界转换为 UTC 半开区间，计算时间戳仍返回带时区的瞬时值。

> 旧统计投影已下线。V15 预测与历史样本指标按[盈利契约](../business/spu-profitability.md)分别解释，不要把所有 `projected_*` 字段一律当成空值。

Key gotchas (read these before writing code):

- **Filter by internal ids, not shop_id.** v2 list endpoints take
  `shop_pk` / `spu_pk` (internal bigint PKs).
  Resolve a TikTok `shop_id` once via
  `GET /v2/commerce/channel-accounts?platform=tiktok` →
  `shop_id`. Passing `?shop_id=` is **silently ignored**
  (FastAPI drops unknown query params) and you get an unfiltered list.
- **Pagination is `limit` + `offset` by default.** `/v2/db/query/{schema}/{table}`
  additionally supports `cursor` / `next_cursor` for keyset pagination on tables
  with a single-column primary key. `limit` is 1..500, default 100 (200 on
  `missing-cost-products`).
- **Money is a string.** `numeric(20,4)` columns serialize as JSON strings
  (`"1187324.0000"`) to avoid float drift — parse with a decimal type.
- **Timestamps are ISO-8601 UTC strings** (`timestamptz` in DB), e.g.
  `2026-08-30T13:33:37Z`.
- Cookie-authed mutations (browser session) must send
  `X-Requested-With: tts-erp` (CSRF guard). Header-key clients are exempt.

Minimal recipe — first call:

```bash
KEY=$(cat ~/.tts-erp-key)        # mint with: python3 api_keys.py create --role readonly --name agent-x
# resolve the shop's internal account id once
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/commerce/channel-accounts?platform=tiktok"
# → [{"id":314,"shop_id":"7494763368967603447",...}]
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/commerce/sales-orders?shop_pk=314&limit=2"
```

## Authentication

Two credential families share one authorization layer
(`tts_erp_v2/access/`, route → minimum role matrix `required_role()`):

1. **用户名 + 密码 → 服务端会话 cookie `tts_erp_session`**（人类操作者 / 浏览器）。
   登录、登出、会话管理见 [Browser session login](#browser-session-login)；
   设计基准 [`user-account-authz-design.md`](../design/user-account-authz-design.md)。
   会话用户的授权档位取其角色的 `api_tier`（`readonly|readwrite|admin`），
   走**同一张路由角色矩阵**；页面路由以及页面级 API（如 `/v2/daily-video*`、
   `/v2/runninghub*`、`/v2/video-generation*`）还要求对应的 `page:<id>` 权限点。
2. **API key（程序化访问，不变）** — `Authorization: Bearer <key>` 或
   `X-API-Key: <key>`，两 header 形态：

```http
Authorization: Bearer <your-api-key>
```

```http
X-API-Key: <your-api-key>
```

`Authorization` takes precedence if both are present. Keys are prefixed by
role (`ttserp_ro_…` readonly, `ttserp_rw_…` readwrite, `ttserp_admin_…`
admin). Roles are linearly ordered `readonly < readwrite < admin`; the
path classification lives in `tts_erp_v2.access` — unmatched paths default
to **readwrite**. Handler-level mutation gates consume the same typed
`AccessGrant`; middleware and handler role checks both enforce the resolved role.

The [generated endpoint list](_generated/endpoints.md) shows route policy only. Handler checks can require a higher tier (for example, TikTok authorization and sync job controls), a user session, or a scoped credential.

Public (API-key auth-exempt) paths: `/healthz`, `/endpoints`, `/openapi.json`,
`/docs`, `/redoc`, `/docs/oauth2-redirect`, `/v2/auth/login`,
`/v2/auth/logout`, `/v2/auth/me`, `/v2/oauth/tiktok/callback`, `/static/*`. Docs paths can still be protected
by `TTS_ERP_DOCS_USER` / `TTS_ERP_DOCS_PASSWORD`; classification uses the
route-relative path and therefore also covers `/tts/docs` deployments.

**Errors**:

- `401 missing bearer token` — no credential sent
- `401 invalid, disabled or expired api key` — credential not recognised
- `403 requires <role>` — key recognised but lacks the role for this path
- `403 requires page:<id>` — session user lacks the page permission point
  (page routes, the `/v2/users*` / `/v2/roles*` APIs, which map to
  `page:users`, and — since P1 — every data endpoint mapped in
  `tts_erp_v2/accounts/route_pages.py`); shared endpoints list every
  consuming page as **any-of**, so holding one listed point is enough;
  API keys do not carry page permissions. Session-only handlers still reject an API key even when its tier meets the route minimum.

Authentication and page permissions are always enforced. The retired
`TTS_ERP_AUTH_MODE` and `TTS_ERP_PAGE_GATE_MODE` variables are ignored, including
`off` and `shadow`; they cannot bypass middleware or handler role checks.
`/healthz` retains `auth_mode: "enforce"` as an observable compatibility field.
Enforced 401/403 requests, including browser 302 attempts, consume the shared
denied-request rate-limit budget before response presentation is selected.

Page permissions use the route mapping in `tts_erp_v2/accounts/route_pages.py`
and the existing page-document permissions. All mapped gates are enforced for
session users; shared endpoints accept any listed page permission. API-key
credentials continue to use the independent role matrix, without user page gates.

## Browser session login

（用户名 + 密码 → 服务端会话 cookie `tts_erp_session`）

For human operators the browser login is **username + password** backed by
server-side session records (`security.users` / `security.user_sessions`,
design: [`user-account-authz-design.md`](../design/user-account-authz-design.md)).
There is **no self-registration** — accounts are created by an admin via the
user management API/CLI. The old API-key browser login
(`POST /v2/auth/login` with `{"key": ...}`, HMAC cookie `tts_session`,
[`browser-login-design.md`](../archive/browser-login-design.md)) has been **removed**;
old-format cookies are treated as unauthenticated (no transition compatibility).

Programmatic access is unaffected: API keys (`Bearer` / `X-API-Key`) keep
working exactly as before. If a request carries both a session cookie and an
API key, the **cookie wins**; the API key is the fallback (curl / extension
scenarios).

### Auth endpoints (`/v2/auth/*`)

Request and response bodies are camelCase JSON; errors use the standard
`{"detail": "..."}` body (see [Error responses](#error-responses)). Successful
login/logout complete parsing + persistence (`2xx` per repo semantics).

| Method | Path | Auth | Request body | Response |
| --- | --- | --- | --- | --- |
| `GET` | `/v2/auth/login` | public | — (query `?next=`) | 200 login form (HTML). `next` is open-redirect-guarded (same-origin absolute path only), default `/v2/pages/dashboard` |
| `POST` | `/v2/auth/login` | public (IP rate-limited) | `{username, password, next?}` | 200 `{ok: true, username, displayName, role, pages}` + `Set-Cookie: tts_erp_session=...`；`role` = api_tier 文本，`pages` = 有效页面权限点 id 列表 |
| `POST` | `/v2/auth/logout` | public (idempotent) | — | 204；吊销服务端会话 + 清 cookie（同 Path） |
| `GET` | `/v2/auth/me` | public (handler self-checks cookie) | — | `{authenticated: false}` 或 `{authenticated: true, username, displayName, role, roles, pages}`（`role` = api_tier；吊销/禁用即时反映） |
| `POST` | `/v2/auth/change-password` | session user (cookie) | `{oldPassword, newPassword}` | `{ok: true}`；成功后吊销该用户**其他**会话 |

Login errors: `401 {"detail":"用户名或密码错误"}` (uniform message, no user
enumeration); `429 {"detail":"too many login attempts","retry_after_s":N}`
(IP sliding window, `TTS_ERP_LOGIN_RATE_LIMIT`, default 10/min);
`503 {"detail":"auth store unavailable: ..."}` (fail closed).
`change-password`: 401 `{"detail":"未登录"}` without a valid session;
400 `{"detail":...}` on wrong old password / password-policy violation.

### Session cookie `tts_erp_session`

- Opaque random token (`v2.`-prefixed); the DB stores only `sha256(token)`
  (`security.user_sessions`) — a DB leak does not leak usable sessions.
- Attributes: `HttpOnly; Secure; SameSite=Lax; Path=<root_path>` (production
  `/tts`, derived from `TTS_ERP_EXTERNAL_PREFIX`; never `Path=/`), host-only
  (no `Domain`). Logout deletes the cookie with the identical Path.
- TTL: `TTS_ERP_SESSION_TTL` (default 43200 s = 12 h, fixed expiry, no
  sliding renewal). `TTS_ERP_SESSION_SECURE=0` for local http dev.
- Lifecycle: logout revokes the current session; disabling a user revokes all
  of their sessions; password reset/change revokes the others; expiry is
  enforced per request (`revoked_at IS NULL AND expires_at > now()` plus
  `users.status = 'active'`).

Browser navigations (`Accept: text/html`) that fail auth get a **302** to
`/v2/auth/login?next=...` instead of a JSON 401. Cookie-authed
POST/DELETE requests must carry `X-Requested-With: tts-erp` (CSRF guard;
double-checked with `SameSite=Lax` + JSON-only write APIs + default-deny
CORS). HTML page routes additionally return a friendly **403 page** (not a
302) when the user is logged in but lacks the `page:<id>` permission point.

## Rate Limiting

Sliding-window per API key (or per session key-hash for cookie traffic).
Default: **100 requests per 60 seconds**, configurable via env
`TTS_ERP_RATE_LIMIT_PER_MIN`. Anonymous requests (public paths) pass
through unbucketed.

Over-quota responses:

```http
HTTP/1.1 429 Too Many Requests
Retry-After: 47
X-RateLimit-Limit: 100
X-RateLimit-Remaining: 0
Content-Type: application/json

{"detail":"rate limit exceeded: 100 req/60s per api key","retry_after_s":47}
```

## CORS

Default: browser access is limited to the signed production
`ads-data-sync` extension origin. To replace that allow-list or add a
managed browser client, set:

```dotenv
TTS_ERP_CORS_ALLOW_ORIGINS=chrome-extension://obpgdepgjmchplabmkoeboceddbmlbok,https://app.example.com
```

The analytics extension sends `Authorization`, `X-API-Key`, and `X-Request-Id`
headers; the server allows these headers during the CORS preflight. For
dev/internal deploys, `TTS_ERP_CORS_ALLOW_ORIGINS=wildcard` enables `*` — do
not use in production.

## Endpoints

> 端点清单（method / path / 角色 / 参数 / 请求体 / 状态码 / 响应模型字段）以
> [`_generated/endpoints.md`](_generated/endpoints.md) 为准：它由 `scripts/dump_api_contract.py`
> 从 `app.openapi()` 与 `access/_policy.py::required_role()` 生成，CI 校验一致性。
> 本节只保留生成物推不出来的语义、护栏、示例与退役说明。

### Commerce (`/v2/commerce/*`, all readonly GET)

All list endpoints accept `limit` (1..500, default 100) + `offset` (≥0).

| Endpoint | Extra query params | Returns |
| --- | --- | --- |
| `GET /v2/commerce/channel-accounts` | `platform` (e.g. `tiktok`) | list of `{id, platform, shop_id, account_name, shop_alias, region, seller_type, status, opened_date, credential_id, service_id, app_credentials_configured, synced_at}`；`shop_alias` 是人工维护的可空店铺别名，管理列表的 `q` 可搜索别名；响应头 `X-Total-Count` 是同一过滤条件下、分页前的店铺总数。`credential_id` 非空 = 已 OAuth 授权走 API 同步；`app_credentials_configured` 只表示 service_id 有可解析 App pair，不泄露 Secret |
| `GET /v2/commerce/channel-accounts/{shop_pk}` | — | one account; 404 if unknown |
| `GET /v2/commerce/channel-accounts/by-external/{shop_id}` | [`api/channel-accounts-by-external.md`](channel-accounts-by-external.md) | reverse-lookup by upstream shop_id; `?platform=tiktok` default; 404 if unknown |
| `GET /v2/commerce/channel-accounts/{shop_pk}/order-stats` | — | `{order_count, payment_amount_sum}` aggregate (0/0 when empty) |
| `GET /v2/commerce/channel-products` | `shop_pk`, `status`, `q`, `has_orders`, `missing_purchase_cost`; `sort` 为 `id`（默认）、`created_at`、`updated_at`、`unit_cost` 或 `status`，`order` 为 `asc`（默认）或 `desc` | SPU list: `{id, shop_pk, spu_id, title, status, unit_cost, currency, cost_method, source_created_at, source_updated_at}`；`unit_cost` 为统一生效采购价，唯一来源是 `procurement.manual_product_costs` 当前维护记录，`cost_method` 有价时为 `PURCHASE_PRICE`、缺价时为 `null`；`unit_cost` 排序使用生效采购价；`q` 在服务端对 `spu_id/title` 做大小写不敏感子串过滤；`missing_purchase_cost=true` 仅筛无生效采购价的 SPU（`missing_manual_cost` 为兼容别名）；`X-Total-Count` 返回分页前总数 |
| `GET /v2/commerce/channel-product-options` | required `shop_pk`; optional `q`, `spu_ids`, `limit` (1..100, default 50) | Bootstrap multi-select 的轻量 SPU 选项：`[{spu_id,title,status}]`。`q` 对 `spu_id/title` 做 ILIKE；`spu_ids` 按中英文逗号拆分后精确匹配，最多 100 个。 |
| `GET /v2/commerce/channel-products/{spu_pk}` | — | one SPU; 404 if unknown |
| `GET /v2/commerce/channel-products/{spu_pk}/variants` | — | SKU list: `{id, spu_pk, sku_id, seller_sku, variant_name}` |
| `GET /v2/commerce/sales-orders` | `shop_pk`, `status` | order list: `{id, shop_pk, order_id, status, currency, payment_amount, total_amount, order_time, order_modify_time, paid_at}` |
| `GET /v2/commerce/sales-orders/{order_pk}` | — | one order (internal id, **not** the TikTok `order_id`); 404 if unknown |
| `GET /v2/commerce/sales-orders/{order_pk}/lines` | — | order lines: `{id, order_pk, external_line_id, spu_pk, sku_pk, quantity, unit_price}` |

商品列表、商品详情和缺成本候选中的 `image_url` 为可选展示地址。没有镜像或当前部署缺少
MinIO 配置时返回 `null`，商品、成本和分页查询继续正常返回；上传接口仍要求完整的
MinIO 配置。`image_url=null` 不能用于推断缺图事实，候选的 `missing_photo` 仍由服务端
源数据判断。数据库及其他未预期错误不会转换成空列表。

Invalid MinIO endpoint settings and signing expiry outside 1–604800 seconds are also
configuration errors: optional image URLs become `null`, while upload operations still
require valid storage settings. Other query and processing errors remain failures.

### Reporting (`/v2/reporting/*`)

| Endpoint | Role | Query params / body |
| --- | --- | --- |
| `GET /v2/reporting/coverage` | readonly | — → `{total_spus, active_spus, costed_spus, missing_cost_spus}`；直接解析当前采购价，不依赖派生快照 |
| `GET /v2/reporting/missing-cost-products` | readonly | `shop_pk`, `limit` (default 200), `offset` → `{items: [{spu_pk, spu_id, title, shop_pk, missing_photo}], total_missing_photo}` |
| `GET /v2/reporting/purchase-prices` | readonly | `shop_pk`, `q`, `limit`, `offset` → `{total, items}`；`q` 在服务端过滤 `spu_id/title`，`total` 是过滤后、分页前的提交记录数 |
| `POST /v2/reporting/purchase-prices` | readwrite | body `{"spu_pk"?: int, "spu_id": str, "unit_cost": decimal>0, "currency": str(3 uppercase letters), "valid_from"?: datetime, "note"?: str}` → 201 `PurchasePriceOut`; new callers provide matching `spu_pk` / `spu_id`; external-only identity must be unambiguous; auto-closes the previous effective row for the SPU |
| `GET /v2/reporting/focused-spus/{shop_pk}` | readonly | `q`, `limit` (default 50), `offset` → `{shopPk, items:[{spuPk,spuId,title,status,createdAt,updatedAt}], total, matchedTotal, limit, offset}`；按 `updated_at DESC, spu_id ASC` 稳定排序 |
| `PATCH /v2/reporting/focused-spus/{shop_pk}` | readwrite | body `{"addSpuIds": [...], "removeSpuIds": [...]}`；单次最多 500 个 ID、整批原子校验、移除为软删除；返回有界 `{shopPk,total,addedSpuIds,removedSpuIds,changes}`。Cookie mutation 必须带 `X-Requested-With: tts-erp` |

`changes` 仅含实际变化的 `{spuId, active, updatedAt}`。单个反向操作可通过 `undoIfUpdatedAt` 原样传回时间戳，状态或时间不匹配返回 409 `FOCUSED_SPU_CHANGED`。重复增删不刷新更新时间。

Focused membership 按 `(shop_pk, spu_id)` 隔离；每店 active 关注总数没有业务上限。新增 ID 必须属于路径店铺；add/remove trim/去空/去重后重叠返回 422。详见 [关注名单与报表](../design/focused-spus.md)。

采购价由 `tts_erp_v2.reporting.purchase_cost` 统一解析：唯一来源是
`procurement.manual_product_costs` 当前维护记录（`valid_to IS NULL`）。
没有维护记录即为缺价，盈利解析回退 `40 CNY/件`。
列表、详情、缺价筛选和盈利解析共用这一生效规则。

`miaoshou.purchase_prices` 仅保留历史数据，不再参与任何定价；妙手
`miaoshou.purchase_price_clean` 定时任务已退役（从调度注册和任务实现移除，
认证调用触发或重新启用返回 404），详见[部署手册](../ops/tts-erp.md)。
商品 API 使用 `cost_method=PURCHASE_PRICE`，不再按维护记录的历史表名返回 `MANUAL_ENTRY`。
`/v2/reporting/manual-costs` 的 GET/POST 保留为 `/v2/reporting/purchase-prices`
的兼容别名。

2026-12-03：旧成本快照与粗毛利日报任务、重算实现及其 GET
`/v2/reporting/cost-snapshots`、`/v2/reporting/profit-daily` 接口已退役；
不保留兼容路由，认证调用返回 404。`coverage` 不再返回旧快照的
`calculation_version`。当前 SPU 盈利以 `/v2/analytics/spu-roi` 为准。
采购价维护、导入、缺价与覆盖率都直接读取生效价格，不需要等待定时任务。
两张旧派生物理表仅保留历史数据，不再有运行时代码或 ORM owner；本次不删除历史数据。

### Intercept statistics (`/v2/intercept/requests/stats`)

`GET /v2/intercept/requests/stats` 返回 `total_requests`、白名单/今日/错误计数，以及 `by_host`、`by_method`、`by_status`、`daily`。每个分布项由后端返回 `{label, count, percentage, host|method|status}`；`percentage` 是一位小数字符串，分母始终为完整时间范围内的 `total_requests`，即使 `by_host`/`by_status` 仅返回 Top 10 也不能改用可见 bucket 之和。

### FX rates (`/v2/fx/*`)

Cached exchange rates + local currency conversion. Backed by the
ExchangeRate-API Standard endpoint (Free plan = **1500 requests / month,
overage billed**), synced only by the `fx.sync` sync-worker job on the
upstream's own refresh cadence (`time_next_update_utc`) — a healthy install
makes **~1 upstream request/day** and **these handlers never dial upstream**;
all reads serve the local `fx.*` cache tables and conversion math runs
locally through the snapshot base as a bridge. Design / quota budget / ops:
[`fx-exchange-rates.md`](../design/fx-exchange-rates.md).

| Endpoint | Role | Query params |
| --- | --- | --- |
| `GET /v2/fx/latest` | readonly | `base_code` (default `USD`) → `{base_code, upstream_last_update, next_update_at, fetched_at, rate_count, stale, rates}` — `rates` maps every code to a **JSON string** rate (8 dp); `stale=true` means the cache is past the upstream refresh horizon (data ≈1 day old at most until fx.sync refetches). 404 when fx.sync has never fetched that base. |
| `GET /v2/fx/convert` | readonly | `amount`, `from_code`, `to_code`, `base_code?` (default `USD`) → `{base_code, upstream_last_update, next_update_at, stale, amount, from_code, to_code, rate, converted}` — 8-dp quantized Decimal strings. 400 on an uncached currency code; 404 when the base has no snapshot. |

```bash
# full USD-based rate map + freshness
curl -sS -H "X-API-Key: $TTS_ERP_RO_KEY" \
  "http://127.0.0.1:9877/v2/fx/latest"

# 100 CNY → USD at cached rates (no upstream call)
curl -sS -H "X-API-Key: $TTS_ERP_RO_KEY" \
  "http://127.0.0.1:9877/v2/fx/convert?amount=100&from_code=CNY&to_code=USD"
```

### Sync status (`/v2/sync/*`)

sync-worker 周期作业健康展示（dashboard「数据同步状态」卡片的数据源，2026-09-28 新增）。

| Endpoint | Role | Notes |
| --- | --- | --- |
| `GET /v2/sync/status` | readonly | → `{server_time, jobs: [{job_name, interval_seconds, last_run_at, last_finished_at, last_status, last_error, next_expected_at, lag_seconds, cycles_late, severity}]}`。周期取自 `sync_worker.registry.JOBS` 注册表（单一真相源），运行记录取自 `integration.sync_jobs`（tiktok 作业按 shop 扇出多行，按 job_name 聚合取最新一行）。红灯规则：`now - last_run_at >= cycleCritThreshold × interval_seconds` → `severity="crit"`；≥ `cycleWarnThreshold` 周期 `"warn"`；周期内 `"ok"`；从未运行或注册表外 job `"unknown"`。阈值读运行配置 `sync.status_lights.v1`（默认 2 / 1 个周期，2026-12-11 起）。只读、零上游外呼。 |
| `GET /v2/sync/freshness-overview` | readonly | [全局与分店判灯](../ops/analytics-sync.md#如何判断单店是否滞后)。AppShell 全局同步进度。广告消耗、广告状态、订单、售后与汇率分别判灯。可展开核对广告采集的店铺明细。时间和严重度由服务端返回。 |
| `GET /v2/sync/freshness?shop_pk=` | readonly | 单店四类同步时间，与全局进度的来源集合不同。→ `{server_time, shop_pk, shop_id, sources: [{key, label, synced_at, scope, basis, job_name, last_status, severity, detail, stale_48h}]}`，`sources` 固定为 `ads` / `orders` / `logistics` / `miaoshou`。广告：优先取已完成 T+0 轮次（`plugin.ad_sync_runs`）最大 `observed_at`，无轮次回退 `max(plugin.ad_daily.updated_at)`（`seller_id = shop_id`）。订单 / 物流：该店 `integration.sync_jobs` 中 `extra.shop_id` 归因的最近成功 `finished_at`（`tiktok.orders` / `tiktok.logistics`）；尚无归因行时回退 `integration.sync_cursors.updated_at`（`scope=shop_id`）。妙手：注册表内 `miaoshou.*` 最近一次成功，`scope="system"`。2026-12-04 起按最近同步时间判灯：订单 / 物流 / 妙手以 `server_time - synced_at > defaultStaleHours`（运行配置 `sync.status_lights.v1`，默认 48h，2026-12-11 起可配）判 `severity="crit"`；广告消耗用独立 2 小时阈值（2026-12-13 起 T+0 小时级同步）。阈值及以内为 `ok`；`synced_at=null` 为 `unknown`。`stale_48h` 字段保持字面 48 小时口径不变，且与各源 severity 阈值解耦：距最近同步超过 48h 才为 `true`（广告滞后 2~48h 时 `severity="crit"` 但 `stale_48h=false`）。不返回 `warn`，最近失败只反映在 `last_status` / `detail`，不改变颜色。未知 `shop_pk` 为 404。只读、零上游外呼。前端不得自行计算阈值，只按字段渲染颜色和滞后提醒；控制台 `/v2/sync/status` 仍按作业周期判灯（阈值同源配置）。 |
| `GET /v2/sync/jobs` | readwrite | 周期任务管理页的数据源：返回 `JOBS` 定义、`enabled` 启停状态、最近运行状态，以及可手动选择的 TikTok 店铺列表（保留 `account_name`，附带可空 `shop_alias` 供页面优先展示）。启停状态持久化在 `integration.sync_cursors` 的保留命名空间 `scheduler.job_controls`。 |
| `GET /v2/pages/sync-jobs` | readwrite | 定时任务管理 HTML 页面（侧边栏入口）。页面可查看任务；readwrite 会话可立即执行任务、切换周期启停。 |
| `GET /v2/admin/sync-jobs/{job_name}/runs` | readwrite | 仅对任务列表中 queued 为真的任务开放。按批次 ID 倒序，limit 默认 20，最大 100。将 next_cursor 用作下一页 cursor，空值表示末页。 |
| `GET /v2/admin/sync-jobs/{job_name}/runs/{run_id}` | readwrite | 按目标和尝试查看安全摘要。利润预测每次尝试的 forecast_run_ids 仅列出已有的 daily、intraday、shadow 业务 UUID，顶层 run_id 仍是队列号。任务与批次不匹配返回 404。运行中只能查看进度。 |
| `POST /v2/admin/sync-jobs/{job_name}/runs/{run_id}/review` | admin | 携带详情中的 claim_id（旧批次显式传 null）与 stop_evidence，把已核实停止的 running 转为 needs_review。 |
| `POST /v2/admin/sync-jobs/{job_name}/runs/{run_id}/resolve` | admin | 仅 needs_review。提交 claim_id、stop_evidence、audit_evidence、business_evidence、external_evidence、outcome（succeeded 或 failed）和 failures。确认终态不提交新批次。 |
| `POST /v2/admin/sync-jobs/{job_name}/runs/{run_id}/replay` | admin | 提交 claim_id、reason。仅对已人工确认全量失败的原批次创建一个关联批次，返回新 run_id 和 replay_of。三项操作均要求 Cookie CSRF，状态、领取标识冲突或执行仍活跃返回 409，任务不匹配返回 404。 |
| `POST /v2/admin/sync-jobs/{job_name}/runs/{run_id}/cancel` | readwrite | Cookie 请求需 CSRF 头。提交 reason（去除首尾空白后 1–300 字），仅排队中可取消。已取消返回原终态，其余状态 409。操作人与理由写入独立审计，不在详情公开。 |
| `PATCH /v2/admin/sync-jobs/{job_name}/enabled` | readwrite | body `{"enabled": false}`：启用/停用周期 tick。只影响 APScheduler 自动触发；手动触发仍可执行。Cookie mutation 必须带 `X-Requested-With: tts-erp`。 |
| `POST /v2/admin/sync-jobs/{job_name}/trigger` | readwrite | body 可选 `{"shop_id": "..."}`。TikTok 店铺级任务传 `shop_id` 时只跑该店，省略则按当前授权店铺 fan-out；系统级任务不接受 `shop_id`。返回 200 accepted。订单、商品、物流、售后、订单详情、财务、汇率、店铺费率、商品主图镜像、采购助手供应商过期软删除、原始数据冷归档和利润预测提交到 Worker，返回 run_id，同名活动批次或待核对返回 409。其余任务提交 API 后台，run_id 为空。最终运行结果异步写 `integration.sync_jobs`，调用方需稍后刷新状态查看。 |

```bash
curl -sS -H "X-API-Key: $TTS_ERP_RO_KEY" \
  "http://127.0.0.1:9877/v2/sync/status"
```

### Runtime configuration (`/v2/config/runtime/*`)

Enum mappings use the published runtime key `ui.enum_map.v1`, with payload
`{"entries":[{"enumType":"order_status","enumValue":"AWAITING_SHIPMENT","labelZh":"待发货","sortOrder":0}]}`.
The key requires its fixed Schema, rejects duplicate `(enumType, enumValue)` pairs,
and treats all text literally, including `secret://` strings. All mutation and
restore/rollback paths retain these checks. No legacy table fallback or dual writes.

| Enum mapping endpoint | Role | Contract |
| --- | --- | --- |
| `GET /v2/config/enum-map` | readonly | Only the published enum payload projected as `{enumType:{enumValue:labelZh}}`; missing/unpublished/invalid state returns 503. Explicit retirement or valid empty entries returns `{}`. |

Versioned JSON configuration with draft/publish/rollback and encrypted
`secret://` references. Full lifecycle contract:
[`runtime-config-management.md`](../ops/runtime-config-management.md).
Generic rollout is retired: no rollout/subject inputs or outputs, and the
snapshot returns each active published default payload/version. Retained
rollout columns keep their historical data and are not migrated or dropped.

| Endpoint | Role | Notes |
| --- | --- | --- |
| `GET /v2/config/runtime/items` | readwrite | Active published-state list only; never returns drafts or secret values. `?includeRetired=true` includes archived metadata. |
| `POST /v2/config/runtime/items` | readwrite | Creates a key, immutable JSON Schema and optional initial draft. |
| `GET /v2/config/runtime/items/{config_key}` | readwrite | Editor detail including draft and published reference payloads. |
| `PUT /v2/config/runtime/items/{config_key}/draft` | readwrite | Optimistic draft save; body contains `expectedDraftVersion` and `payload`. The database UPDATE rechecks the observed versions and active state; stale writers return `409`. |
| `POST /v2/config/runtime/items/{config_key}/preview` | readwrite | Read-only candidate validation. Requires `expectedDraftVersion`, explicitly present nullable `expectedPublishedVersion`, object `payload`; optional `sourceRevisionVersion`. Returns version-bound `hasChanges`, canonical `publishedText` (nullable) / `candidateText`, source and key. Does not save a draft or create revisions. |
| `POST /v2/config/runtime/items/{config_key}/publish` | readwrite | With `payload`, atomically validates and publishes that candidate; `expectedDraftVersion` and explicitly present nullable `expectedPublishedVersion` are required. Optional `sourceRevisionVersion` and `comment`. No intermediate draft commit. Without `payload`, preserves publishing the saved draft; an explicitly supplied published version is still checked. A conditional version/state UPDATE prevents concurrent draft/publication overwrites; reference locks serialize secret retirement; stale versions and unchanged candidates return `409`. |
| `GET /v2/config/runtime/items/{config_key}/revisions` | readwrite | Revision history. |
| `POST /v2/config/runtime/items/{config_key}/rollback` | readwrite | Republishes a historical revision as a higher version. |
| `POST /v2/config/runtime/items/{config_key}/{retire,restore}` | readwrite | Soft-retire or restore a key. Retired keys are absent from snapshots and cannot be edited/published. Restore is refused with `409` while the published payload references a secret that is retired or missing. |
| `GET /v2/config/runtime/snapshot` | readwrite | Each active published default payload/version with ETag; no `subject` or `rolloutRuleIndex`, and secret references stay redacted. |
| `GET /v2/config/runtime/secrets`, `PUT /v2/config/runtime/secrets/{name}` | readwrite | Fingerprint/reference metadata and encrypted write only; no secret plaintext read endpoint. `?includeRetired=true` includes archived metadata. |
| `POST /v2/config/runtime/secrets/{name}/{retire,restore}` | readwrite | Soft-retire or restore a secret. Retirement is refused while an active config or draft references it. |

Candidate preview/publication validation returns HTTP `422` with a controlled `detail.code`: `runtime_schema_invalid`, `runtime_business_invalid`, `runtime_secret_unavailable`, `runtime_source_rollout_invalid`, or `runtime_number_invalid`. Legacy saved-draft validation keeps string details. Retired rollout inputs are rejected; unrelated unknown publish metadata remains ignored for compatibility. Historical candidates validate original retained sidecars while allowing edits to obsolete payload content; HTTP never resolves secret plaintext. See the lifecycle document for request details and UI recovery behavior.

### Pages

| Endpoint | Role | Notes |
| --- | --- | --- |
| `GET /v2/pages/manual-costs` | readonly | React 采购工作台。查缺失成本、维护与导入采购价。未登录浏览器跳转登录页。 |
| `GET /v2/pages/spu-roi` | readonly | 统一入口。按授权开放全店经营和重点关注。没有日期偏好或指定日期时默认越南今天。 |
| `GET /v2/pages/bi-cockpit` | readonly + `page:bi-cockpit` | 默认最近 7 日，含越南今天。经营概览使用成对日期或全部时间，未结清利润另选收盘日与批次。原 `/v2/bi/cockpit` 的单边日期能力仅适用于兼容接口。 |
| `GET /v2/pages/focused-spus` | readonly | 旧书签以 307 跳到 `spu-roi?scope=focused`，保留部署前缀、店铺和日期。 |
| `GET /v2/pages/shops` | readonly | 店铺注册台。人工注册插件同步店铺（`commerce.shops` 补登记）；写入走 `POST /v2/admin/shops/register`（含 App Key/Secret 均 readwrite）；行内元信息编辑走 `PATCH /v2/admin/shops/{shop_pk}`；App pair 按 service_id 加密保存；「获取授权链接」按钮走 `GET /v2/oauth/tiktok/authorize?format=json`（readwrite）。 |
| `GET /v2/pages/sync-jobs` | readwrite | 定时任务管理页。读取 `/v2/sync/jobs`；readwrite 会话可调用 `/v2/admin/sync-jobs/{job_name}/trigger` 立即提交后台执行，也可调用 `/v2/admin/sync-jobs/{job_name}/enabled` 启停周期 tick。 |
| `GET /v2/pages/runtime-configs` | readwrite | 运行配置台：创建草稿、发布/恢复版本及加密 secret 引用。 |
| `GET /v2/pages/users` | readwrite + `page:users` | 用户管理页（用户 / 角色权限两页签），仅 `page:users` 权限点持有者可见可用；侧边栏入口同样按权限过滤。无权限 → 403 页面。 |

### User & role management (`/v2/users/*`, `/v2/roles/*`)

用户与角色管理 API（设计 `user-account-authz-design.md` §9.1）。**访问要求：**
路由矩阵未列路径默认 **readwrite** 档；会话用户还必须持有
`page:users` 权限点（预置角色中仅 `admin` 拥有），否则 `403 {"detail":"requires
page:users"}`。API key 凭证（readwrite 档）也可调用，不受页面权限点约束。护栏：
禁止禁用自己、禁止禁用/降权最后一个 admin、内置 `admin` 角色不可编辑/删除、
内置角色不可删除、写操作仅接受 `Content-Type: application/json`。

请求/响应均为 camelCase JSON；错误体 `{"detail": "..."}`；`2xx` = 解析与持久化
均成功（无副作用的裸 JSON 不套 envelope）。时间字段 ISO-8601 UTC。

| Method | Path | Request body / notes | Response |
| --- | --- | --- | --- |
| `GET` | `/v2/users` | — | `{users: [{id, username, displayName, status, roles, lastLoginAt, activeSessions}]}`（`status` ∈ `active\|disabled`，`roles` 为角色 code 数组） |
| `POST` | `/v2/users` | `{username, displayName, password, roles?}`；用户名规则 `^[a-z0-9][a-z0-9_.-]{1,31}$`（创建时小写归一化），密码需过密码策略（≥6 位且含大小写与数字） | 201 `{id, username}`；400 `{detail}`（重名/密码策略/角色不存在） |
| `GET` | `/v2/users/{id}` | — | `{id, username, displayName, status, roles, pages, apiTier, lastLoginAt}`（`pages` = 有效页面权限点并集）；404 `{detail}` |
| `PATCH` | `/v2/users/{id}` | `{displayName?, status?, roles?}` 任一（启用/禁用、换角色都走这里；禁用即吊销全部会话） | `{ok: true}`；400/404 `{detail}`（自禁用/最后一个 admin 护栏） |
| `POST` | `/v2/users/{id}/password` | `{newPassword}`；重置后吊销该用户全部会话 | `{ok: true}`；400/404 `{detail}` |
| `GET` | `/v2/users/{id}/sessions` | — | `{sessions: [{id, createdAt, expiresAt, lastSeenAt, revokedAt, ip, userAgent, active}]}`；404 `{detail}` |
| `DELETE` | `/v2/users/{id}/sessions/{sessionId}` | 吊销单个会话 | `{ok: true, revoked: 1}`；404 `{detail}` |
| `DELETE` | `/v2/users/{id}/sessions` | 吊销该用户**全部**会话 | `{ok: true, revoked: N}`；404 `{detail}` |
| `GET` | `/v2/roles` | — | `{roles: [{code, name, description, apiTier, isBuiltin, permissions, userCount}], allPermissions: [{code, label, group}]}`（`allPermissions` = 页面权限点目录，创建/编辑表单勾选清单） |
| `POST` | `/v2/roles` | `{code, name, apiTier, permissions?}`；`code` 规则 `^[a-z0-9][a-z0-9_-]{1,31}$`，`permissions` 为 `page:<id>` 数组；勾选写类页面时按 `PAGE_MIN_WRITE_TIER` 校验 `api_tier`（配置类页面至少 readwrite） | 201 `{code}`；400 `{detail}`（重名/未知权限点/tier 不足） |
| `PATCH` | `/v2/roles/{code}` | `{name?, apiTier?, permissions?}` 任一 | `{ok: true}`；400/404 `{detail}`（内置 admin 不可编辑） |
| `DELETE` | `/v2/roles/{code}` | 删除自定义角色 | `{ok: true}`；被用户引用/内置角色 → 400 `{detail}`；404 `{detail}` |

页面级权限点 `page:<id>` 与侧边栏页面一一对应（单一清单：
`tts_erp_v2/accounts/pages.py`）；`/v2/users*` 与 `/v2/roles*` 归属 `page:users`。
账号创建/密码重置的无 UI 入口见 CLI：`python -m tts_erp_v2.accounts.cli --help`
（`create-user` / `reset-password` / `create-role` 等，首次部署建首个 admin 用）。

### Operational (`/v2/admin/*`, handler-enforced roles)

| Endpoint | Role | Notes |
| --- | --- | --- |
| `POST /v2/admin/shops/register` | **readwrite** | 手工补录元数据；可配置本店 Service ID、App Key/Secret，秘密加密保存。未授权店铺仅在管理视图出现。 |
| `POST /v2/plugin/shops/discover` | **readwrite** | 登记当前绑定店铺；`sellerId` 即 `shop_id`，唯一键 upsert，仅补齐空名称/区域；需对应 seller scope。 |
| `GET /v2/plugin/shops/{shop_id}` | **readwrite** | 返回本店插件采集所需元数据；允许未授权店铺，需对应 seller scope。 |
| `PATCH /v2/admin/shops/{shop_pk}` | **readwrite** | 修改店铺别名（`shop_alias`，最多 200 字符，空白或 `null` 清除）、开店日期或本店 App 配置；平台名称和区域只读。App Key/Secret 成对更新，留空时保留旧值；Service 变更需有本店完整配置。 |

### SPU images (`/v2/spu-images/*`)

Presigned MinIO upload flow (server never proxies bytes; design:
[`procurement-ui-redesign.md`](../archive/procurement-ui-redesign.md)):

1. `POST /v2/spu-images/upload-url` (readwrite) — body
   `{"shop_pk", "spu_pk", "filename", "content_type", "size_bytes"≤8MiB}`
   → 201 `{image_id, object_key, upload_url, upload_expires_at, required_headers}`.
2. Browser PUTs the file to `upload_url` directly.
3. `POST /v2/spu-images/{image_id}/confirm` (readwrite) — server HEAD-verifies
   the object → `{status: "ready", url, ...}`; 409 `UPLOAD_NOT_FOUND` if the
   PUT never landed.
4. `GET /v2/spu-images?spu_pk=X` (readonly) — ready images with
   presigned GET URLs.
5. `DELETE /v2/spu-images/{image_id}` (readwrite) — soft-delete, 204,
   idempotent.

### Media assets and digital humans (`/v2/media/*`)

Global media asset library (images + videos) and digital humans (persona
records). The library is **global**: assets carry no shop partition, may stay
unattached, and may be referenced by several personas at once. Object bytes
never pass through this server — the browser PUTs straight to object storage
with a presigned URL. Design:
[`media-asset-library.md`](../design/media-asset-library.md).

1. `POST /v2/media/assets/upload-url` (readwrite) — body
   `{"filename", "contentType", "sizeBytes"}` with optional `tags: string[]`
   (default `[]`). Tags are stored with the staged ticket in the same transaction
   as upload URL signing; a signing failure leaves no ticket. `contentType` must be one of
   `image/jpeg|png|webp|gif` (≤20 MiB) or `video/mp4|webm|quicktime`
   (≤200 MiB); anything else → 400. → 201
   `{asset_id, object_key, upload_url, upload_expires_at, required_headers}`.
2. Browser PUTs the file to `upload_url` directly with `required_headers`.
3. `POST /v2/media/assets/{asset_id}/confirm` (readwrite) — server HEAD-verifies
   the object; a size mismatch → 409 `SIZE_MISMATCH`, a missing object → 409
   `UPLOAD_NOT_FOUND`. Success → `{status: "ready", url, ...}`. Reconfirming an
   already-ready ticket preserves the original `uploaded_at`. Preview signing
   is independent of the durable confirmation result.
4. `GET /v2/media/assets` (readonly) — optional `kind` (`image`/`video`),
   `status` (`awaiting_upload`/`ready`/`failed`), `keyword`, `tag`,
   `digitalHumanId` (linked to this persona), and
   `excludeDigitalHumanId` (unlinked to this persona), `packId` and `excludePackId` filters; returns
   `{items, total, limit, offset}`. `keyword` matches a literal substring in
   the filename, description, or a tag, ignoring case. Characters such as
   `%` and `_` match themselves. `tag` matches one complete normalized label
   and accepts saved labels of any length. Exclusions apply before both
   pagination and the total count. Each item includes server-calculated
   `usageCount`, counting references from undeleted personas, including archived
   personas. Asset metadata remains readable when MinIO
   is unconfigured. Preview URLs are nullable and only issued for ready assets.
   Upload URL generation and confirmation of a pending ticket return HTTP 503 when MinIO is unconfigured.
5. `GET/PATCH/DELETE /v2/media/assets/{asset_id}` — detail / metadata edit /
   soft-delete (204, idempotent; the stored object is removed best-effort).
   Single-asset DELETE is available to `readwrite` on production databases.
   DELETE returns 409 `ASSET_IN_USE` while a pack or any undeleted persona references the
   asset, including archived personas. Metadata, references, and object bytes
   are preserved. There is no force-delete option. Reference checking and
   deletion hold the asset's exclusive row lock, serializing concurrent links.
   Detail includes `used_by: [{digital_human_id, name, status}]` for current
   persona references, including archived personas, and matching `usageCount`.
   Persona references include pack membership and are deduplicated. They follow
   persona-list order (newest persona first). `usedByPacks` lists `{packId, name}`
   for all containing packs, including packs with no linked persona.
   In PATCH responses where usage has not been calculated,
   `usageCount` is null.
6. `GET/POST /v2/media/digital-humans` (readonly / readwrite) — list /
   create. List accepts optional `status=active|archived`. Returned
   `asset_ids` exclude soft-deleted assets.
7. `GET/PATCH/DELETE /v2/media/digital-humans/{digital_human_id}` — detail
   (including the referenced assets, each with its server-calculated
   `usageCount` including archived references) / edit / soft-delete. Embedded
   assets and `asset_ids` follow association-addition order; replaying an existing
   link keeps its position, and unlinking then reattaching appends it. Archiving via
   `status=archived` preserves the references and allows maintenance and
   restoration via `status=active`. Single-persona DELETE is available to
   `readwrite` on production databases and preserves the persona's assets.
8. `POST /v2/media/digital-humans/{id}/assets` — attach a ready asset
   (idempotent). New links to unconfirmed assets return 409 `ASSET_NOT_READY`.
   Existing links can be read, replayed, or detached.
   `DELETE /v2/media/digital-humans/{id}/assets/{asset_id}` — detach
   (idempotent).
9. `GET /v2/media/assets/tags` (readonly) — a deduplicated, sorted `string[]`
   of tags saved on ready, undeleted assets. Pending, failed, and soft-deleted
   assets contribute no candidates. This read does not create tag records.

### Shared video packs

- `GET /v2/media/packs` returns `{items, total, nextCursor}` with `{packId, name, videoCount, category, templateNumber}` items. Results are ordered by category, numeric template number, name, and ID. Optional `digitalHumanId`, `excludeDigitalHumanId`, `category`, or `keyword` scope the results. `GET /packs/categories` returns all distinct categories ordered by category name. Pass the prior opaque `nextCursor` to continue. `GET /packs/{packId}` returns the same item shape. Embedded assets expose their source packs as `usedByPacks`, each with `{packId, name, position}`.
- `POST /v2/media/packs` takes `{name, assetIds, creationToken, digitalHumanId?}` and returns 201. A UUID creation token identifies one logical create request. A replay returns the same pack. An optional persona is associated in the same transaction. Initial `assetIds` order becomes the pack's clip order.
- `GET /v2/media/packs/{packId}/videos` returns `{items, total}`; each item contains a 1-based `position` and the embedded asset with its preview fields. `POST /v2/media/packs/{packId}/videos` takes `{assetIds}` and returns the updated pack summary. Writes accept up to 200 IDs per request and only confirmed library videos. Repeated video IDs resolve to one membership; new videos append in request order. A pack is limited to 200 members; exceeding that total returns 422 `PACK_VIDEO_LIMIT_EXCEEDED`.
- `PUT /v2/media/packs/{packId}/videos/order` takes the complete current membership as `{assetIds}` and returns the same ordered list as GET. Missing, duplicate, additional, or omitted member IDs return 422 `PACK_ORDER_MEMBERS_REQUIRED` without changing the stored order.
- `DELETE /v2/media/packs/{packId}/videos/{assetId}` returns 204, removes membership, and compacts the remaining positions. The original asset stays in the library.
- `POST /v2/media/digital-humans/{id}/packs` takes `{packId}`. `DELETE /v2/media/digital-humans/{id}/packs/{packId}` returns 204 and detaches the pack. The shared pack and its videos stay in the library.
- Reads require readonly. Writes require readwrite and the existing cookie CSRF header. Persona details retain direct asset references by default. `includePackVideos=true` includes ready videos from linked packs with duplicate asset IDs removed.

Upload and metadata PATCH trim leading/trailing whitespace, collapse repeated
whitespace, remove empty labels, and deduplicate tags while preserving input
order. Reading and exact filtering apply the same normalization to historical
metadata using the same explicit Unicode whitespace set in Python and SQL,
independent of the database locale; labels are never truncated. Candidate tags
come from saved assets, so unsaved custom labels remain a client's local draft
until submission.

### LLM context

`GET /v2/llm-context` (readonly) — self-describing system + data dictionary
for LLM agents, generated from the live PG schema. `?format=md` (default)
returns `text/markdown`; `?format=json` returns
`{schema_version, generated_at, key_role, markdown, sections}`.

### 通用只读表查询（`/v2/db/*`）

目录、字段详情与直接查询按同一规则授权。内置 admin 和管理员 Key 可读非敏感业务表。普通会话按 [TABLE_RULES](../../tts_erp_v2/accounts/table_access.py) 对应的 ERP 页面权限、列清单和行条件读取。新表和未登记的表默认仅管理员可读。普通 Key 无个人页面权限，目录为空，查列和查询返回 404。权限过滤先于分页与计数。详细说明、MCP 工具、部署与客户端配置见 [`docs/guides/mcp-server.md`](../guides/mcp-server.md)。

| Endpoint | Role | Notes |
| --- | --- | --- |
| `GET /v2/db/tables` | readonly | `schema` 精确匹配，`q` 搜索表名或全名，均忽略大小写。按 schema、表名排序。`limit` 默认 50（1–100），`offset` 默认 0。返回 `{items: [{schema, table, column_count}], total, limit, offset, next_offset}`，最后一页 `next_offset=null`。MCP 始终分页。HTTP 完全不带参数时兼容旧版，返回所有可见表与可见列 `{items: [{schema, table, columns}], total}`。 |
| `GET /v2/db/tables/{schema}/{table}` | readonly | 字段详情 `{schema, table, columns: [{name, type, nullable, primary_key}], total, limit, offset, next_offset}`。默认每页 100 列，上限 100。 |
| `GET /v2/db/query/{schema}/{table}` | readonly | 查询单表，返回 `{schema, table, items, total, limit, offset, next_cursor}`。`limit` 默认 100（范围 1..500），`offset` 默认 0（≥0）；支持 `order_by`（可见列名）、`order`（`asc` 默认 / `desc`）、`cursor` 和 `include_total`。其余查询参数为列值等值过滤；不指定 `order_by` 时按主键列排序。 |

安全边界：

- 仅支持白名单内的单表查询、等值过滤、排序与分页；**不支持 raw SQL、任意表达式或任何写操作**。
- 排除 schema：`information_schema`、`public`、`pg_*`。
- 以下表被排除，不可列出或查询（返回 404）：`integration.credentials`、`integration.tiktok_app_credentials`、`security.api_keys`、`security.user_sessions`、`security.users`。
- 表名或列名含 `password`、`token`、`api_key`、`secret`、`credential`、`cipher`、`encrypted`、`cookie` 等敏感词的会被排除（大小写不敏感子串匹配）：敏感表整表不可见/不可查询；隐藏列同时从表元数据和查询结果中移除，也不能作为过滤或排序列（422）。
- 不可查询或不存在表返回 404；未知/隐藏过滤列、未知 `order_by`、非法列值、非法分页或 `order` 返回 422。
- `include_total=false` 跳过 `count(*)` 并返回 `total=null`，默认 `true` 保持原调用方契约。MCP 工具默认不统计总数。
- 具有可见单列主键和可无损往返标量排序的表可通过上一页 `next_cursor` 继续 keyset 分页；`cursor` 与非零 `offset` 互斥，游标绑定过滤和排序上下文。自定义排序以主键为 tie-breaker，NULL 排在最后。复合或缺少主键、隐藏主键、JSON/数组/bytea 等排序只支持 offset，显式使用游标返回 422。
- 元数据缓存 60 秒，每次请求重新检查权限。`/v2/llm-context` 的动态表目录只给管理员显示估算行数，响应为 `private, no-store, no-cache`。
- 凭证访问仍只通过 `tts_erp_v2/proxy/token_service.py`；该端点不提供解密或读取凭证的旁路。
- 金额（Decimal）沿用后端字符串格式，时间使用 ISO-8601 字符串；调用方不要在本地重算财务公式。

```bash
curl -sS -H "Authorization: Bearer $TTS_ERP_ADMIN_KEY" \
  "http://127.0.0.1:9877/v2/db/tables?schema=integration&q=sync&limit=10"

curl -sS -H "Authorization: Bearer $TTS_ERP_ADMIN_KEY" \
  "http://127.0.0.1:9877/v2/db/query/integration/sync_jobs?job_name=tiktok.orders&status=succeeded&order_by=started_at&order=desc&limit=20&include_total=false"

# 后续页使用上一页的 next_cursor，过滤和排序不变
curl -sS -H "Authorization: Bearer $TTS_ERP_ADMIN_KEY" \
  "http://127.0.0.1:9877/v2/db/query/integration/sync_jobs?job_name=tiktok.orders&status=succeeded&order_by=started_at&order=desc&limit=20&include_total=false&cursor=$NEXT_CURSOR"
```

### TikTok Shop Partner API read-through (`/v2/tiktok-shop/*`)

Live, **uncached** pass-throughs to the TikTok Shop Partner API
documented in `tts-partner-api-docs/`. Each call resolves the seller's
token via `proxy/token_service.load_credentials()` and then resolves the
issuing `service_id` to its encrypted App Key/App Secret pair before signing
(`shop_pk` → `shop_id` → token + shop_cipher + issuing service_id).

| Endpoint | Spec | Upstream | Required upstream scope |
| --- | --- | --- | --- |
| `GET /v2/tiktok-shop/products/{product_id}` | [`api/tiktok-shop-get-product.md`](tiktok-shop-get-product.md) | `GET /product/202309/products/{product_id}` | `seller.product.basic` |

The other 7 Partner API product-domain GETs in `tts-partner-api-docs/`
(Listing Prerequisites / Categories / Attributes / Brands / Category
Rules / Image Translation Tasks / Submission Records) are deferred to
separate work items — same proxy + router pattern.

### Analytics — SPU 盈利导航 (`/v2/analytics/spu-roi*`)

SPU 盈利主端点是稳定的 readonly API（行内盈利查证面板及其四个懒加载钻取端点已于 2026-12-08 删除）。完整的当前实现、目标契约、字段矩阵、示例、页面交互、快照、预测隔离和验收要求集中在 [`docs/design/spu-profitability-technical-design.md`](../design/spu-profitability-technical-design.md)；业务公式和日期口径唯一来源是 [`docs/business/spu-profitability.md`](../business/spu-profitability.md)。本节只保留全局导航，避免在 API 总览中维护第二套盈利契约。

| Endpoint | Role | Purpose |
| --- | --- | --- |
| `GET /v2/analytics/spu-roi` | readonly | SPU 盈利主表、完整范围 `totals` 与 meta。支持 `scope=all`（省略 `shop_pk`）查询全部授权店铺，经营日期和预测窗口统一使用越南时间（`Asia/Ho_Chi_Minh`），与单店查询保持一致。默认明细查询不限制商品状态（含精确 `spu_ids`、搜索与关注范围）；`listed_only=true` 才只返回 ACTIVATE（已上架），`delisted_only=true` 只返回下架白名单（含 SELLER_DEACTIVATED），两者互斥。不再接受 `include_all` / `fee_rate` 作为查询条件；默认活动范围排除无活动商品，精确 `spu_ids` 与关注范围保留无活动商品，费率统一使用店铺实测 / 基线。带 `shop_pk` 时同一响应额外返回件数加权的 `items[].priceStats`/`priceCoverage` 与 `totals.priceStats`/`totals.priceCoverage`（采购/原价/实付 × 均值/中位数，CNY 四位小数或 `null`），并接受六个独立排序标识 `purchasePriceMean`、`purchasePriceMedian`、`originalSalePriceMean`、`originalSalePriceMedian`、`paidPriceMean`、`paidPriceMedian`；契约见 [`../design/spu-price-statistics.md`](../design/spu-price-statistics.md)。每行另附当前广告投放状态 `ad_delivery`：`code` ∈ `active`（投放中）/`inactive`（未投放）/`unobserved`（尚未同步）/`none`（无投放记录），含 `activeCampaignCount`、`linkedCampaignCount`、`observedCampaignCount`、`detail`、`observedAt`、`isStale`；这是与报表日期窗口无关的当前态，campaign→SPU 链接取 ad_daily 每个完整归属键的最新日报商品状态，`excluded` 的链接不计入在投，per-campaign 状态解释唯一出口为 `campaign_status_view`。查询参数 `ad_delivery`（`all` 默认 / `active` 只看投放中 / `inactive` 看其余全部）只收窄明细行与明细总数，不改变[所选经营范围](#spu-roi-报表-v2)的 `totals` |
| `GET /v2/pages/spu-roi` | readonly HTML | 统一经营与关注视图 |
| `GET /v2/pages/focused-spus` | 307 | 已授权的旧入口跳转至重点关注视图 |

主端点的 `totals` 返回完整入选范围的 `net_revenue`（当前净收入）和
`cogs_total`（总采购成本），均为 CNY 四位小数字符串，不受分页影响；
空范围为 `"0.0000"`。`strict_full_loss_cost` 是总采购成本的其中项。
字段矩阵见 [技术契约的响应说明](../design/spu-profitability-technical-design.md)，
成本口径与示例见 [业务 §5.4](../business/spu-profitability.md#54-当前成本利润与-roi)。

鉴权沿用本文件前文的 readonly 角色矩阵、API key/session 方式、限流和标准错误；盈利 GET 不写入数据。`/v2/analytics/sync/*` 是 Chrome 扩展 ingest 的另一组 readwrite+scope API，不属于盈利查询契约。

### 财务中心

`GET /v2/pages/finance` 和 `GET /v2/finance/*` 仅接受 readonly 及以上且持有 `page:finance` 的站点会话。[处理器](../../tts_erp_v2/api/v2/finance.py)要求用户身份，单独使用 API key 返回 403。该权限覆盖全部仍具平台授权的 TikTok 店铺。页面默认查询包含今天的最近七天，可选「全部」；手工日期由「查询」应用，快捷日期点击即应用，相同条件也可重复查询。跨日期定位使用 `GET /v2/finance/lookup` API，页面不单独提供查单入口。参数与响应字段见[生成的端点清单](_generated/endpoints.md)。

| GET 子路径 | 查询目的 |
| --- | --- |
| `bootstrap`、`overview` | 筛选项与概览 |
| `lookup`、`orders`、`order` | 跨日期定位、订单列表与明细 |
| `transactions`、`transaction`、`components` | 交易及费用构成 |
| `statements`、`statement`、`payouts`、`payout` | 账单与打款列表、详情 |

调用时先取 `bootstrap`，后续读取复用其 `as_of`。自定义日期最多 93 天。`all_time=true` 时省略 `start` 和 `end`。财务中心读取 `finance_next`，金额由服务端换算为人民币。不同报表的日期轴、账单修订与经营报表读源见[财务直查与并行核对](../design/finance-direct.md)。

上游账单列表仍用 `GET /finance/202309/statements`，明细改用 `GET /finance/202501/statements/{statement_id}/statement_transactions`，逐页读取 `data.transactions`。每页账单号和币种须与账单一致，`data.status` 须为 `SETTLED`。按原币核对账单 `settlement_amount`、每页 `data.total_settlement_amount` 和全部明细 `settlement_amount` 之和，三者须相等。交易 ID 不得重复，总笔数须与每页 `data.total_count` 一致。非零账单不得返回空明细。

范围查询使用显式父级参数：`statements` 接受 `payout_id`；`orders`、`transactions`、`components` 接受 `payout_id` 或 `statement_id`。父级参数必须搭配 `shop_pk`，两个父级参数互斥；缺少店铺或参数冲突返回 422，店铺不可见返回 404，合法范围无子记录返回空列表。父级条件与日期、币种、状态、搜索、排序及分页组合生效，范围内元信息也按同一条件计算。具体页面联动见[范围联动](../design/finance-direct.md#打款与账单范围联动)。

账单详情中 `statementId` 指向保留交易明细的账单，`aliasId` 是归并的运费单列账单号，未归并时为 null。两个编号都可查，金额只计一次。归并限财务中心，详见[归并条件](../design/finance-direct.md#运费分列期间的账单核对)。

### 售后管理

`GET /v2/pages/after-sales` 默认进入异常监控。`GET /v2/after-sales/cohorts` 与 `GET /v2/after-sales/cohorts/evidence` 分别查询签收批次与证据。查看需要售后页权限，跟进还需 readwrite。签收统计先按店判断订单、物流和售后来源，再按实际参与店铺计算共同水位。提醒规则和切换条件见[售后运维](../ops/after-sales-v2.md)。

#### 售后签收统计覆盖范围

`GET /v2/after-sales/shops` 默认返回有授权的店铺。加 `includeCohortStatus=true` 时返回 `shops` 和 `readyShopPks`，后者只包含 `READY` 店铺。全店签收批次缺少水位时可切换单店，清除原截止日与 SPU，核对该店最新成熟窗口。

核对 `watermark.coverage` 的 `mode`、`authorizedCount`、`includedCount`、`includedShopPks` 和 `shops`。全店选择覆盖授权店铺，实际进入签收统计的范围由数据完整性决定。申请监控仍保留授权集合。

| 模式 | 签收批次如何解释 |
| --- | --- |
| `FULL` | 授权范围全部新鲜 |
| `PARTIAL` | 仅纳入新鲜店，返回 `PARTIAL_COVERAGE` 警告。不能当作全部店铺的统计 |
| `HISTORICAL` | 没有新鲜店，仅返回有完整历史的店，`stale=true`。仅用于查看历史 |
| `UNAVAILABLE` | 列表无可用水位，返回 HTTP 503，响应保留 `detail` 并附 `watermark` |

每店包含 `shopPk`、`state`、`completeThrough`、`sourceTimes`、`missingSources`、`staleSources`、`failedSources` 和 `logistics`。三路键为 `orders`、`after_sales`、`logistics`。来源时间为带时区时间或 null。任一缺失或无效时为 `MISSING`，否则超过 30 分钟或存在未恢复失败时为 `STALE`，其余为 `READY`。物流更新中标记不改变 `revision`。

证据请求须带目标 `shopPk`、原 `revision`、`signedTo` 和相同的 `days`、`metric`，用 `period=current` 或 `baseline` 区分本期与基线。从全店列表进入证据时加 `allScope=true`。店铺不再参与或快照已变时返回 409 `SNAPSHOT_CHANGED`，先刷新列表。列表本身不接受 `allScope=true`。

### 已退役：SPU 利润劣化告警

2026-12-11 按用户要求删除菜单、页面、专用 API、比较与旧 evaluator/job/config 处理代码。
`/v2/pages/spu-profit-deterioration` 与 `/v2/analytics/spu-profit-deterioration` 不再注册；
已认证请求返回 404。SPU ROI 与经营驾驶舱继续使用统一盈利引擎。
旧告警表、历史配置及权限记录保留，本次无数据库清理或删除迁移。

### Analytics Sync (`/v2/analytics/sync/*`)

广告扩展使用[采集协议](dumps-data-contract.md#6-广告消耗ad-域)。接口要求 `readwrite` 及相应的卖家和广告主授权。

#### `GET /v2/analytics/sync/coverage`

批量 coverage 查询（方案 B）：一次返回所有 campaign 的日级覆盖数据。

Auth：**readwrite** + per-seller scope grant（同 `/dumps`）。

Query parameters（类型与必填以生成物为准；下表只补充生成物里没有的校验与行为）：

| name | type | notes |
| --- | --- | --- |
| `sellerId` | string | required, ≤ 128 chars |
| `advertiserId` | string | required, ≤ 128 chars |
| `endpoint` | string | required；必须在 dump 白名单（见下） |
| `kind` | string | required；仅 `daily` |
| `startDay` / `endDay` | date | `kind=daily` 时必带，`YYYY-MM-DD`；`startDay` ≤ `endDay` |
| `campaignId` | string[] | optional；可重复传入本轮完整计划集合。服务端会为没有任何覆盖的计划返回空 `coveredPeriods`，避免冷启动计划被误判为响应缺失 |

`endpoint` 白名单（同 `/dumps`）：

- `/oec_ads/shopping/v1/oec/stat/post_product_list` → `productAnalyses`
- `/oec_ads/shopping/v1/oec/stat/post_session_list` → `sessionAnalyses`（未启用，不在服务端白名单内）
- `/oec_ads/shopping/v1/oec/stat/campaign_opt_log_list` → `campaignChangeLogs`

响应示例（`kind=daily`）：

```json
{
  "code": 0,
  "requestId": "req-…",
  "data": {
    "kind": "daily",
    "endpoint": "/oec_ads/…/post_product_list",
    "storageKey": "productAnalyses",
    "startDay": "2026-01-01",
    "endDay": "2026-10-08",
    "totalRequested": 281,
    "campaigns": {
      "campaign-1": {
        "coveredPeriods": ["2026-01-01", "2026-01-02", "..."],
        "totalCovered": 280
      },
      "campaign-2": {
        "coveredPeriods": ["2026-03-15", "2026-03-16", "..."],
        "totalCovered": 207
      }
    }
  }
}
```


#### `POST /v2/analytics/sync/dumps`

当前只支持 `protocolVersion: 4`，一次请求上传一页原始 HTTP 交换（总 body ≤ 2 MB）。
身份沿用 `readwrite + seller/advertiser scope`，2xx 代表约定的处理与持久化已完成。

| `dump.kind` | 必填标识 | 写入目标 |
| --- | --- | --- |
| `daily` | `campaignId`, `day`, `rows` | 商品指标写 `plugin.ad_daily`，同事务归档原始响应 |
| `today` | `snapshotId`, `campaignId`, `day`, `rows`, `chunkIndex/chunkCount` | 当天滚动观察写 `plugin.ad_daily`；大计划分片先写 `plugin.ad_sync_snapshot_parts`，收齐组装后生效，同事务归档原始响应。缺 `snapshotId` 返回 400 `SCHEMA_INVALID` |
| `campaignSnapshot` | `snapshotId`, `page`, `pageCount`, `rows` | 当前计划状态写 `plugin.ad_campaigns`，同事务归档；无单一 `campaignId/day` |

所有分支携带 `endpoint`, `method`, `request`, `response`, 带时区的 `createdAt`，
顶层携带 `scope: {sellerId,advertiserId}`，可带 `requestId`。`daily` 的计划操作日志 endpoint 仍由
现有日志解析器处理，不向商品费用表写入伪造行。历史费用按自然键 upsert，支持
延迟归因校准；当前计划状态有独立的采集时间单调保护，不依赖费用 coverage。

`daily/today` 以 `observed_at` 防止旧观察回写。商品 daily Coverage 只统计
`source_kind='daily'`，因此 T+0 不会替代次日 T-1 校准。相同快照重放不推进数据
新鲜度；相同 `snapshotId` 不同完整内容返回 `422 / SNAPSHOT_CONFLICT`。
未组装分片返回 `storage='plugin.ad_sync_snapshot_parts'`、`assembled=false`，
完整快照返回 `storage='plugin.ad_daily'`、`assembled=true`。不同 `snapshotId` 的过期观察仅归档 raw 时，无论单片或多片都返回 `storage='plugin.ad_raw_log'`、`assembled=false`、`applied=false`；旧轮次随即终止并由插件以新 `snapshotId` 重新采集。相同快照的合法重放仍返回完整快照回执，不表示计划快照已生效或旧轮次可完成。T+0 交付必须校验
这些字段后才 ack，旧服务端只归档 raw 的 2xx 不代表实时指标已生效。

`POST /v2/analytics/sync/today-runs` 登记 scope/day 轮次及 `selectedCampaignIds`，
`POST /v2/analytics/sync/today-runs/{snapshotId}/complete` 在全部选中计划的完整
快照到齐后完成轮次。空选中集合表示完整列表已读取且无需商品明细，也可完成；
缺计划返回 `RUN_INCOMPLETE`。业务新鲜度按 completed 轮次的最大 `observed_at`
判断，完整设计见 [广告 T+0 小时级同步](../design/ads-t0-hourly-sync.md)。

`campaignSnapshot` 是 v4 的新增兼容分支，完整请求、校验、状态映射和发布顺序见
[广告计划状态契约](dumps-data-contract.md#广告计划当前状态快照protocol-v4-扩展2026-11-29)。
源计划列表 `post_campaign_list` / `_v2` 每 10 分钟刷新；不因零消耗、停投或
历史费用已覆盖而跳过。不存在按缺失计划推断结束/删除的逻辑。

计划快照成功响应：

```json
{"code":0,"requestId":"req-…","data":{"kind":"campaignSnapshot"}}
```

无状态观察时，广告日明细和 SPU 广告明细的 `campaignStatus=null`；否则返回
`code,label,detail,observedAt,receivedAt,isStale,rawPrimaryStatus,rawStatus,rawOptStatus`。
状态始终表示当前观察，不表示费用日期的历史状态；超过 20 分钟标记过期。
SPU 盈利主表每行的 `ad_delivery` 是同一状态解释按 SPU 关联计划的聚合
（任一未被移除的关联计划 active 即 `active`；有关联无 active 为 `inactive`；
从未消耗链接为 `none`；有链接但全部无观察为 `unobserved`），
每个店铺、广告账户、计划、商品的链接按 `day DESC, updated_at DESC, id DESC` 优先取最近的明确状态（`available` 或 `excluded`），
不受报表日期窗口影响；不以历史补采的写入先后或最新列表缺席推断移除。
聚合函数 `spu_ad_delivery_view` 组合 `campaign_status_view`，并将最新商品状态
`product_status=excluded` 的链接视为已移除（不计入 `activeCampaignCount`，
仍保留链接计数，有计划状态观察时可在 `detail` 展示“已移除×N”）。重新加入后的
`available` 恢复按计划状态判定；`unavailable`、缺失或未知值不表示移除或重新加入。如没有明确状态，最新行来自小时快照时按尚未同步处理，仅有旧日报时兼容原计划判定。
未采集到计划状态仍是 `unobserved`，不会据商品状态补造计划观察。
该商品从某个计划移除不改变计划本身状态，也不影响其他计划或其他商品。
旧广告金额、指标和时间筛选保持原语义。SPU 广告明细新增 `seller_id/advertiser_id`
标明完整计划归属，避免不同店铺或广告账户的同号计划混合。

| HTTP / code | 含义 | 重试 |
| --- | --- | --- |
| 400 `MALFORMED_JSON` / `SCHEMA_INVALID` / `UNSUPPORTED_PROTOCOL_VERSION` | JSON、结构或版本不合法 | 否 |
| 401 / 403 `SCOPE_DENIED` | 无凭证、角色或 scope 不匹配 | 修复授权后 |
| 413 `PAYLOAD_TOO_LARGE` | 整页 body 超过 2 MB | 减小源分页后 |
| 422 `INVALID_CAMPAIGN_SNAPSHOT` | 源响应失败、结构缺失、分页/状态行/采集时间不合法 | 修复采集后 |
| 422 `SNAPSHOT_CONFLICT` | 相同快照标识对应不同完整内容 | 保留原文排查，不改写为新快照 |
| 422 `RUN_INCOMPLETE` | 轮次仍有选中计划或分片未完整持久化 | 完成缺失部分后重试 complete |
| 429 | 限流 | 按 `Retry-After` |
| 500 `INTERNAL_ERROR` | 持久化失败，整页回滚 | 是，保留原 `createdAt` |

生产上线先由人工执行 `0078_ad_campaign_status` 迁移及 API 发布，再发布插件。
旧插件 `daily/today` 无需同步升级；新插件遇旧服务端拒绝须保留失败，不得记录成功。

### buy-assistant 支揽率供应商台账（`/v2/buy-assistant/suppliers`）

buy-assistant 插件在 1688 以图搜款结果页为每张卡片注入「支揽率」按钮，
点击后调详情页 shopcard 接口拿到支揽率等店铺指标并上报本端点留存；
图搜页扫描时按店铺名批量 GET，有记录直接展示，没有才显示按钮。
全站共享一份台账（站点会话需 `page:buy-assistant-suppliers`，仅继承已有供应商访问授权，插件凭据沿用原档位），GET 需 **readonly**，写需 **readwrite**。

身份键是稳定的卖家身份：有数字 `sellerUserId` 时用 user:<sellerUserId>（同一卖家
`b2b-...` 后缀变化不会新增行），否则用登录名 member:<sellerMemberId>。
`sellerMemberId` 是上报的原始串（`b2b-{sellerUserId}{5位后缀}` 或店铺登录名），
`sellerUserId` 只有广告位卡能解析，可空。同一店铺可能出现登录名 / `b2b-...`
两行，GET 按店铺名只返回最新一行。支揽率等数据刷新时
`plugin.buy_assistant_supplier_logs` 记录每次变更前后的快照
（只有 `zhilRate` / `shopName` / `shopData` 变化才写日志，创建不写）。

**数据 7 天有效**：支揽率是动态履约指标，过期数据会误导采购。`updated_at`
（最后一次数据变化/上报时间，同值上报同样刷新）超过 7 天未刷新的记录由
定时任务 `buy_assistant.supplier_retention`（每小时）软删（`deleted_at`
标记）；GET 查询同时按 `updated_at` 保留期过滤，清扫间隙内已过期未清扫的
记录也不返回。插件重新上报同一身份时自动复活并重新开始 7 天有效期。
复活计入 POST 响应的 `updated`；值未变时不写变更日志。

#### `GET /v2/buy-assistant/suppliers?names=…&names=…`

按店铺名批量查询（重复参数，最多 200 个，去空去重）。响应 `data.records[]`：

```json
{"sellerUserId": "2218427659718", "sellerMemberId": "b2b-2218427659718c1844",
 "shopName": "常熟市琴川街道丹馨雨服装商行", "lastOfferId": "1077829223060",
 "zhilRate": "99.8%", "shopData": [{"dataKey": "支揽率", "dataValue": "99.8%"}],
 "createdBy": "key:<哈希前8位>",
 "createdAt": "2026-12-03T08:00:00+00:00", "updatedAt": "..."}
```

登录名身份的记录 `sellerUserId` 为 `null`：

```json
{"sellerUserId": null, "sellerMemberId": "aijockjock",
 "shopName": "嘉兴市爱亚电子商务有限公司", "lastOfferId": "1046755512150",
 "zhilRate": "97.5%", "shopData": [...], "createdBy": "key:…",
 "createdAt": "...", "updatedAt": "..."}
```

#### `POST /v2/buy-assistant/suppliers`

批量上报，按 `sellerMemberId` upsert。Body：

```json
{"records": [{"sellerUserId": "2218427659718",
              "sellerMemberId": "b2b-2218427659718c1844",
              "shopName": "常熟市琴川街道丹馨雨服装商行",
              "offerId": "1077829223060", "zhilRate": "99.8%",
              "shopData": [{"dataKey": "支揽率", "dataValue": "99.8%"}]},
             {"sellerMemberId": "aijockjock",
              "shopName": "嘉兴市爱亚电子商务有限公司",
              "offerId": "1046755512150", "zhilRate": "97.5%",
              "shopData": [{"dataKey": "支揽率", "dataValue": "97.5%"}]}]}
```

- `records` 1–500 条；`sellerMemberId` 与 `sellerUserId` 至少有一个非空，
  `sellerUserId` 必须为纯数字，`shopName` 非空
- 老客户端只带 `sellerUserId` 时沿用它作为 `sellerMemberId` 入库
- 响应 `data`：`{"created": [...], "updated": [...], "unchanged": [...], "logged": 1}`
  （元素为该记录的数字 `sellerUserId`；登录名身份回退 `sellerMemberId`；
  `logged` 为本次写入的变更日志条数）
- 已存在记录且 `zhilRate` / `shopName` / `shopData` 有变化时更新并写一条
  日志（`before_data` / `after_data` 快照）；完全相同则只更新
  `lastOfferId` / `sellerMemberId`，不记日志
- 同一数字 `sellerUserId` 的 `b2b-...` 后缀变化时更新同一行（`seller_member_id`
  跟随最新上报，不记日志）
- 过期被软删（`deleted_at` 非空）的记录重新上报时自动复活，计入 `updated`；
  值未变不记日志
- 每次接受的上报（含值未变的同值上报）都刷新 `updated_at`，保留期从最近
  一次上报起算；同值上报仍计入 `unchanged`、不写日志

### Alibaba Sync (`/v2/alibaba-sync/*`)

alibaba-collector（Chrome 扩展，仓库 `plugins/alibaba-collector`）采集的 1688
买家订单数据接入端点。扩展从 1688 mtop 网关抓取的 HTTP 响应经此端点写入
`plugin.alibaba_*` 三张表。Auth requires **readwrite** role。
接口逆向分析见 miaoshou 仓库 `docs/1688-order-api.md`。

#### `POST /v2/alibaba-sync/has-data`

批量查业务表存在性。Body：

```json
{
  "scope": {"accountId": "2221527862132"},
  "domain": "orders",
  "ids": ["订单号", "..."]
}
```

- `domain` ∈ `{orders, order_details, refunds}`；`ids` 1–500 个非空字符串
- 响应 `data`：`{"domain": "...", "covered": {"id": true|false}}`
- `covered=true` 只代表存在，不代表数据新鲜。扩展可对已存在的订单重新采集列表和详情
- 仅 `order_details` 可加 `"includeRefreshPlan": true`。响应增加 `refreshPlan` 与 `recheckOrderIds`，仅包含请求账号及提交的单号。前者为 `{"orderId":"…","reason":"refund|active|history"}` 组成的数组，分别表示售后或退款件数需要核实、活跃订单详情到期、历史单缺详情。后者为须按单号复查订单列表的字符串数组。旧版 ERP 缺少这两个字段时，插件继续执行本地队列。

#### `POST /v2/alibaba-sync/dumps`

接收 dump → inline 解析 → 幂等 upsert，并记录 `plugin_logs` 健康指标
（`plugin_name=alibaba-sync`）。Body 沿用 dumps 通用契约
（`protocolVersion: 1`、`scope.accountId`、`dump.*`）：

- `dump.domain` ∈ `{order_list, order_detail, refund_list}`
- `order_list`：`response.body` 为 buyerOrderList 响应（`data.data.result`
  二次序列化 JSON 字符串，内层 `data.data` 为订单数组）；`tradeStatus`
  从 `dump.request.params.tradeStatus` 透传到 `alibaba_orders.trade_status`
- `order_detail`：`response.body` 为 queryorder 响应（`data.model` 为订单
  对象）；`dump.mainOrderId` 必填且必须与 `model.id` 一致，否则 422
  `PARSE_ERROR`（防止详情错挂订单）
  详情请求在顶层指定 `includeWriteResult=true` 后，响应的 `data.detailWritten` 表示本次是否写入。详情因过旧或缺失已有证据而未写入时返回 HTTP 200 和 `false`，采集器保留重试任务。
- `refund_list`：`response.body` 为 refundList 响应
  （`data.data.cardBlocks` 为退款卡片数组）
- 金额一律为「分」（`BIGINT`，列名带 `_cents` 后缀）；`gmtCreate`
  北京时间字符串与 `gmtPayment` 毫秒 epoch 统一归一化为 UTC
- `response.body=null` → 422 `EMPTY_RESPONSE_BODY`；解析失败 → 422
  `PARSE_ERROR`（业务写入回滚，只提交一条 warn 健康日志）；数据库异常 →
  500 `INTERNAL_ERROR`（可重试）
- 订单和详情各自按 `(account_id, order_id)`、退款卡片按 `(account_id, refund_id)`
  在数据库写入时比较采集时间 `captured_at`。既有时间为空或新时间不早于原时间才可更新，
  同一时间允许补正。不同来源互不阻塞。
- 已有订单状态、商品行、详情退款件数、卡片状态等关键证据缺失时，保留该来源原快照和原采集时间。
  物流、金额等可选字段缺失时保留已有值，数字 0 有效。`raw_payload` 始终保留被接受的原始报文。
- 当新列表状态发生变化或旧退款为等待卖家同意，只有全部商品行按 ID 唯一匹配且件数有效、未变化，
  才允许为缺失的常规或 ForAs 退款沿用同一行、同一渠道的旧退款号和状态。不会给其他退款号补状态。
  `order_entries` 中的 `_erpCarriedRefundAt` 记录沿用凭据的原采集时间，核对时视为证据不足。
  收到完整快照后移除标记。该标记只由服务端维护。
- 乱序或残缺的更新可安全跳过，同页其他记录仍可写入。健康日志的 `rows_written` 只计
  实际写入的不同业务键。同一页同键按报文顺序补正。HTTP 成功允许写入零行。
  列表日志另记源记录数、解析数、重复数、过期数、未写入的残缺单数、沿用旧退款次数和待复查单数。
- 列表上传成功且有待复查订单时，`data.recheckOrderIds` 返回本次提交中因证据不足跳过或沿用旧退款的
  订单号（字符串数组，去重），供插件按单复查。完整补正、单纯乱序的列表及未申请写入回执的详情返回 `data: {}`。

### 1688 订单退款核对

`GET /v2/alibaba/refunds/reconciliation` 要求站点会话和 `page:alibaba-refunds` 权限。
`accountId`、`orderId` 可选并精确匹配，`offset` 默认 0，`limit` 默认 20、最多 100。
同一请求在只读一致性快照中读取三张表，按采购账号和非空订单号合并，包含无售后卡片的
订单以及仅有详情或卡片的订单。没有可用订单号的卡片仍可从原退款列表查询。
先按三来源最新采集时间降序，再按账号、订单号升序，时间全空排在最后。

`data` 含 `asOf`、`total`（订单数）、`offset`、`limit`、`records`。
每单返回 `accountId`、`orderId`、`status`、`reasons`、`orderCapturedAt`、`detailCapturedAt`，
以及下列证据。时间为上海时区 ISO 8601，缺失为 null，标识符为字符串。

- `entries` 以列表 `entryId` 和详情 `id` 配对，保留 `entryId`、下单件数 `quantity`、
  `refundId`、`refundStatus`、`refundCount`、行级 `status` 和 `reasons`。
  识别常规退款和售后退款。存在售后申请时同时返回 `refundIdForAs`、`refundStatusForAs`。
  仅有售后时，`refundId`、`refundStatus` 兼容返回这对售后字段。两类申请并存时，
  这两个字段保留常规申请的值，按各自退款号核对卡片，每行只计一次退款件数。
  `refundclose` 和 `refundclosed` 均表示申请关闭。状态显示成功但缺件数仍需补采。
  沿用旧退款证据时标记 `stale_refund_evidence`，不得当作本次采集已核实的状态。
- `cards` 包含同账号同单的 `refundId`、`titleType`、`capturedAt`，只按同一退款号比较状态。
  旧的处理中卡片与更新的成功行相遇时保留卡片并提示 `stale_card`。缺卡提示 `missing_card`，
  两者均不单独否定件数已证实的退款。同账号同退款号的卡片缺少订单号时提示
  `missing_card_order_id` 并标记证据不足，挂在其他订单时提示 `card_order_conflict`，
  不跨订单使用卡片的状态。

| status | 判断依据 |
| --- | --- |
| `conflict` | 状态或件数矛盾、行号重复等，需人工核实 |
| `incomplete` | 缺行、无法配对、状态未知、成功但缺退款件数，或旧详情仍为零等，需补采 |
| `processing` | 仍有商品行处于售后流程 |
| `partial_refund` | 只退部分商品行，或成功行的退款件数介于零与下单件数之间 |
| `full_refund` | 所有商品行均显示成功且每行退款件数等于下单件数 |
| `no_refund` | 当前可见商品行未发现有效退款 |

订单按上表自上而下优先判定。核对结果反映平台状态和商品件数，不能证明资金到账。
原卡片列表、详情和日志的响应保持兼容。

### Order Sync (`/v2/order-sync/*`)

Chrome 扩展订单/物流/结算数据同步端点。插件从 TikTok Seller Center 抓取的
HTTP 响应通过此端点写入后端 plugin schema。Auth requires **readwrite** role。
设计文档：`docs/archive/chrome-ext-order-sync-design.md`。

#### `POST /v2/order-sync/has-data`

批量查业务表存在性。插件拿到 order_id 列表后，一次请求查出哪些已有数据。
物流域用它减少 N+1 详情请求；订单域在 checkpoint 丢失、窗口变化或轮转精确
巡检时用它识别服务端缺失订单。`covered=true` 只代表存在，不代表数据新鲜，
订单/物流/结算的热区刷新不能被它阻断。

Body：

```json
{
  "scope": {"sellerId": "...", "shopId": "..."},
  "domain": "logistics",
  "ids": ["order-1", "order-2", "order-3"]
}
```

- `domain` ∈ `{orders, logistics, statements}`
- `ids` 最多 500 个

响应（`code: 0`）：

```json
{
  "code": 0,
  "requestId": "req-...",
  "data": {
    "domain": "logistics",
    "covered": {"order-1": true, "order-2": false, "order-3": true}
  }
}
```

#### `POST /v2/order-sync/dumps`

接收 dump → inline 解析 → 写业务表，并记录 `plugin_logs` 健康指标。每个 dump
仍携带一次 TikTok HTTP 交换的完整原始响应，供解析使用和诊断；当前订单同步
接口不再写入旧的 `raw_log` 表。

Body（≤ 2 MB）：

```json
{
  "protocolVersion": 1,
  "requestId": "req-...",
  "scope": {"sellerId": "...", "shopId": "..."},
  "dump": {
    "domain": "logistics",
    "mainOrderId": "order-1",
    "endpoint": "/api/v1/fulfillment/logistic_detail/list",
    "method": "GET",
    "request": {"params": {"main_order_id": "order-1"}, "body": null},
    "response": {"status": 200, "body": {"code": 0, "data": {"package_list": [...]}}},
    "capturedAt": "2026-09-08T10:00:00.000Z"
  }
}
```

- `domain` ∈ `{orders, logistics, statements}`
- `logistics` 域必须带 `mainOrderId`
- `statements` 域根据响应体自动判断 list / transaction detail
- `capturedAt` 必须带时区

成功响应（HTTP 200，`code: 0`）：

```json
{
  "code": 0,
  "requestId": "req-...",
  "data": {}
}
```

- `rowsWritten` 仅作为服务端内部健康指标写入 `plugin_logs`，不是客户端成功判定条件。
- 解析失败返回 HTTP 422 / `PARSE_ERROR`；`dump.response.body` 为 `null` 返回 HTTP 422 /
  `EMPTY_RESPONSE_BODY`，客户端不得推进该条队列。
- **2026-09-11**：原 `api_managed` 状态已移除（连同 `commerce.shops.data_source` 列与
  `api/deps.py::shop_is_api_managed` 守卫）。插件与 API 同步数据现按 schema 物理隔离
  （`plugin.*` vs `commerce.*`/`fulfillment.*`/`finance.*`），不再需要来源判定。
- `parse_error` 时 `rowsWritten=0`，`parseError` 字段含原因
- 订单域的 `statements` 请求可以使用单条 statement 对象作为 `response.body`；同一
  `statement_id` 的多个 `statement_version` 在 `has-data` 中以数组传递。订单、物流、
  结算均按可变数据刷新，`has-data` 不作为更新闸门。

#### `POST /v2/order-sync/reconcile`

订单和物流共用的查询接口。物流返回可恢复游标分页及明确终态的包裹候选；
订单返回服务端总数、锚点和排序诊断信息，保留用于观测和旧版本兼容，但不得
把订单 `serverTotal` 与 TikTok 当前滚动窗口 `total_count` 直接比较，也不得仅
凭此字段触发订单全量上传。订单增量真值由插件本地 TikTok checkpoint 提供；
checkpoint 异常或精确巡检时，插件按页调用 `has-data` 只补缺失订单。

请求：

```json
{
  "protocolVersion": 1,
  "scope": {"sellerId": "...", "shopId": "..."},
  "domains": ["orders", "logistics"],
  "orders": {
    "pageSize": 20,
    "sortInfo": "6",
    "anchorPositions": [0, 400, 899],
    "hotWindowSize": 40
  },
  "logistics": {"limit": 500, "cursor": null}
}
```

响应关键字段：

```json
{
  "code": 0,
  "data": {
    "orders": {
      "serverTotal": 900,
      "anchors": [{"position": 0, "orderId": "order-1"}],
      "canIncremental": true,
      "offsetSafe": true,
      "ordering": {"field": "order_time", "direction": "desc", "tieBreaker": "order_id"},
      "hotWindowSize": 40
    },
    "logistics": {
      "complete": false,
      "items": [{
        "orderId": "order-1",
        "packageIds": ["package-1"],
        "isTerminal": false,
        "terminalReason": null,
        "nextCheckAt": null
      }],
      "nextCursor": "500"
    }
  }
}
```

订单 reconcile 返回的 `offsetSafe` / `canIncremental` 仅作诊断和兼容旧客户端，
不直接作为订单客户端的增量门禁；客户端根据本地 checkpoint、当前窗口、锚点、
排序方向和游标分页的逻辑位置决定快速路径或安全修复路径。安全修复可以读取全量
当前列表，但应通过 `has-data` 避免无条件重复上传服务端已有订单。`has-data` 请求失败时
必须保守上传当前页，不能把未知状态判为已覆盖。物流只有所有已知包裹均命中
明确终态时才跳过，未知状态和缺少包裹记录的订单继续返回为候选。

### Misc

#### Interception monitoring and configuration navigation

`GET /v2/pages/intercept-stats` is the canonical combined monitoring page. The statistics and record regions retain their independent `page:intercept-stats` / `page:intercept-requests` grants. `GET /v2/pages/intercept-requests` checks its original grant, then returns a private/no-store 302 to the combined page's `#records` region, preserving supported filters and pagination. The legacy unbounded records query is preserved with `allTime=true` when no date bounds were supplied.

`GET /v2/pages/runtime-configs` remains readwrite and contains separately authorized business/config-rule sections. The original `GET /v2/pages/intercept-configs` checks its original grant and redirects to `runtime-configs?section=intercept`. No permission or configuration rows are migrated. All links respect `root_path`.

`GET /v2/intercept/requests` and `/v2/intercept/requests/stats` share `seller_id`, exact `endpoint_host`, substring `endpoint_path`, `method`, `status`, `is_whitelisted`, `from`, `to` and optional `hasError` filters. `hasError=true` means `error_type IS NOT NULL`, independent of HTTP response status. Existing readonly API access and authorized-shop visibility remain unchanged. Lists still fetch metadata only; full headers/bodies are retrieved from the detail endpoint on demand.

`endpoint_path` is a literal substring: `_` and `%` do not act as pattern wildcards. Monitoring bookmarks use page-only `range=1|7|30` for relative UTC calendar presets and resolve those dates again on refresh/reload; explicit `from`/`to` bookmarks remain fixed. Counter drill actions are disabled when their predicate conflicts with an already-applied filter.

Both reads validate UTC date bounds (422 for invalid/reversed dates). A date-only `to` includes the entire UTC day; timestamp bounds retain inclusive comparison. Statistics retain the legacy default seven-day window; `allTime=true` disables implicit missing date bounds, including when an explicit open range is supplied. The monitoring page always supplies this flag and explicit calendar-date bounds so its list and aggregates use the same scope. `today_requests` uses the same non-date filters but always UTC today, independently of the selected dates. Percentages and counts remain backend-owned, and legacy response field aliases remain available.

#### `GET /healthz`

Public (auth-exempt; anonymous so also unbucketed by the rate limiter).
Returns the service fingerprint, e.g.:

```json
{"status":"ok","service":"tts-erp-v2","auth_mode":"enforce"}
```

`service: "tts-erp-v2"` is how smoke tests tell v2 apart from the retired
v1 service (which returned a bare `{"status":"ok"}`).

#### `GET /endpoints`

Public. Lists every registered route (`{path, methods, name}`) — useful
as a discovery surface for ops.

#### `GET /openapi.json` / `GET /docs` / `GET /redoc`

Public. Auto-generated OpenAPI schema + Swagger UI + ReDoc UI. All are in
`EXEMPT_PATHS` in `tts_erp_v2/middleware/auth.py`.

> Production hardening: if you don't want browsers poking at the schema,
> restrict these at the reverse proxy. The service itself does not gate
> them.

## Error responses

| status | meaning |
| --- | --- |
| 400 | malformed query / body validation failed |
| 401 | missing / invalid / expired credential |
| 403 | key lacks required role (or analytics scope) |
| 404 | resource not in local DB |
| 409 | domain conflict (e.g. SPU image confirm before upload) |
| 429 | rate limit exceeded (see Rate Limiting) |
| 500 | unexpected server error |

Standard FastAPI error responses are JSON: `{"detail": "<message>"}`.
The analytics_sync sub-API uses its own envelope
(`{code, message, requestId, retryable}`) — see its protocol doc.

## Creating / managing API keys

Use [`api_keys.py`](../../api_keys.py) with the intended database configured. It connects directly to `security.api_keys`. See [key lifecycle and supported options](../design/api-key-auth-design.md) before making changes.

```bash
# create a readonly key
python3 api_keys.py create --role readonly --name "external-orders-reader"

# create a readwrite key (for sync / mutation endpoints)
python3 api_keys.py create --role readwrite --name "external-sync"

# list all keys (prefix/role/usage — never hashes or plaintext)
python3 api_keys.py list

# disable a key
python3 api_keys.py revoke --prefix "ttserp_ro_abc123"

# rotate: mint a fresh key with same name/role, revoke the old one
python3 api_keys.py rotate --prefix "ttserp_ro_abc123"
```

The full key is shown ONCE on creation. Store it securely.

## Versioning

- New business endpoints ship under `/v2/...`. A new query parameter or
  response field is backwards-compatible; removing/renaming/changing the
  meaning of a field is a breaking change and requires a new version
  prefix.
- **Documented exception:** `/v2/analytics/spu-roi` received an explicit operator-approved in-place currency migration on 2026-09-29: existing money fields changed from USD to CNY and now declare `meta.currency.display="CNY"`. This is the only current exception; new breaking changes still require a new version prefix.
- `/v2/analytics/sync/*` keeps its own envelope for the deployed Chrome
  extension（success `{code, requestId, data}` / error
  `{code, message, requestId, retryable}`，与 `/v2` 其余端点的裸 JSON 不同）——
  payload `protocolVersion` ∈ {1, 2} 均接受（dump 单 object 形状），契约 frozen。
  2026-09-02 前该 API 挂在 `/v1/analytics/sync/*`，已硬切下线（404）。
  2026-09-02 dump architecture 将 `/batches` 换为 `/dumps`（404 无别名）。

## Examples

### Resolve a shop and list its recent orders

```bash
KEY=$(cat ~/.tts-erp-key)
ACCT=$(curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/commerce/channel-accounts?platform=tiktok" \
  | jq -r '.[0].id')
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/commerce/sales-orders?shop_pk=$ACCT&limit=20" \
  | jq -r '.[] | [.order_id, .status, .payment_amount, .currency] | @tsv'
```

### Import purchase prices from an order-package export

`POST /v2/reporting/purchase-prices/import` accepts two body shapes (not multipart),
dispatched by content type. It requires `readwrite`; cookie clients also send
`X-Requested-With: tts-erp`.

1. `application/json` (what the purchase workbench sends): the browser has already
   parsed the workbook and posts the extracted rows as
   `{"rows": [{"row", "shopName", "spuId", "spuIdKind", "amount", "amountKind"}]}`.
   `spuIdKind`/`amountKind` mirror the source cell types (`s` string, `n` numeric,
   `f` formula, `e` error, `b` boolean); `amount` is the cell text or `null`.
   The server applies exactly the same validation, matching and averaging rules as
   the XLSX path — the JSON shape only moves XML/ZIP parsing off the server.
2. `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`: the **raw XLSX
   file** as the HTTP body, parsed on the server for existing API clients.

- Maximum 8 MB body, 50,000 data rows and 5,000 resolved products for both shapes.
  Only one import runs at a time; a concurrent import returns `429`.
- XLSX shape: first worksheet only; ZIP contents are bounded to 64 MB / 1,000 entries.
  XML is parsed with `openpyxl==3.1.5` ([MIT](https://openpyxl.readthedocs.io/)) and
  `defusedxml==0.7.1` ([PSF](https://github.com/tiran/defusedxml)); the only additional
  parser dependency is openpyxl's `et-xmlfile`. No macros, formulas or external links are executed.
- JSON shape: malformed envelopes or non-string row fields return `422`; an unsupported
  content type returns `415`.
- Required headers: `采购金额(产品-RMB)` and `产品ID`; optional `店铺名称`.
  Surrounding whitespace, full-width parentheses and a trailing header comma are normalized.
  Keep long product IDs as **text**; unsafe numeric IDs are reported instead of rounded.
- Blank amounts are skipped. Each nonblank amount is one purchase sample, including
  repeated equal prices. The backend uses Decimal arithmetic, then rounds the arithmetic
  mean to four decimal places with `ROUND_HALF_UP`, in CNY. Quantities are not used.
  A nonpositive, nonnumeric or formula amount blocks its entire resolved product group.
- Only authorized TikTok products are eligible. A provided shop name must match its
  account name or shop alias after whitespace/Unicode/case normalization. When the file
  lacks a shop name, or the target shop has neither a name nor alias, a unique SPU match
  is required. Ambiguous or unmatched products are skipped with reasons. Multiple source
  groups resolving to one internal product combine their samples before averaging.
- One request parses, resolves products, calculates prices and saves the eligible batch.
  The backend acquires shared SPU writer locks in ascending order in one query, rechecks
  matches, closes prior versions with one bulk UPDATE and appends price history using
  SQLAlchemy 2 bulk INSERT/RETURNING in one transaction. It does not perform per-product
  database round trips. Prior prices remain in history. The file itself
  is not persisted. Unexpected failures roll back the entire batch.
- After commit, returns `201 {importedCount,totalRows,importRows,blankCostRows,skippedRows,issues}`.
  `importedCount` counts products, while `importRows` counts their purchase samples.
  `totalRows = importRows + blankCostRows + skippedRows`; issues contain
  `{row,spuId,shopName,count,reason}`. A valid all-skipped file returns a completed result
  with zero updates. Invalid workbooks/headers return `422`; oversized files return `413`.

The purchase workbench uploads immediately when a file is selected. It parses the
workbook in the browser with SheetJS Community Edition 0.20.3
([Apache-2.0](https://cdn.sheetjs.com/xlsx-0.20.3/xlsx-0.20.3.tgz), the official
distribution channel; npm's 0.18.5 is unmaintained) and posts the extracted rows as
JSON, so even a worst-case upload costs the server only a bounded JSON document.
Header problems are reported locally without a request. A shared HeroUI Toast
shows “处理中”, describing the current stage (“正在解析文件…”, then “正在上传并写入…”),
then updates in place to “处理成功” or “处理失败”. Successful imports describe how many
products and purchase samples were written; zero-update results and errors include a
short description. There is no preview table, confirmation step or inline
results panel; detailed counts and skip reasons remain available in the API response.
Imports may span multiple shops; the page's selected shop does not constrain the file.
The catalogue, missing-price view and price history default to all shops; `shop_pk` is
sent only when a specific shop is selected. A product editor saves exactly one captured
`spu_pk/spu_id` pair with one click, without a confirmation step. Cancel or close discards
unsaved input; there is no retained-draft or multi-row submission workflow. Saving and
file imports share the same Toast states, and successful saves refresh the list.
The UI prevents concurrent writes. Network/5xx/invalid-success results are unknown, never automatically
replayed; users reload and inspect current prices before choosing whether to upload again.
Each explicit import can append a new history version.
File uploads have a 240-second local waiting budget (including transfer and response),
below the production proxy's 300-second budget; ordinary requests retain 30 seconds.
The shared request-lifetime helper owns cancellation and cleanup for both budgets.

Deprecated two-request endpoints remain for existing API clients; the workbench no longer
uses them. `POST /v2/reporting/purchase-prices/import/preview` returns
`{fingerprint,totalRows,blankCostRows,importRows,readyCount,skippedRows,items,issues}` without
writing. Items include `spuPk/spuId/shopPk/shopName/title/sampleCount/unitCost/currency` and
`previousId/previousCost/previousCurrency`; IDs and amounts are strings.

`POST /v2/reporting/purchase-prices/import/confirm?fingerprint=<preview fingerprint>`
receives the **same raw file**. The backend re-parses and matches it, acquires the shared
SPU writer locks in ascending order and checks the fingerprint against the current
purchase prices. A changed file, match or previous cost returns `409`, requiring a new
preview. A valid batch appends cost history and closes former effective rows in **one
transaction**, returning `201 {importedCount,importRows,blankCostRows,skippedRows}` only
after commit. Unexpected failures roll back the batch; no eligible products returns `422`.
The file itself is not persisted. Replaying the old fingerprint after success returns `409`;
an explicit new preview and confirmation can append another history version.

### Submit a purchase price for an SPU

```bash
curl -sS -X POST -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"spu_id":"1730000000000000001","unit_cost":"12.40","currency":"VND","note":"1688 议价后价"}' \
  "http://127.0.0.1:9877/v2/reporting/purchase-prices"
```

## Stability matrix

Stable external endpoints (safe to build dashboards / agents on):

| endpoint | role | stability |
| --- | --- | --- |
| `GET /healthz` | public | stable |
| `GET /endpoints` | public | stable |
| `GET /openapi.json`, `/docs`, `/redoc` | ERP key exempt | HTTP Basic Auth when `TTS_ERP_DOCS_USER` and `TTS_ERP_DOCS_PASSWORD` are configured |
| `GET /v2/commerce/*` | readonly | v2 |
| `GET /v2/reporting/*` | readonly | v2 |
| `POST /v2/reporting/purchase-prices` | readwrite | v2 |
| `GET /v2/fx/latest`, `/v2/fx/convert` | readonly | v2 — cached (fx.sync ≈1 上游请求/天，API 路径零上游) |
| `GET /v2/sync/status` | readonly | v2 — sync-worker 周期作业健康（红灯 = 落后 ≥2 周期） |
| `GET /v2/sync/freshness` | readonly | v2 — 当前店铺广告/订单/物流与妙手最近同步时间 |
| `GET /v2/pages/manual-costs` | readonly | v2 (HTML — not a machine contract) |
| `GET /v2/pages/spu-roi` | readonly | v2 (HTML — not a machine contract) |
| `GET /v2/analytics/spu-roi` | readonly | stable 只读；实现/接口见 [`../design/spu-profitability-technical-design.md`](../design/spu-profitability-technical-design.md)，业务公式/日期口径见 [`../business/spu-profitability.md`](../business/spu-profitability.md) |
| `GET /v2/spu-images`, upload/confirm/delete | readonly / readwrite | v2 |
| `GET /v2/llm-context` | readonly | v2 (content evolves with the schema) |
| `GET /v2/db/tables`, `GET /v2/db/tables/{schema}/{table}`, `GET /v2/db/query/{schema}/{table}` | readonly + 逐表授权 | v2 — 通用只读表查询；白名单表/列、等值过滤与分页，敏感表列排除，无 raw SQL/写操作；详见 [`docs/guides/mcp-server.md`](../guides/mcp-server.md) |
| `GET\|POST /v2/auth/*` | public / session user | v2 — 用户名+密码 + 会话 cookie `tts_erp_session`（浏览器 API key 登录已移除） |
| `GET\|POST /v2/users`, `GET\|PATCH /v2/users/{id}`, `POST /v2/users/{id}/password`, `GET\|DELETE /v2/users/{id}/sessions[/{sessionId}]`, `GET\|POST /v2/roles`, `PATCH\|DELETE /v2/roles/{code}` | readwrite + `page:users` | v2 |
| `POST /v2/analytics/sync/dumps`, `POST /v2/analytics/sync/today-runs[/{snapshotId}/complete]`, `GET /v2/analytics/sync/coverage` | readwrite + scope | analytics（自有 envelope，frozen） |

Retired endpoints (404; do NOT build on these):

- Since 2026-09-30 / migration 0044: every `/v2/linkage/*` endpoint.
- Since the 2026-08-29 hard switch: `GET /db/*` (24 read endpoints), `POST /orders/*` (search + write
proxies), `GET /orders/{id}/*`, `GET /finance/*`, `POST /sync/*`,
`GET /token/{shop_id}`, `GET /shops*`, `POST /returns/search`,
`POST /cancellations/search`, `GET /miaoshou/{domain}/{method}`,
`POST /miaoshou/callback/*` (dispatcher code remains in
`miaoshou/callbacks/` but no route is mounted in the v2 app).

### 店铺接入管理

Monitor 使用 `POST /v2/plugin/shops/{sellerId}/telemetry`，要求 readwrite 和对应店铺 scope。请求为 `{"items":[{"key":"monitor.heartbeat","value":0}]}`。ERP 自动登记 Zabbix 监控主机并转发，每项确认后返回 204；未完成 Monitor 店铺登记返回 409，上游不可用或部分拒收返回 503。请求不接受 Zabbix 凭据、主机或时间字段。协议与服务端凭据配置见 [Monitor 经 ERP 接入 Zabbix](../plugins/monitor/zabbix-monitor.md)。

`GET /v2/commerce/channel-accounts?view=management` 展示全部登记店铺；默认列表及业务查询仅展示已授权店铺。管理列表支持 `q/source/app_state/auth_state/limit/offset`，总数见 `X-Total-Count`。

`GET /v2/oauth/tiktok/authorize?shop_pk=...&format=json` 为指定店铺生成一次性链接。回调只接受唯一且匹配目标的店铺，并检查本店 App 配置版本；成功后自动进入下一轮定时同步。

数据库升级到 `0072_shop_app_credentials` 后启用新版本。旧配置保留为未归属记录，每店复制独立配置；不会在运行时借用其他店铺的密钥。历史候选补录使用 `python scripts/backfill_discovered_shops.py` 预览，确认后加 `--apply`。


### Unified purchase-price contract

The procurement workbench exposes one effective purchase price, `unit_cost`,
with its `currency`. The catalogue, row editor, import preview, missing-price
filter and profitability resolver all read the open
`procurement.manual_product_costs` entry (`valid_to IS NULL`); products without
one have no price and profitability falls back to 40 CNY. Listing references
and retained `miaoshou.purchase_prices` history never become purchase prices.

- `GET/POST /v2/reporting/purchase-prices` maintain the price and its history.
- `POST /v2/reporting/purchase-prices/import` parses and imports prices in one request.
- `GET /v2/commerce/channel-products?missing_purchase_cost=true` selects products
  without a price; its count header uses the identical rule.
- Previously distributed clients retain hidden `/v2/reporting/manual-costs`
  aliases and the deprecated `missing_manual_cost` query alias. They call the
  same handlers, authorization and lock, not a separate price implementation.
  Remove these aliases only in a versioned contract cutover after client migration.
- Existing history table names, page permission IDs and historical provenance
  tokens are storage/compatibility identifiers. Prices and history are preserved;
  this change requires no database migration.

### 经营驾驶舱未结清利润

`GET /v2/bi/outstanding-profit` 需要 readonly，浏览器会话需有 `page:bi-cockpit`。
返回已授权 TikTok 店铺在越南自然日末的未结清订单预计贡献利润。订单从创建日起纳入，
截至次日零点前仍未结清的订单按原批次汇总。金额已计商品成本和平台结算影响，未扣广告和固定费用。
同一订单可在连续多天出现，不可把各日快照相加或叠加到期间净利上。

| 可选查询参数 | 说明 |
| --- | --- |
| `as_of_date` | `YYYY-MM-DD`，默认 `Asia/Ho_Chi_Minh` 昨日。按日期精确查找 |
| `shop_pk` | 正整数，店铺内部主键。省略时对所有已授权且批次覆盖的店铺汇总 |
| `run_id` | UUID，只能选择该日期和店铺范围内的批次。查历史批次时请同时传入日期 |

响应为裸 JSON 对象，含 `asOfDate`、`timeZone`、核对时点 `knownAt`、`currency="CNY"`、
可选批次 `runs[]`、选中批次 `run`、合计 `totals` 和店铺列表 `rows[]`。
每个批次包含 `runId`、`modelVersion`、`strategy`、`valuationBasis`、`isOfficial`、
不包含的上界 `cutoffExclusive`、成本截点 `costAsOf` 和创建时间 `createdAt`。时间均为带时区的 ISO 8601 字符串。

- 只展示 `stage-eb-v15` 的 `age_half` 策略。按预测截止时间从新到旧列出。指定越南今天时默认选最新盘中批次（`isIntraday=true`），其他日期默认选最新正式批次，即
  `valuationBasis="as_of"` 且带 `production_daily` 标记。离线原价批次和 `restated` 重估批次只能手动选择。
- 无对应默认批次且未手动选择时返回 200，`run=null`、`totals=null`、`rows=[]`，仍提供可选的 `runs`。
  批次明确覆盖但零订单的店铺返回零单、零元和空比率。早期未记录覆盖范围的批次仅列有订单的店铺。
- 无权访问或不存在的店铺、指定批次不在可见列表内均返回 404。参数格式错误返回 422。
  响应不含订单明细、模型输入、账单凭据或未授权店铺的计数。

`rows[]` 每项在以下指标之外另含 `shopPk` 和 `shopName`。`totals` 从同一批订单直接汇总。
计数为整数，预计全损单数为 4 位小数字符串。人民币金额先汇总再按分四舍五入，返回 2 位小数字符串。
比率按对应订单数加权，返回 0–1 的 8 位小数字符串，分母为零时返回 null。

| 指标 | 含义 |
| --- | --- |
| `outstandingOrderCount`、`unbilledOrderCount`、`processingOrderCount` | 快照总单量、未出账、已出账处理中 |
| `expectedContributionCny`、`stressContributionCny`、`v14ContributionCny` | 客观预测、保守情景、同池 V14 对照。保守情景仅对未出账 GMV 做压力折减 |
| `unbilledContributionCny`、`processingContributionCny` | 客观预测的两部分 |
| `expectedFullLossOrderCount`、`unbilledFullLossRate` | 未出账全损概率之和及均值。处理中订单不参与 |
| `signedOutstandingOrderCount`、`signedUnbilledOrderCount`、`signedProcessingOrderCount` | 签收日龄非负的子集，含签收后发生退款的订单 |
| `signedOutstandingContributionCny`、`signedUnbilledContributionCny`、`signedProcessingContributionCny` | 上述签收子集对应的客观预测 |
| `signedUnbilledFullLossRate`、`signedApplicationRiskOrderCount` | 签收未出账的预计全损率，以及其中处于普通签收阶段且有活跃售后申请的单量 |
| `ageOver21OrderCount`、`fallbackCostLineCount` | 创建超过 21 天的单量、采用店铺中位价或默认价的商品行数 |
| `confirmedOrderCount`、`confirmationRate` | 截至 `knownAt` 已确认的订单数及其占原批次所选范围的比例 |
| `pendingOrderCount`、`provisionalOrderCount`、`missingObservationCount` | 同一核对时点待出账、有账待核、缺少适用记录的单量。三者与已确认单数之和等于快照总单量 |
| `matchedExpectedCny` | 已确认订单在所选批次中的客观预测合计，无确认时为 null |
| `actualContributionCny`、`expectedMinusActualCny`、`stressMinusActualCny`、`v14MinusActualCny` | 全部确认后给出实际贡献及三种预测减实际的差额，未齐时均为 null |
| `matchedActualCny`、`matchedExpectedMinusActualCny`、`matchedStressMinusActualCny`、`matchedV14MinusActualCny` | 仅取已确认订单，对同一集合核对实际与三种差额。无确认时均为 null |

偏差为正表示高估。核对只按原批次订单取最新观测，重新打开的账单会退出已确认集合。
任一范围内缺少对应 V14 预测时，该范围的 V14 指标为 null。部分确认的差额不代表整批误差。

### 经营驾驶舱概览

现行[页面](../../frontend/src/pages/bi-cockpit/index.tsx)并行请求下列两个只读接口。均可传 `shop_pk`。`start_date` 和 `end_date` 按越南自然日计算且包含首尾，两端须同时提供或同时省略。只传一端或起始晚于截止返回 422，店铺不存在或未获授权返回 404。页面首次选「最近 7 日」，含今天。选择「全部时间」时省略两端。

| 请求 | 主要返回 | 如何核对 |
| --- | --- | --- |
| `GET /v2/bi/business` | `range`、`series`、`comparison`、`empty`、`sources`、`forecast_quality`、`history_at`、`calculated_at` | 对比表不含逐店 `days`。每日趋势取 `series`。选单店后趋势只计该店，对比表仍保留对比范围合计。 |
| `GET /v2/bi/roi-daily` | `range`、`series`、`data_source`、`calculated_at` | 四个 ROI 按日计算。`preagg` 取日级汇总，`engine` 走实时引擎。与经营接口各自使用只读快照。 |

「3 至 8 店」指店名起始的店号，详见[对比名单](../design/bi-cockpit.md#对比名单和趋势范围)。全部店铺模式下，当前经营趋势覆盖授权范围，预测趋势取对比名单。比较时先核对店铺范围、日期与估值覆盖。

### 经营驾驶舱店铺对比

经营驾驶舱的 `GET /v2/bi/shop-comparison` 使用与原驾驶舱相同的只读页面权限。
除 `period` 外可传 `start_date` 与 `end_date`（必须成对出现，起始不得晚于截止，否则 422）：
两者同时存在时覆盖 `period`，所有店铺使用同一组绝对日期。
`period=today|yesterday|week|month|all`（默认 `week`）按越南自然日切分。`week` 和 `month` 分别取含今天的 7 日和 30 日，`today` 取当天已有数据。
「今天」对应 `start_date`、`end_date` 均为越南当天。独立对比接口仍供兼容调用，页面的对比表直接取 `business.comparison`。
经营概览 `business` 返回 `sources` 和 `forecast_quality`，SPU ROI 两个视图的非空模型查询在 `meta.sources` 返回同一来源信息。字段包括 `basis`（intraday、daily、previous_intraday、missing）、`cutoff`、`stale`，含今天时另有 `ads`（latest、oldest、missing、stale，后两项是店数）。

兼容接口查询全部时间时，`shop-comparison?period=all` 与无起止日期的 `cockpit` 均包含越南当天。原 `through_yesterday=true` 兼容参数已于 2026-12-18 移除，显式日期仍优先。
本期截止日不早于越南当天时，`rangeLabel` 追加「本期含今日截至当前」。
接口只计算本期窗口，不返回上期指标、上期计数或上期差额。
返回 `rangeLabel` 和 `rows`。首行为所列店铺汇总（`shopPk=null`），随后为已授权且别名以
3 至 8 店店号开头的 TikTok 店铺。别名为空时使用账号名称。`current` 为期间指标，`days` 按日期排列。
金额为人民币十进制字符串。已确认结算沿用留档成本和汇率，已确认回收的货本为零。
其余订单优先采用可核实的成本。采购单价只取有效维护价，历史成交价不再参与定价。仍缺价的出单件数以
`defaultPurchaseUnitCost`（默认 40 元/件）估算。采购成本按已付款订单计算。总成本另含取消全损货本
和广告成本，净利与广告保本 ROI 使用该成本口径。
无解的比率为 null。
广告按店铺和经营日汇总 `plugin.ad_daily` 商品日报花费。
`defaultPriceLines` 为本期使用默认采购价的明细条数。
`missingPrices` 仍记录缺采购价或件数的明细条数。
缺件数且没有可核实货本时，采购成本和总成本为 null。
`missingSales` 记录缺销售单价或件数的明细条数，涉及的 GMV 为 null。
`unlinkedLines` 记录无法关联商品的明细，已知件数时可按默认价估算货本。
缺销售数据或商品关联且无法从凭据核算贡献时，净利和广告保本 ROI 为 null。
`missingLossQuantities` 为取消全损缺件数且无可核实货本的明细条数，涉及的总成本和净利为 null。

`current.profit` 和 `days[].values.profit` 逐单汇总广告前贡献后扣店铺日广告费。
已核算订单与预测净利共用同一笔净结算额和货本，含取消全损的负结算运费、退款调整与丢件赔付。
取消单不增加 GMV 和单量。已确认全额退款但尚未冲账时不再认列正收入。
未结清时，净利采用可核实的最新处理中账单，缺少凭据时沿用销售结算分量或扣除确认退款后按店铺费率估算，取消全损扣货本。
预测净利仍按下述规则取昨日预测或补估。覆盖率不能表示结算进度。

`days[].values.forecast` 是按越南订单创建日归属的预测净利，`current.forecast` 汇总所选期间。
每单只取一份广告前贡献。已确认结果使用留档的实际净收入、汇率和成本，已回收货品免扣货本。
留档前的历史订单、刚支付的账单和因估价暂未确认的已结清销售按完整 PAID 流水核对，使用当前驾驶舱汇率及采购成本。
有进行中售后时保留对应模型值。取消单按已确认回收、发货前取消或严格全损证据处理，仅凭付款或订单头缺少发货时间无法认定货本已回收。
未结清订单优先取今日最新盘中批次，暂无盘中批次时取越南昨日正式 V15 批次的 `expected_cny`。两者均缺时取昨日最后一次盘中快照，标记为 `previous_intraday`。[丢件赔付、成功退款及处理中流水](../business/profit-forecast-audit.md#经营概览的预测净利)按证据核算或补估。合并后按店铺日扣一次广告费。
无活动日为零，纯广告日为负广告费。有订单且全部无法估值时显示 null。部分缺失时保留已计入订单的金额，广告费仍扣全额。

`rows[]`、`rows[].days[]` 和下述 `series[]` 均附带 `forecast_quality`。按订单计数，含取消单，可能与经营单量不同。
`total_count` 等于已核算或正式预测的 `covered_count`、补估的 `estimated_count` 及未计入的 `missing_count` 之和。
`coverage_rate` 是 `covered_count / total_count` 的十进制字符串，无订单时为 null。汇总重新按笔数计算覆盖率。

兼容接口 `GET /v2/bi/cockpit` 允许单边日期，返回 `totals`、`previous`、`shops`、`top_spus` 与日序列。原 `profit_basis=shop_comparison` 与 `through_yesterday` 兼容参数已于 2026-12-18 移除，`series[].forecast_profit` 不再由此接口返回；预测净利与来源信息见[经营驾驶舱概览](#经营驾驶舱概览)的 `business`。

### 同款视频检索

`GET /v2/video-search/seed?awemeId=<作品号>&near=<bool>&datasetId=<数据集>` 返回同博主、同一快照的原排序前 100 条，`datasetId` 默认 `sq_v1`。`POST /v2/video-search/rank` 接收 `{datasetId, awemeId, throughPk, near, confirmed}`，其中 `confirmed` 最多 20 个首屏作品号，服务端重建原榜与反馈榜并应用冻结 v1.0.0。POST 不持久化查询或点击，两个接口均要求 readonly tier 和 `page:video-search`。

统一响应包含 `datasetId`、`author`、`throughPk`、`totalWorks`、`distinctFiles`、`candidateCount`、`nearThreshold`、`rankerVersion`、`ranking`、`confirmedCount`、`driveIndexUrl` 和 `items[]`。每项含 `rank`、`awemeId`、`videoPk`、`similarity`、`confirmedAllowed`、`replacedByFeedback`。`confirmedAllowed` 仅首屏前 20 条为真，`replacedByFeedback` 标记冻结合并中由反馈榜补入的作品。候选不足 101 个不同文件时 `ranking=base-small-pool`，返回全部原始排序，不应用反馈模型。

作品不存在返回 404，快照冲突返回 409，非法确认返回 422，数据库异常返回 503。页面为 `GET /v2/pages/video-search`，实现与交互见[同款视频检索页设计](../design/video-search-page.md)。

### 管理页批次摘要

`GET /v2/sync/jobs` 仍需 readwrite。每项 latest_run 可为空，有值时仅含 run_id、source、status，优先返回同名排队、执行或待核查批次，否则返回最近批次。last_status 是独立业务审计，next_expected_at 不能证明实际调度时间。暂停定时不撤回已排队任务。手动触发以返回的 run_id 核对，409 重新读取，网络中断后先核对再决定，禁止自动重提。

批次详情 reviews 仅管理员可见动作与时间，其他角色收到空数组。核查证据、凭据及消息正文不对外返回。续期和售后提醒不接受店铺参数。未确认的外部结果进入 needs_review，详见[复查清单](../ops/system-jobs-followups.md)。
