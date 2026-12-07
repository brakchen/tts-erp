# tts-erp External API Guide

This document is the **stable public API contract** for the tts-erp FastAPI
service. The live route list is available at `GET /endpoints`;
this document explains semantics, auth, and conventions.

> **2026-08-29 hard switch**: all legacy v1 endpoints — `/db/*`, `/orders/*`,
> `/finance/*`, `/sync/*`, `/token/*`, `/miaoshou/*` — were **deleted** and
> now return 404. This guide covers only the live v2 contract. The v1-era
> version of this document is in git history.

## TL;DR — quick reference for agents

Use `https://chen.daqiangplatform.com/tts` as the production base URL. Nginx
preserves the `/tts` prefix when forwarding to `127.0.0.1:9878` on the production host (`85.189.59.112`).
For a developer's local instance, use its configured loopback base URL.
See the [deployment runbook](../ops/tts-erp.md#部署拓扑) for environment details.

Every endpoint other than the explicitly-public ones requires one of two
credential kinds:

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
| Auto-generated schema | `GET /openapi.json`, `/docs`, `/redoc` | public |
| LLM-oriented system + data dictionary | `GET /v2/llm-context` | readonly |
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
| SPU 实际 ROI 页面 (HTML) | `GET /v2/pages/spu-roi` | readonly (browser → 302 login) |
| 经营驾驶舱聚合 | `GET /v2/bi/cockpit` | readonly — 窗口汇总/Top SPU 复用 SPU 盈利引擎；日趋势读 `commerce` + `plugin.ad_daily`，日净利由同一 v10 公式按订单归属日重算（不含预计利润）；口径见 [`../design/bi-cockpit.md`](../design/bi-cockpit.md) |
| 重点关注 SPU 页面 (HTML) | `GET /v2/pages/focused-spus` | readonly (browser → 302 login) |
| SPU 盈利表现对比 | `GET /v2/analytics/spu-profit-deterioration` | readonly — 7 天主参考、3 天辅助；现行契约见本文同名章节及 [技术设计](../spu-profit-deterioration/02-technical-design.md) |
| SPU 盈利表现对比页面 (HTML) | `GET /v2/pages/spu-profit-deterioration` | readonly (browser → 302 login)；保留既有页面入口与权限点，不再提供告警配置编辑 |
| SPU image list / upload / delete | `GET /v2/spu-images`, `POST /v2/spu-images/upload-url`, `POST /v2/spu-images/{id}/confirm`, `DELETE /v2/spu-images/{id}` | readonly / readwrite |
| Media asset library | `GET /v2/media/assets[?kind=&status=&keyword=&tag=&digitalHumanId=&excludeDigitalHumanId=]`, `GET /v2/media/assets/tags`, `GET/PATCH/DELETE /v2/media/assets/{id}`, `POST /v2/media/assets/upload-url`, `POST /v2/media/assets/{id}/confirm` | readonly / readwrite |
| Digital humans (personas) | `GET/POST /v2/media/digital-humans`, `GET/PATCH/DELETE /v2/media/digital-humans/{id}`, `POST /v2/media/digital-humans/{id}/assets`, `DELETE /v2/media/digital-humans/{id}/assets/{assetId}` | readonly / readwrite |
| Shared video packs | `GET/POST /v2/media/packs`, `GET /v2/media/packs/{id}`, pack-video and persona-pack associations | readonly / readwrite |
| RunningHub outfit generation | `/v2/runninghub/*`, page `/v2/pages/runninghub` | session `page:runninghub`; GET readonly, all commands (含 config/account/workflow/reconciliation) readwrite; [protocol and recovery](runninghub.md) |
| Media asset / digital human pages (HTML) | `GET /v2/pages/media-assets`, `GET /v2/pages/digital-humans` | readonly (browser → 302 login)；页面权限点 `page:media-assets` / `page:digital-humans` |
| TikTok video publish workflow | `GET /v2/pages/video-publish`, `GET /v2/video-publish/config`, `GET /v2/video-publish/tasks[/{id}]`, `POST /v2/video-publish/tasks`, upload-url, confirm, cancel, retry, replace-upload, verify, `/cleanup/retry`, `POST /v2/video-publish/tasks/{id}/confirm-published`, `PATCH /v2/video-publish/tasks/{id}/settings` | session: page:video-publish + readonly/readwrite action tier; API key: readwrite 即可; page-level scope (every task in the workspace) |
| Browser login / logout / whoami | `GET\|POST /v2/auth/login`, `POST /v2/auth/logout`, `GET /v2/auth/me` | public |
| Change own password | `POST /v2/auth/change-password` | session user (cookie) |
| User & role administration | `GET\|POST /v2/users`, `GET\|PATCH /v2/users/{id}`, `POST /v2/users/{id}/password`, `GET\|DELETE /v2/users/{id}/sessions[/{sessionId}]`, `GET\|POST /v2/roles`, `PATCH\|DELETE /v2/roles/{code}` | **readwrite** + `page:users` 权限点 |
| Intercept request statistics | `GET /v2/intercept/requests/stats` | readonly |
| Analytics cursor has-data / dump ingest (Chrome ext) | `GET /v2/analytics/sync/cursor`, `POST /v2/analytics/sync/dumps` | readwrite + scope |
| Order / logistics reconcile and dump ingest (Chrome ext) | `POST /v2/order-sync/{reconcile,has-data,dumps}` | readwrite + scope |
| alibaba-collector 1688 买家订单采集 dump ingest (Chrome ext) | `POST /v2/alibaba-sync/{has-data,dumps}` | readwrite |
| buy-assistant 退款管理台账（妙手采购助手插件） | `GET\|POST /v2/buy-assistant/refunds`, `PATCH\|DELETE /v2/buy-assistant/refunds/{orderNo}` | GET readonly；写 readwrite；全站共享一份列表 |
| buy-assistant 支揽率供应商台账（1688 图搜页） | `GET\|POST /v2/buy-assistant/suppliers` | GET readonly；写 readwrite；全站共享一份台账 |
| Start TikTok seller authorization | `GET /v2/oauth/tiktok/authorize` | **readwrite** or above (handler-enforced) |
| TikTok OAuth redirect target (new-shop onboarding) | `GET /v2/oauth/tiktok/callback?code&state` | **public** — see [`docs/api/tiktok-shop-oauth.md`](tiktok-shop-oauth.md) |

店铺展示优先使用非空 `shop_alias`，否则使用 `account_name`。店铺接口继续分别返回这两个字段；广告明细/筛选的 `shop_name` 及盈利接口 `meta.fee.per_shop[].shop_name` 返回按此规则解析的展示名，广告店铺排序也采用该名称。

Key gotchas (read these before writing code):

- **Filter by internal ids, not shop_id.** v2 list endpoints take
  `shop_pk` / `spu_pk` (internal bigint PKs).
  Resolve a TikTok `shop_id` once via
  `GET /v2/commerce/channel-accounts?platform=tiktok` →
  `shop_id`. Passing `?shop_id=` is **silently ignored**
  (FastAPI drops unknown query params) and you get an unfiltered list.
- **Pagination is `limit` + `offset`** (no cursors in v2). `limit` is
  1..500, default 100 (200 on `missing-cost-products`).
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
   走**同一张路由角色矩阵**；页面路由以及视频发布 API 还要求对应的
   `page:<id>` 权限点（视频发布为 `page:video-publish`）。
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
`AccessGrant`, so `off` and `shadow` semantics remain consistent through the
handler.

Public (API-key auth-exempt) paths: `/healthz`, `/endpoints`, `/openapi.json`,
`/docs`, `/redoc`, `/docs/oauth2-redirect`, `/v2/auth/login`,
`/v2/auth/logout`, `/v2/auth/me`, `/static/*`. Docs paths can still be protected
by `TTS_ERP_DOCS_USER` / `TTS_ERP_DOCS_PASSWORD`; classification uses the
route-relative path and therefore also covers `/tts/docs` deployments.

**Errors**:

- `401 missing bearer token` — no credential sent
- `401 invalid, disabled or expired api key` — credential not recognised
- `403 requires <role>` — key recognised but lacks the role for this path
- `403 requires page:<id>` — session user lacks the page permission point
  (page routes, `/v2/video-publish*` → `page:video-publish`, the
  `/v2/users*` / `/v2/roles*` APIs, which map to `page:users`, and — since
  P1 — every data endpoint mapped in
  `tts_erp_v2/accounts/route_pages.py`); shared endpoints list every
  consuming page as **any-of**, so holding one listed point is enough;
  API-key credentials are not subject to page permission points

The mode is set by env `TTS_ERP_AUTH_MODE=off|shadow|enforce`. In
`enforce` (production default since 2026-08-20) the service returns the
error; in `shadow` the would-deny is only logged and never redirected or
rejected; `off` bypasses middleware and handler role gates entirely
(development only). Invalid mode values are logged and fail closed as `enforce`.
Enforced 401/403 requests, including browser 302 attempts, consume the shared
denied-request rate-limit budget before response presentation is selected.

The P1 page gate (route → page-permission mapping in
`tts_erp_v2/accounts/route_pages.py`) has its **own** switch:
`TTS_ERP_PAGE_GATE_MODE=enforce|shadow`. Production default is `enforce`
(2026-12-07); `shadow` is the emergency rollback that stops denying and only
writes `page_gate_shadow` / `would_deny` records to stderr; invalid values
fail closed as `enforce`. The switch needs a process restart to be observed.
It only covers the gates added in P1 and only applies to session users — the
pre-existing page gates (`/v2/pages/*`, `/v2/users*`, `/v2/roles*`,
`/v2/video-publish*`, `/v2/daily-video*`, `/v2/runninghub*`) stay enforced
regardless of the switch.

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

### Commerce (`/v2/commerce/*`, all readonly GET)

All list endpoints accept `limit` (1..500, default 100) + `offset` (≥0).

| Endpoint | Extra query params | Returns |
| --- | --- | --- |
| `GET /v2/commerce/channel-accounts` | `platform` (e.g. `tiktok`) | list of `{id, platform, shop_id, account_name, shop_alias, region, seller_type, status, opened_date, credential_id, service_id, app_credentials_configured, synced_at}`；`shop_alias` 是人工维护的可空店铺别名，管理列表的 `q` 可搜索别名；响应头 `X-Total-Count` 是同一过滤条件下、分页前的店铺总数。`credential_id` 非空 = 已 OAuth 授权走 API 同步；`app_credentials_configured` 只表示 service_id 有可解析 App pair，不泄露 Secret |
| `GET /v2/commerce/channel-accounts/{shop_pk}` | — | one account; 404 if unknown |
| `GET /v2/commerce/channel-accounts/by-external/{shop_id}` | [`api/channel-accounts-by-external.md`](channel-accounts-by-external.md) | reverse-lookup by upstream shop_id; `?platform=tiktok` default; 404 if unknown |
| `GET /v2/commerce/channel-accounts/{shop_pk}/order-stats` | — | `{order_count, payment_amount_sum}` aggregate (0/0 when empty) |
| `GET /v2/commerce/channel-products` | `shop_pk`, `status`, `q`, `has_orders`, `missing_purchase_cost`; `sort` 为 `id`（默认）、`created_at`、`updated_at`、`unit_cost` 或 `status`，`order` 为 `asc`（默认）或 `desc` | SPU list: `{id, shop_pk, spu_id, title, status, unit_cost, currency, cost_method, purchase_unit_cost, source_created_at, source_updated_at}`；`unit_cost` 为统一生效采购价，`cost_method` 有价时为 `PURCHASE_PRICE`、缺价时为 `null`；`purchase_unit_cost` 保留已核实历史成交价；`unit_cost` 排序使用生效采购价；`q` 在服务端对 `spu_id/title` 做大小写不敏感子串过滤；`missing_purchase_cost=true` 仅筛无生效采购价的 SPU（`missing_manual_cost` 为兼容别名）；`X-Total-Count` 返回分页前总数 |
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
| `PATCH /v2/reporting/focused-spus/{shop_pk}` | readwrite | body `{"addSpuIds": [...], "removeSpuIds": [...]}`；单次最多 500 个 ID、整批原子校验、移除为软删除；返回有界 `{shopPk,total,addedSpuIds,removedSpuIds}`。Cookie mutation 必须带 `X-Requested-With: tts-erp` |

Focused membership 按 `(shop_pk, spu_id)` 隔离；每店 active 关注总数没有业务上限。新增 ID 必须属于路径店铺；add/remove trim/去空/去重后重叠返回 422。详见 [`analytics/focused-spus.md`](../design/focused-spus.md)。

采购价由 `tts_erp_v2.reporting.purchase_cost` 统一解析：当前维护记录
（`procurement.manual_product_costs.valid_to IS NULL`）优先；没有维护记录时，
使用同店同 SPU 已核实的历史成交价。历史成交价必须为 `matched_shop`、正数 CNY，
且有成交时间；取最新成交时间，同一时间出现不同价格时不采用该历史来源。
列表、详情、缺价筛选和盈利解析共用这一生效规则。

商品 API 使用 `cost_method=PURCHASE_PRICE`，不再按维护记录的历史表名返回 `MANUAL_ENTRY`。
`/v2/reporting/manual-costs` 的 GET/POST 保留为 `/v2/reporting/purchase-prices`
的兼容别名。妙手采购价**同步任务**已停用，但已保存的有效历史成交价仍参与上述解析；
后续采购价由工作台维护，详见[部署手册](../ops/tts-erp.md)。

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
[`fx-exchange-rates.md`](../design/fx-exchange-rates.md). **Agent 快速操作版（在哪查汇率、
怎么用参数换汇、红线）见 [`fx-agent-handbook.md`](../guides/fx-agent-handbook.md)。**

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
| `GET /v2/sync/status` | readonly | → `{server_time, jobs: [{job_name, interval_seconds, last_run_at, last_finished_at, last_status, last_error, next_expected_at, lag_seconds, cycles_late, severity}]}`。周期取自 `sync_worker.scheduler.JOBS` 注册表（单一真相源），运行记录取自 `integration.sync_jobs`（tiktok 作业按 shop 扇出多行，按 job_name 聚合取最新一行）。红灯规则：`now - last_run_at >= 2 × interval_seconds` → `severity="crit"`；≥1 周期 `"warn"`；周期内 `"ok"`；从未运行或注册表外 job `"unknown"`。只读、零上游外呼。 |
| `GET /v2/sync/freshness?shop_pk=` | readonly | SPU ROI 页头四类同步时间。→ `{server_time, shop_pk, shop_id, sources: [{key, label, synced_at, scope, basis, job_name, last_status, severity, detail, stale_48h}]}`，`sources` 固定为 `ads` / `orders` / `logistics` / `miaoshou`。广告：`max(plugin.ad_daily.updated_at, plugin.ad_today.updated_at)`，`seller_id = shop_id`。订单 / 物流：该店 `integration.sync_jobs` 中 `extra.shop_id` 归因的最近成功 `finished_at`（`tiktok.orders` / `tiktok.logistics`）；尚无归因行时回退 `integration.sync_cursors.updated_at`（`scope=shop_id`）。妙手：注册表内 `miaoshou.*` 最近一次成功，`scope="system"`。2026-12-04 起四类来源统一按最近同步时间判灯：`server_time - synced_at > 48h` 为 `severity="crit"`、`stale_48h=true`；恰好 48 小时及以内为 `ok`、`false`；`synced_at=null` 为 `unknown`、`false`。不返回 `warn`，最近失败只反映在 `last_status` / `detail`，不改变颜色。未知 `shop_pk` 为 404。只读、零上游外呼。前端不得自行计算阈值，只按字段渲染颜色和滞后提醒；控制台 `/v2/sync/status` 仍按作业周期判灯。 |
| `GET /v2/sync/jobs` | readwrite | 周期任务管理页的数据源：返回 `JOBS` 定义、`enabled` 启停状态、最近运行状态，以及可手动选择的 TikTok 店铺列表（保留 `account_name`，附带可空 `shop_alias` 供页面优先展示）。启停状态持久化在 `integration.sync_cursors` 的保留命名空间 `scheduler.job_controls`。 |
| `GET /v2/pages/sync-jobs` | readwrite | 定时任务管理 HTML 页面（侧边栏入口）。页面可查看任务；readwrite 会话可立即执行任务、切换周期启停。 |
| `PATCH /v2/admin/sync-jobs/{job_name}/enabled` | readwrite | body `{"enabled": false}`：启用/停用周期 tick。只影响 APScheduler 自动触发；手动触发仍可执行。Cookie mutation 必须带 `X-Requested-With: tts-erp`。 |
| `POST /v2/admin/sync-jobs/{job_name}/trigger` | readwrite | body 可选 `{"shop_id": "..."}`。TikTok 店铺级任务传 `shop_id` 时只跑该店，省略则按当前授权店铺 fan-out；系统级任务不接受 `shop_id`。返回 200 accepted，表示已提交 API 后台任务；最终运行结果异步写 `integration.sync_jobs`，调用方需稍后刷新状态查看。 |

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

| Enum compatibility endpoint | Role | Contract |
| --- | --- | --- |
| `GET /v2/config/enum-map` | readonly | Only the published enum payload projected as `{enumType:{enumValue:labelZh}}`; missing/unpublished/invalid state returns 503. Explicit retirement or valid empty entries returns `{}`. |
| `GET /v2/config/enum-map/list` | readonly | Retired management endpoint, returns 410 under its existing read authorization. |
| `PUT /v2/config/enum-map`, `DELETE /v2/config/enum-map/{id}` | readwrite | Retired writers, return 410 after authorization and cookie CSRF checks. No legacy writes or implicit publication. |
| `GET /v2/pages/enum-map` | readwrite + page:runtime-configs | 303 to `/v2/pages/runtime-configs?configKey=ui.enum_map.v1`, preserving deployment prefix. Old page grants do not imply destination access. |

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
| `GET /v2/pages/manual-costs` | readonly | Server-rendered operator console（店铺切换、全部 SPU / 最近提交、仅展示未登记 SPU 的后端筛选、采购价录入）。Browser without a session → 302 to `/v2/auth/login`. Static assets under `/static/*` are readonly-classified too. |
| `GET /v2/pages/spu-roi` | readonly | SPU 实际 ROI 看板。与重点关注页共享 `frontend/src/pages/spu-profitability/` React 模块、AppShell 和现有数据 API；标准页默认店铺当地 T-1。 |
| `GET /v2/pages/bi-cockpit` | readonly + `page:bi-cockpit` | 经营驾驶舱。**服务端没有默认窗口，也没有跨度上限**：开始/结束日期可单边或都不传，两端都不传即全历史。全部店铺时日界取决于数据源——`data_source=engine` 走利润引擎的 UTC 日界，`data_source=preagg` 走各店本地日界，页面会标注。KPI/净利/ROI 来自 `/v2/analytics/spu-roi` 同一引擎；日趋势（含逐日净利与**按天四个 ROI**）与店铺对比来自 `commerce.sales_orders` + `plugin.ad_daily` 及同一 v10 公式，预聚合可用时改读 `analytics.bi_shop_daily`。每日趋势图与四个 ROI 图的日期轴、金额轴支持滚轮与滑块缩放（订单数轴不参与）。不提供自助查询构造。 |
| `GET /v2/pages/spu-profit-deterioration` | readonly + `page:spu-profit-deterioration` | 保留既有入口的 SPU 盈利表现对比。只读消费同名 analytics API；默认 7 天、辅助 3 天，店铺/精确内部 SPU/活动范围/日期/分页可恢复。显示两期盈利原值、展示变化、订单/广告消耗、无单投放事实和来源限制；旧结果可读，日期不得超过后台上限；详情进入同店业务 SPU 与明确经营日期。没有阈值、severity/state/sample/layer、告警数量或配置写操作。 |
| `GET /v2/pages/focused-spus` | readonly | 重点关注 SPU。共用 React 盈利汇总、表格、分页和五明细；关注清单由既有 focused API 持久化，默认不限经营日期。 |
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

### TikTok video publishing (`/v2/video-publish/*`)

The browser workbench and API-key publishing clients store tasks through the same API in the `publishing` schema; both keep Artemis/ADB server-side. Authorization is **page-level**: `page:video-publish` plus the route's role tier grants read of every task and every legal action, and nothing is filtered by creator (`createdBy*` stays audit-only). This follows the confirmed design in [`../video-publish/02-technical-design.md`](../video-publish/02-technical-design.md) §9/§20. `POST /tasks` returns `201` for a new upload
票据 and `200` for an owned idempotent replay with the same payload; idempotency keys stay owned by their creator (a replay under another principal's key is `404 TASK_NOT_FOUND` without
metadata), while list/detail/state-changing operations are page-scoped. Cookie-authored
mutations must send `X-Requested-With: tts-erp`; API-key clients are exempt from CSRF/page-permission checks and `/v2/video-publish/*` accepts **readwrite-tier API keys** like any other route. Session role/page-permission behavior is unchanged.

| Endpoint | Role | Notes |
| --- | --- | --- |
| `GET /v2/pages/video-publish` | page:video-publish | Browser publishing workbench; page access follows the authenticated page permission. |
| `GET /v2/video-publish/config` | readonly + page:video-publish | Limits, masked target, fresh Worker liveness, server-owned readiness (`ready|busy|offline|locked|unknown`) covering ADB/unlock, TikTok package, Artemis, MinIO, and active device cleanup; `canWrite`/`writeBlockReason` explain why queueing is blocked. There is no `maxPublishAttempts` (the publish budget is retired) and no diagnostics role gate. No credentials or signed URLs. API keys are exempt from page permission points. |
| `GET /v2/video-publish/tasks/current` | readonly + page:video-publish | Page-visible current task **per device** (`tasks[]`, multi-device parallelism) plus filter-independent polling summary. API keys are exempt from page permission points. |
| `GET /v2/video-publish/tasks` | readonly + page:video-publish | Page-scoped history (not filtered by creator); `status`, `limit`, and opaque `(created_at,id)` keyset `cursor` filters. Queued snapshots include `queuedAt`, device-ordered `queuePosition`, and status/stage labels. API keys are exempt from page permission points. |
| `GET /v2/video-publish/tasks/{task_id}` | readonly + page:video-publish | Page-scoped detail; `paramsLockedAt` reports the permanent parameter freeze, `confirmation` reports the manual-confirmation audit (`null` for legacy auto-success rows, never fabricated). `includeDiagnostics=true` adds the redacted attempt dump for any page holder — there is no admin-only diagnostics gate. API keys are exempt from page permission points. |
| `GET /v2/video-publish/metrics` | readonly + page:video-publish | Content-free **page-level global** gauges: tasks-by-status, attempts-by-kind/status, queue/running/review, cleanup `devicePending/deviceFailed/spoolPending/spoolFailed` (MinIO objects are retained and have no cleanup gauge), `currentStageAgeSeconds`, and Worker-heartbeat age; these snapshots are not monotonic counters or completed-stage histograms. Completed-stage duration is emitted as controlled `duration_ms` on `publish_transition`. No owner scoping and no admin-only aggregate. API keys are exempt from page permission points. |
| `POST /v2/video-publish/tasks` | readwrite + page:video-publish | A genuinely new task requires a fresh ready Worker heartbeat or returns retryable `503 PUBLISH_WORKER_UNAVAILABLE`; owned idempotent retrieval/replay remains available without Worker readiness. Creation allocates a unique upload generation/key, persists expiry, and returns a short-lived PUT ticket. Presign failure is retryable `503 OBJECT_STORE_UNAVAILABLE`. API keys are exempt from page permission points; readwrite-tier keys suffice. |
| `POST /v2/video-publish/tasks/{task_id}/upload-url` | readwrite + page:video-publish | Without holding a task-row lock: claims this edit optimistically via a guarded `rowVersion` UPDATE (a concurrent editor receives structured 409), revalidates awaiting-upload/generation, signs, persists the monotonic maximum expiry and advances `rowVersion` before exposing the URL. A stage race returns structured 409 and discards the unreturned URL; presign failure is retryable `503 OBJECT_STORE_UNAVAILABLE`. API keys are exempt from page permission points; readwrite-tier keys suffice. |
| `POST /v2/video-publish/tasks/{task_id}/replace-upload` | readwrite + page:video-publish | Reopens a `failed` task whose object was deleted so the operator can upload a replacement under a never-reused generation/key. MinIO objects are now retained forever, so no task can newly satisfy that precondition and the endpoint is factually dormant until a migration changes it (see [`../video-publish/03-implementation-plan.md`](../video-publish/03-implementation-plan.md) §遗留现状). API keys are exempt from page permission points. |
| `POST /v2/video-publish/tasks/{task_id}/confirm-upload` | readwrite + page:video-publish | HEAD-verifies existence, exact size, explicit `video/mp4`, and stores the confirmed ETag. Worker download uses conditional `If-Match` against that exact single-part or multipart ETag, so replacement/missing objects fail before device staging or attempt creation. Storage transport failures are retryable 503, while missing/size/MIME/blank-ETag validation errors have distinct stable retryable codes and leave the task awaiting upload. API keys are exempt from page permission points. |
| `POST /v2/video-publish/tasks/{task_id}/cancel` | readwrite + page:video-publish | Allowed only while `paramsLockedAt` is null: a pending task goes straight to `cancelled/done`, a running pre-admission round sets the server-side `cancel_requested` flag (not part of the snapshot payload) and the Worker stops at the next stage boundary, and an in-flight admission returns `409 TASK_SUBMITTING`. An already-admitted task is refused with `409 TASK_ALREADY_SUBMITTED` and no Artemis stop is sent. Cancelling never deletes the MinIO object. API keys are exempt from page permission points; readwrite-tier keys suffice. |
| `POST /v2/video-publish/tasks/{task_id}/retry` | readwrite + page:video-publish | Re-queues a `failed/done` task with no active attempt. There is **no attempt ceiling and no publish budget**; history attempts stay for display only. Returns the new `queuedAt`/`queuePosition`. API keys are exempt from page permission points. |
| `POST /v2/video-publish/tasks/{task_id}/verify` | readwrite + page:video-publish | Requests verification for an ambiguous result. API keys are exempt from page permission points. |
| `POST /v2/video-publish/tasks/{task_id}/cleanup/retry` | readwrite + page:video-publish | Retries eligible **device** and **spool** cleanup without changing business status. `object` is not a retryable resource any more: MinIO objects are retained forever. API keys are exempt from page permission points. |
| `POST /v2/video-publish/tasks/{task_id}/confirm-published` | readwrite + page:video-publish | The only path to `succeeded`. One transaction locks the task, requires `status IN (needs_review,failed)` + `stage=done` + no active attempt, writes one `video_publish_confirmations` audit row (operator = authenticated principal, timestamp = database `now()`, never client-supplied), and flips the task to `succeeded`. The partial unique index on `(task_id) WHERE action='confirm_published' AND to_status='succeeded'` makes a repeat click or a concurrent second operator replay the first confirmation with `200` and identical facts instead of overwriting them. It touches neither the phone nor MinIO, and there is no undo endpoint. API keys are exempt from page permission points. |
| `PATCH /v2/video-publish/tasks/{task_id}/settings` | readwrite + page:video-publish | Edits `prompt`, `deviceSerial`, and `appPackage` before submission only. Refused with `409 TASK_ALREADY_SUBMITTED` once `paramsLockedAt` is set (that refusal wins over every other check, so no partial write happens) and with `409 TASK_BUSY` while the task is running. Video and caption are not editable here; the server-appended mandatory safety clause is not in scope. API keys are exempt from page permission points. |

Publishing errors use `code`, `message`, `retryable`, and `requestId`. Stateful 409 responses additionally include `rowVersion` and `allowedActions`; clients must redraw actions from that response rather than infer them locally. `attemptCount`/`publishAttemptCount` are append-only created publish-attempt counts and are **not** a retry budget: manual retries are unlimited and `retryBudgetUsed` is no longer emitted.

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

- `GET /v2/media/packs` returns `{items, total, nextCursor}` with `{packId, name, videoCount}` items. Optional `digitalHumanId` or `excludeDigitalHumanId` scope the results. Pass the prior `nextCursor` to continue. `GET /packs/{packId}` returns the same item shape.
- `POST /v2/media/packs` takes `{name, assetIds, creationToken, digitalHumanId?}` and returns 201. A UUID creation token identifies one logical create request. A replay returns the same pack. An optional persona is associated in the same transaction.
- `POST /v2/media/packs/{packId}/videos` takes `{assetIds}` and returns the updated pack. Writes accept up to 200 IDs per request and only confirmed library videos. Repeated video IDs resolve to one membership.
- `DELETE /v2/media/packs/{packId}/videos/{assetId}` returns 204 and removes membership. The original asset stays in the library.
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

SPU 盈利主端点和四个懒加载钻取端点是稳定的 readonly API。完整的当前实现、目标契约、字段矩阵、示例、页面交互、快照、预测隔离和验收要求集中在 [`docs/design/spu-profitability-technical-design.md`](../design/spu-profitability-technical-design.md)；业务公式和日期口径唯一来源是 [`docs/business/spu-profitability.md`](../business/spu-profitability.md)。本节只保留全局导航，避免在 API 总览中维护第二套盈利契约。

| Endpoint | Role | Purpose |
| --- | --- | --- |
| `GET /v2/analytics/spu-roi` | readonly | SPU 盈利主表、完整范围 `totals` 与 meta。`listed_only=true` 只返回目录状态 ACTIVATE（已上架）的 SPU，与 `include_all` 解耦。带 `shop_pk` 时同一响应额外返回件数加权的 `items[].priceStats`/`priceCoverage` 与 `totals.priceStats`/`totals.priceCoverage`（采购/原价/实付 × 均值/中位数，CNY 四位小数或 `null`），并接受六个独立排序标识 `purchasePriceMean`、`purchasePriceMedian`、`originalSalePriceMean`、`originalSalePriceMedian`、`paidPriceMean`、`paidPriceMedian`；契约见 [`../design/spu-price-statistics.md`](../design/spu-price-statistics.md)。每行另附当前广告投放状态 `ad_delivery`：`code` ∈ `active`（投放中）/`inactive`（未投放）/`unobserved`（尚未同步）/`none`（无投放记录），含 `activeCampaignCount`、`linkedCampaignCount`、`observedCampaignCount`、`detail`、`observedAt`、`isStale`；这是与报表日期窗口无关的当前态，campaign→SPU 链接复用 ad_daily product 维度，per-campaign 状态解释唯一出口为 `campaign_status_view` |
| `GET /v2/analytics/spu-roi/{spu_pk}/orders` | readonly | 订单与物流证据 |
| `GET /v2/analytics/spu-roi/{spu_pk}/settlements` | readonly | 结算组件证据 |
| `GET /v2/analytics/spu-roi/{spu_pk}/cases` | readonly | 售后证据 |
| `GET /v2/analytics/spu-roi/{spu_pk}/ads` | readonly | 广告证据 |
| `GET /v2/pages/spu-roi` | readonly HTML | 标准 SPU 盈利页面 |
| `GET /v2/pages/focused-spus` | readonly HTML | 重点关注 SPU 页面 |

主端点的 `totals` 返回完整入选范围的 `net_revenue`（当前净收入）和
`cogs_total`（总采购成本），均为 CNY 四位小数字符串，不受分页影响；
空范围为 `"0.0000"`。`strict_full_loss_cost` 是总采购成本的其中项。
字段矩阵见 [技术契约 §6.7](../design/spu-profitability-technical-design.md)，
成本口径与示例见 [业务 §5.4](../business/spu-profitability.md#54-当前成本利润与-roi)。

鉴权沿用本文件前文的 readonly 角色矩阵、API key/session 方式、限流和标准错误；盈利 GET 不写入数据。`/v2/analytics/sync/*` 是 Chrome 扩展 ingest 的另一组 readwrite+scope API，不属于盈利查询契约。

### Analytics — SPU 盈利表现对比 (`/v2/analytics/spu-profit-deterioration`)

现行功能依据 [PRD v3](../spu-profit-deterioration/01-product-proposal.md)，字段依据
[技术设计 §5](../spu-profit-deterioration/02-technical-design.md)。盈利由 canonical
`analytics.spu_profitability` 在同一个只读一致性快照计算，浏览器仅做展示变化。
本节替代旧物化告警契约；URL 与权限不变，但旧告警筛选/返回字段已退休。

| 参数 | 规则 |
| --- | --- |
| `shop_pk` | 必填内部正整数店铺主键，不接受上游 shop_id |
| `spu_ids` | 重复参数；1..100 个内部正整数SPU主键；精确调查绕过活动排除，不退回整店 |
| `window_days` | 单一 `7`（默认）或 `3`；1/全部/多窗口返回422 |
| `activity` | `recent`默认或`all`；recent以截至日近7天固定范围，普通累计至少3单且近期有单；近期零单正广告费例外保留 |
| `anchor_date` | 店铺当地ISO日期；默认后台最新可用日；更晚日期422，不静默换日期；历史可读 |
| `limit` / `offset` | 1..500（默认100）/ >=0；只影响列表 |

`layer`、`severity`、`state`、`sample` 不再受支持，须明确拒绝而非静默忽略。

响应 `{items,total,totals,meta}`：

- `items` 每SPU一条：`shopPk`, `spuPk`, `spuId`, `windowDays`, `anchorDate`；
  `previousRoi/currentRoi`, `previousNetProfitCny/currentNetProfitCny`,
  `previousSpendCny/currentSpendCny` 为Decimal字符串或null；
  `previousOrderCount/currentOrderCount` 为整数或null；
  `previousNoOrderAdSpend/currentNoOrderAdSpend` 为服务端事实bool或null（未知不冒充零单）；
  `previousRoiUnavailableReason/currentRoiUnavailableReason`, `warnings`, `basisCalculatedAt`；
  `drilldown.pageUrl` 为同店业务SPU ID及经营日期的完整页面链接，API链接则遵循目标API的主键契约。
- `totals`：`analysisSpuCount`, `previousOrderCount`, `currentOrderCount`, `unavailableReason`；
  按完整已应用范围去重，不受分页影响。订单跨SPU全局COUNT DISTINCT，不相加行数。
  不可用值为null并说明原因；`total`仅为分页记录数，无告警统计。
- `meta`：`requestId`, `shopPk`, `anchorDate`, `latestAvailableDate`, `windowDays`,
  `reportingTimezone`, `periods.current/previous.{startDate,endDate}`, `dataAsOf`,
  `calculatedAt`, `stale`, `coverage`, `warnings`, `activityBypassed`, `scopeDescription`。
  `dataAsOf`是实际数据日期，不用计算时间冒充更新；`coverage`披露多源观测、推定方法和具体限制，
  不声称已经穷尽所有上游采集。必要来源缺失或已知事实缺口不能返回成功全零/空列表。

ROI正、零、负数可计算时均保留；无解才null并解释。NULL/空白/未知订单状态不冒充零单或无单投放资格。
已完成但未结算退款的必要金额缺失时，仅相关SPU/周期的ROI和净利润不可用，已知订单数、广告费和其他SPU/周期保留；
已有有效SETTLEMENT（含零结算）的实际指标按canonical结算分支保留，不因不再需要的售后金额字段为空而遮盖。
售后/结算通用同步诊断只在`meta.warnings`披露；未解决或未归属店铺的诊断记录本身不使所有SPU/期间盈利为空。
具体必要事实缺失继续按实际影响范围限制指标，不能把已有估值描述为最终会计利润或完整采集认证。
展示百分比仅上期>0且两期有值；展示差额/百分比不决定资格、事实标记、状态或总计。
历史估值可随成本/汇率/已确认退款变化。

2xx表示读取处理完成；401未认证、403无权限、422非法参数/日期、503必要来源或读取不可用。
错误包含请求编号，日期越界错误包含`latestAvailableDate`。旧结果允许200并`stale=true`说明“数据未更新”，
不会因旧告警任务disabled、旧配置版本或单纯过期而拒读；刷新不承诺同步/重算。

旧告警job/config/物化表因独立消费者和生产迁移边界保留，不再控制本页或通过本页发布配置。

### Analytics Sync (`/v2/analytics/sync/*`)

Mounted under tts-erp at `/v2/analytics/sync/*`（2026-09-02 从
`/v1/analytics/sync/*` 单挂载硬切，无 /v1 别名；再早的 standalone
:9878 进程已于 2026-08-30 退役）。Powers the `tk-adv-cost-monitor` Chrome
extension. Auth requires **readwrite** role plus a per-seller scope grant
(the api_key's `scopes` array). Full protocol lives in
[`analytics/dump-architecture.md`](../archive/dump-architecture.md);
[`analytics/range-aggregate-history-sync.md`](../archive/range-aggregate-history-sync.md)
is the v3 区间聚合方案（2026-09-07 起，插件端 v3 + 服务端双模式）；
this section is the agent-facing quick reference.

#### `GET /v2/analytics/sync/cursor`

双模式预检（dump architecture + v3 range-aggregate）：

- **v3 coverage（带 `kind=history|today` + `campaignId`）**：返回该
  `(scope, endpoint, campaign)` 的 live 行状态 `{kind, hasRow, dayStart,
  dayEnd, capturedAt}`。plugin 据此决策 history 是否已 settled（无行 / 区间
  不匹配 → 抓取整段；精确覆盖 → 跳过）。
- **legacy has-data（无 `kind` + `day`）**：查该
  `(scope, endpoint, day[, campaignId])` 是否已被覆盖（daily 单日 或 live 区间含该日）。
  `hasData: true` → 跳过该天的抓取（防风控）。

work-list 模式（`items` / `nextRequiredDay` / `pageSize` / `cursor` /
`timezone`）已随 dump architecture 删除（见 `analytics/dump-architecture.md`）。

Query parameters:

| name | type | notes |
| --- | --- | --- |
| `sellerId` | string | required, ≤ 128 chars |
| `advertiserId` | string | required, ≤ 128 chars |
| `endpoint` | string | required；必须在 dump 白名单（见下） |
| `kind` | string | optional；`history`/`today` 时启用 v3 coverage 模式 |
| `campaignId` | string | coverage 模式必带；legacy 模式可选 |
| `dayStart` / `dayEnd` | date | optional（coverage 模式请求冗余回显） |
| `day` | date | legacy 模式必带, `YYYY-MM-DD` |

`endpoint` 白名单（server 据此推导 `storageKey`）：

- `/oec_ads/shopping/v1/oec/stat/post_product_list` → `productAnalyses`
- `/oec_ads/shopping/v1/oec/stat/post_session_list` → `sessionAnalyses`
- `/oec_ads/shopping/v1/oec/stat/campaign_opt_log_list` → `campaignChangeLogs`

白名单外的 endpoint → `400 SCHEMA_INVALID`。coverage 模式缺 `campaignId` /
非法 `kind` → `400 SCHEMA_INVALID`。

coverage 响应示例（`code: 0`）：

```json
{
  "code": 0,
  "requestId": "req-…",
  "data": {
    "endpoint": "…/post_product_list",
    "storageKey": "productAnalyses",
    "kind": "history",
    "hasRow": true,
    "campaignId": "campaign-1",
    "dayStart": "2026-07-01",
    "dayEnd": "2026-09-05",
    "capturedAt": "2026-09-05T12:00:00.000Z"
  }
}
```

legacy has-data 响应仍为 `{day, endpoint, storageKey, hasData[, campaignId]}`。

#### `GET /v2/analytics/sync/coverage`

批量 coverage 查询（方案 B）：一次返回所有 campaign 的日级覆盖数据。

Auth：**readwrite** + per-seller scope grant（同 `/cursor` 和 `/dumps`）。

Query parameters:

| name | type | notes |
| --- | --- | --- |
| `sellerId` | string | required, ≤ 128 chars |
| `advertiserId` | string | required, ≤ 128 chars |
| `endpoint` | string | required；必须在 dump 白名单（同 `/cursor`） |
| `kind` | string | required；仅 `daily` |
| `startDay` / `endDay` | date | `kind=daily` 时必带，`YYYY-MM-DD`；`startDay` ≤ `endDay` |
| `campaignId` | string[] | optional；可重复传入本轮完整计划集合。服务端会为没有任何覆盖的计划返回空 `coveredPeriods`，避免冷启动计划被误判为响应缺失 |

`endpoint` 白名单（同 `/cursor` 和 `/dumps`）：

- `/oec_ads/shopping/v1/oec/stat/post_product_list` → `productAnalyses`
- `/oec_ads/shopping/v1/oec/stat/post_session_list` → `sessionAnalyses`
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
| `today` | `campaignId`, `day`, `rows` | 商品指标写 `plugin.ad_today`，同事务归档原始响应 |
| `campaignSnapshot` | `snapshotId`, `page`, `pageCount`, `rows` | 当前计划状态写 `plugin.ad_campaigns`，同事务归档；无单一 `campaignId/day` |

所有分支携带 `endpoint`, `method`, `request`, `response`, 带时区的 `createdAt`，
顶层携带 `scope: {sellerId,advertiserId}`，可带 `requestId`。旧 `capturedAt` 只作
兼容别名，新插件使用 `createdAt`。`daily/today` 的计划操作日志 endpoint 仍由
现有日志解析器处理，不向商品费用表写入伪造行。历史费用按自然键 upsert，支持
延迟归因校准；当前计划状态有独立的采集时间单调保护，不依赖费用 coverage。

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
（任一关联计划 active 即 `active`；有关联无 active 为 `inactive`；
从未消耗链接为 `none`；有链接但全部无观察为 `unobserved`），
聚合函数 `spu_ad_delivery_view` 只组合 `campaign_status_view`，不复制状态映射。
旧广告金额、指标和时间筛选保持原语义。SPU 广告明细新增 `seller_id/advertiser_id`
标明完整计划归属，避免不同店铺或广告账户的同号计划混合。

| HTTP / code | 含义 | 重试 |
| --- | --- | --- |
| 400 `MALFORMED_JSON` / `SCHEMA_INVALID` / `UNSUPPORTED_PROTOCOL_VERSION` | JSON、结构或版本不合法 | 否 |
| 401 / 403 `SCOPE_DENIED` | 无凭证、角色或 scope 不匹配 | 修复授权后 |
| 413 `PAYLOAD_TOO_LARGE` | 整页 body 超过 2 MB | 减小源分页后 |
| 422 `INVALID_CAMPAIGN_SNAPSHOT` | 源响应失败、结构缺失、分页/状态行/采集时间不合法 | 修复采集后 |
| 429 | 限流 | 按 `Retry-After` |
| 500 `INTERNAL_ERROR` | 持久化失败，整页回滚 | 是，保留原 `createdAt` |

生产上线先由人工执行 `0078_ad_campaign_status` 迁移及 API 发布，再发布插件。
旧插件 `daily/today` 无需同步升级；新插件遇旧服务端拒绝须保留失败，不得记录成功。

### buy-assistant 退款管理（`/v2/buy-assistant/refunds`）

buy-assistant（妙手 ERP 采购助手）插件「退款管理」tab 的后台留存。
记录是**运营手工维护的台账**（点「取消出货信息」自动记录或手工录入订单号），
与 TikTok 抓取的售后事实（plugin.after_sales）无关。全站共享一份列表：
ERP 数据查看页（cookie 会话）与插件（API key）读写同一份台账；
`createdBy` 记录创建者（`user:<用户名>` 或 `key:<哈希前缀>`），仅用于展示溯源。
GET 需 **readonly**，写需 **readwrite**。

#### `GET /v2/buy-assistant/refunds?limit=1000`

按创建时间倒序返回记录（上限 5000）。响应 `data.records[]`：

```json
{"orderNo": "5789...", "returned": false, "source": "hook",
 "createdBy": "key:<哈希前8位>",
 "createdAt": "2026-11-30T08:00:00+00:00", "updatedAt": "..."}
```

`source` ∈ `{hook, manual}`：hook = 「取消出货信息」点击自动记录。

#### `POST /v2/buy-assistant/refunds`

批量添加，按 `order_no` 幂等去重；已存在的订单号跳过，
不覆盖其 `returned` 状态。Body：

```json
{"records": [{"orderNo": "5789...", "source": "hook",
              "createdAt": "2026-11-30T08:00:00Z"}]}
```

- `records` 1–500 条；`createdAt` 可选（须带时区，缺省为服务器时间），
  用于插件本地历史记录迁移时保留原始时间
- 响应 `data`：`{"added": [...], "existing": [...]}`（按输入顺序）

#### `PATCH /v2/buy-assistant/refunds/{orderNo}`

Body `{"returned": true}`；记录不存在返回 404 `NOT_FOUND`。

#### `DELETE /v2/buy-assistant/refunds/{orderNo}`

删除一条记录；不存在返回 404 `NOT_FOUND`。

### buy-assistant 支揽率供应商台账（`/v2/buy-assistant/suppliers`）

buy-assistant 插件在 1688 以图搜款结果页为每张卡片注入「支揽率」按钮，
点击后调详情页 shopcard 接口拿到支揽率等店铺指标并上报本端点留存；
图搜页扫描时按店铺名批量 GET，有记录直接展示，没有才显示按钮。
全站共享一份台账（与退款台账同策略），GET 需 **readonly**，写需 **readwrite**。

身份键是稳定的卖家身份：有数字 `sellerUserId` 时用 user:<sellerUserId>（同一卖家
`b2b-...` 后缀变化不会新增行），否则用登录名 member:<sellerMemberId>。
`sellerMemberId` 是上报的原始串（`b2b-{sellerUserId}{5位后缀}` 或店铺登录名），
`sellerUserId` 只有广告位卡能解析，可空。同一店铺可能出现登录名 / `b2b-...`
两行，GET 按店铺名只返回最新一行。支揽率等数据刷新时
`plugin.buy_assistant_supplier_logs` 记录每次变更前后的快照
（只有 `zhilRate` / `shopName` / `shopData` 变化才写日志，创建不写）。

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
- `covered=true` 只代表存在，不代表数据新鲜；扩展只对缺口补抓详情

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
- `refund_list`：`response.body` 为 refundList 响应
  （`data.data.cardBlocks` 为退款卡片数组）
- 金额一律为「分」（`BIGINT`，列名带 `_cents` 后缀）；`gmtCreate`
  北京时间字符串与 `gmtPayment` 毫秒 epoch 统一归一化为 UTC
- `response.body=null` → 422 `EMPTY_RESPONSE_BODY`；解析失败 → 422
  `PARSE_ERROR`（业务写入回滚，只提交一条 warn 健康日志）；数据库异常 →
  500 `INTERNAL_ERROR`（可重试）
- 幂等：同一 `(account_id, order_id)/(account_id, refund_id)` 重复上报
  刷新可变字段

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

Use `api_keys.py` (talks to PG directly, table `security.api_keys`):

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

### Analytics cursor has-data poll (Chrome extension pattern)

```bash
curl -sS -H "X-API-Key: $KEY" \
  "http://127.0.0.1:9877/v2/analytics/sync/cursor?sellerId=seller-1&advertiserId=adv-1&endpoint=%2Foec_ads%2Fshopping%2Fv1%2Foec%2Fstat%2Fpost_product_list&day=2026-08-23" \
  | jq -r '.data | [.day, .storageKey, (.hasData|tostring)] | @tsv'
```

## Stability matrix

Stable external endpoints (safe to build dashboards / agents on):

| endpoint | role | stability |
| --- | --- | --- |
| `GET /healthz` | public | stable |
| `GET /endpoints` | public | stable |
| `GET /openapi.json`, `/docs`, `/redoc` | public | stable (consider proxy-restricting in prod) |
| `GET /v2/commerce/*` | readonly | v2 |
| `GET /v2/reporting/*` | readonly | v2 |
| `POST /v2/reporting/purchase-prices` | readwrite | v2 |
| `GET /v2/fx/latest`, `/v2/fx/convert` | readonly | v2 — cached (fx.sync ≈1 上游请求/天，API 路径零上游) |
| `GET /v2/sync/status` | readonly | v2 — sync-worker 周期作业健康（红灯 = 落后 ≥2 周期） |
| `GET /v2/sync/freshness` | readonly | v2 — 当前店铺广告/订单/物流与妙手最近同步时间 |
| `GET /v2/pages/manual-costs` | readonly | v2 (HTML — not a machine contract) |
| `GET /v2/pages/spu-roi` | readonly | v2 (HTML — not a machine contract) |
| `GET /v2/analytics/spu-roi` | readonly | stable 只读；实现/接口见 [`../design/spu-profitability-technical-design.md`](../design/spu-profitability-technical-design.md)，业务公式/日期口径见 [`../business/spu-profitability.md`](../business/spu-profitability.md) |
| `GET /v2/analytics/spu-profit-deterioration` | readonly | v2只读7/3天盈利对比；当前契约见本文《Analytics — SPU 盈利表现对比》；旧告警字段/筛选退休，URL与权限保留 |
| `GET /v2/pages/spu-profit-deterioration` | readonly | v2 (HTML — not a machine contract) |
| `GET /v2/spu-images`, upload/confirm/delete | readonly / readwrite | v2 |
| `GET /v2/llm-context` | readonly | v2 (content evolves with the schema) |
| `GET\|POST /v2/auth/*` | public / session user | v2 — 用户名+密码 + 会话 cookie `tts_erp_session`（浏览器 API key 登录已移除） |
| `GET\|POST /v2/users`, `GET\|PATCH /v2/users/{id}`, `POST /v2/users/{id}/password`, `GET\|DELETE /v2/users/{id}/sessions[/{sessionId}]`, `GET\|POST /v2/roles`, `PATCH\|DELETE /v2/roles/{code}` | readwrite + `page:users` | v2 |
| `GET /v2/analytics/sync/cursor`, `POST /v2/analytics/sync/dumps`, `GET /v2/analytics/sync/coverage` | readwrite + scope | analytics（自有 envelope，frozen） |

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
filter and profitability resolver use the same existing effective-price rule.
Listing references never become purchase prices. Import previews include the
current price even when it comes from retained transaction history.

- `GET/POST /v2/reporting/purchase-prices` maintain the price and its history.
- `POST /v2/reporting/purchase-prices/import` parses and imports prices in one request.
- `GET /v2/commerce/channel-products?missing_purchase_cost=true` selects products
  without a price; its count header uses the identical rule.
- `purchase_unit_cost` on the legacy product response is a deprecated transport
  reference. Current clients consume only `unit_cost`.
- Previously distributed clients retain hidden `/v2/reporting/manual-costs`
  aliases and the deprecated `missing_manual_cost` query alias. They call the
  same handlers, authorization and lock, not a separate price implementation.
  Remove these aliases only in a versioned contract cutover after client migration.
- Existing history table names, page permission IDs and historical provenance
  tokens are storage/compatibility identifiers. Prices and history are preserved;
  this change requires no database migration.
