# `dumps-data-contract` — Chrome 插件 ↔ tts-erp dumps 端契约

> **范围**：订单/物流/结算/售后 + 广告 5 域同步的端到端契约 —— Chrome 插件（在 Seller Center 页面拦截 TikTok 接口）↔ tts-erp 后端 dumps 端点 ↔ `plugin.*` 业务表。
> **补充**：`/v2/order-sync/reconcile` 是订单/物流的 progress/diagnostic 校验端点；`/v2/order-sync/has-data` 仅保留给结算版本存在性诊断，均不替代 dumps 写入契约。
>
> **设计稿 vs 契约稿**：本文档是**现状契约**（`chrome-plugins/ads-data-sync` + `tts_erp_v2/api/v2/order_sync.py` + `tts_erp_v2/plugin/orders/intake/` + `tts_erp_v2/plugin/orders/parser.py` 实际代码为准）；设计稿见 [`chrome-ext-order-sync-design.md`](../archive/chrome-ext-order-sync-design.md) 和 [`order-dump-intake-module.md`](../design/order-dump-intake-module.md)。
>
> **数据查询入口**：DB 行数核对、endpoint 抓取统计见 §5 "已知 gap"（2026-09-15 prod 数据）。
>
> **文档历史**：原 `docs/api/dumps-data-contract.md`（2026-09-18）的有用内容（ad 域详情、4 域 ID 映射、时间线、ER、状态终态、JOIN 模板、TODO 清单）已合并到 §6-§13；该文件已删除。
>
> **实现说明**：`order_sync.py` 是 wire adapter；validated dump 的 domain dispatch、payload interpretation、savepoint、health 与 commit 由 `plugin.orders.intake` deep module 拥有。`plugin.raw_log` 已下线，dump 健康记录统一写入 `plugin.plugin_logs`。
>
> **设计稿**（部分内容已落后）：[`docs/archive/chrome-ext-order-sync-design.md`](../archive/chrome-ext-order-sync-design.md)（§3.2 raw_log 已下线，§3.3 业务表 log_id FK 已删除）。

---

## §1 端到端总览

```
┌─────────────────┐         ┌──────────────────────┐         ┌─────────────────────┐
│ Chrome 插件      │         │ tts-erp 后端           │         │ plugin.* 业务表       │
│ (ads-data-sync)  │  POST   │ POST /v2/order-sync/  │ 解析    │                      │
│                 ├────────►│ dumps                 ├────────►│ orders               │
│ - 拦截 page fetch│         │                      │         │ order_lines          │
│ - 打包 DumpRequest│        │ 1. wire 校验           │         │ shipments            │
│ - Zod 校验        │         │ 2. intake module       │         │ tracking_events      │
│ - 401/429 重试    │         │ 3. 返 4 字段 envelope  │         │ settlements          │
│                 │ ◄───────┤    (code/message/reqId/data)│  settlement_details  │
│                 │ 2xx/4xx │    （HTTP code 是唯一成功/│  after_sales         │
└─────────────────┘         │      失败信号）        │         │ after_sale_items     │
                              └──────────────────────┘         └─────────────────────┘
```

> 严格 HTTP 语义（AGENTS.md §4「HTTP success semantics」）：未写入数据 / 副作用落库之前**禁止**返 200；`empty_response` / `parse_error` 都走 422 PERMANENT（不再是 200 + `data.status` 隐式信号）。详见 §5.6 + `dumps-tts-erp-refactor-proposal.md` Lane B/E。

**2 参与者**：
- **Chrome 插件**：在 Seller Center tab 上拦截 TikTok page fetch，按 `domain` 拆条 POST
- **tts-erp 后端**：adapter 校验 wire 后调用 `intake_dump`；module 原子落 `plugin.*` 业务表与 health（Phase 3 起 `plugin.raw_log` 已 drop，不再写原始 dump body）

**1 端点**：
- `POST /v2/order-sync/dumps` —— server 支持 6 个 domain；基线插件使用订单/物流/结算/售后 4 域，详情/历史插件另用 `order_details` / `order_history`
- **ad 域独立端点**：`POST /v2/analytics/sync/dumps`（v4 协议，详见 §6）

**基线 Chrome 端采集 endpoint（4 域；详情/历史见 §3 compatibility note）**：

| 域 | endpoint path | method | 触发场景 | 状态 |
| --- | --- | --- | --- | --- |
| 订单 | `/api/fulfillment/order/list` | POST | 10 分钟 alarm（订单列表 polling）| ✅ 工作 |
| 物流 | `/api/v1/fulfillment/logistic_detail/list` | GET | 30 分钟 alarm（按 main_order_id 逐单）| ⚠️ 0 行（§5.3）|
| 售后 | `/return_refund/202309/cancellations/search` | POST | 每天 + on-demand | ❌ 未采集（§5.1）|
| 结算 | `/api/v1/pay/statement/list/detail` | GET | 60 分钟 alarm（全局分页）| ⚠️ 0 行（§5.2）|
| 结算 | `/api/v1/pay/statement/transaction/detail` | GET | 每 statement 拉完后逐 SKU | ⚠️ 0 行（§5.2）|

> 路径常量定义在 chrome-plugins 端的 `src/core/tiktok-order-endpoints.ts` 和 `src/core/tiktok-statement-endpoints.ts`（不是 dumps 契约的一部分，但 dumps 端的 `dump.endpoint` 字段值必须匹配这些路径常量）。

---

## §2 dumps 请求 schema

广告插件 0.1.268 起可在广告 dumps 和 today-runs 请求附加 `X-Plugin-Version`（点分版本）与 `X-Plugin-Instance-Id`（本地随机 UUID v4）。ERP 忽略无效值，并将有效值记到广告原始归档的 `request_body.collector`，字段为 `pluginVersion`、`instanceId`。该对象由服务器根据请求头生成，仅供排查，不参与授权、快照哈希或业务唯一键。旧插件不需要补头。

同一商品键收到更新的 today 累计值时，若缺少商品状态或返回空占位符，保留上次已知状态。明确的新状态直接替换。仅当消耗、归因 GMV 均非空且分别不变时，缺失的源 ROI 才沿用已有值。daily 校准按源数据覆盖，原始归档保留实际收到的行。

插件 0.1.269 起，使用同一授权及 scope 调用 `POST /v2/analytics/sync/collection-lease`。请求体为 `{"scope":{"sellerId":"…","advertiserId":"…"},"action":"acquire"}`。必须携带上述两个实例请求头。acquire 不带授权号，renew、release、discovery（成功发现计划后）以及所有广告 dumps、today-runs 传 `X-Collection-Generation`。响应 data 含 owned、generation、serverTime、expiresAt、enforced、lastSuccess。仅 owned=true 且在有效期内可采集。服务端使用数据库时间，校验持有者与授权号并锁定当前行直到数据写入结束。过期、串店、被接管的授权不得重放，写入返回 409 LEASE_LOST。原始归档的 collector.generation 仅供核对。无授权号的旧客户端在该账户 enforced=true 后同样被拒绝。授权号不替代 API 身份和 scope 校验。

### 2.1 端到端 schema（Python Pydantic ↔ TypeScript Zod 镜像）

| 字段 | 类型 | 必填 | Pydantic 校验（server `tts_erp_v2/api/v2/order_sync.py:125-170`） | Zod 校验（plugin `src/core/order-sync-schemas.ts:46-65`） |
| --- | --- | --- | --- | --- |
| `protocolVersion` | int | **是**（仅支持 `1`） | `Literal[1]` | `z.literal(1)` |
| `requestId` | string\|null | 否 | `Field(default=None, min_length=1, max_length=128)` | `z.string().min(1).max(128).optional()` |
| `scope.sellerId` | string | 是 | `Field(min_length=1, max_length=128)` | `z.string().min(1).max(128)` |
| `scope.shopId` | string | 是 | `Field(min_length=1, max_length=128)` | `z.string().min(1).max(128)` |
| `dump.domain` | enum | 是 | `DumpDomain` 六值：`orders` / `order_details` / `order_history` / `logistics` / `statements` / `after_sales` | 基线插件包含四个批量域；发送详情/历史的插件版本必须镜像增加 `order_details` / `order_history` |
| `dump.mainOrderId` | string\|null | logistics、order_history 必填 | `Field(default=None, max_length=128)` | `z.string().max(128).optional()` |
| `dump.statementId` | string\|null | 结算明细必填 | `Field(default=None, max_length=128)` | `z.string().max(128).optional()` |
| `dump.statementVersion` | int\|null | 结算必填 | `Field(default=None)` | `z.number().int().optional()` |
| `dump.endpoint` | string | 是 | `Field(min_length=1, max_length=512)` | `z.string().min(1).max(512)` |
| `dump.method` | string | 是 | `Field(min_length=1, max_length=16)` | `z.string().min(1).max(16)` |
| `dump.request.params` | object\|null | 否 | `DumpRequestIn.params`（任意 dict，**服务端不读**） | `z.record(z.string(), z.unknown()).nullable().optional()` |
| `dump.request.body` | object\|null | 否 | `DumpRequestIn.body`（任意 dict，**服务端不读**） | `z.record(z.string(), z.unknown()).nullable().optional()` |
| `dump.response.status` | int | 是 | `DumpResponseIn.status` | `z.number().int()` |
| `dump.response.body` | object\|null | 语义必填；null 返回 422 | `dict\|None` | `z.record(...).nullable().optional()` |
| `dump.response.body` | object\|null | **是（语义必填）** | `DumpResponseIn.body`（`null` 走 `EMPTY_RESPONSE_BODY` 422 路径） | `z.unknown()` |
| `dump.createdAt` | ISO8601 string | 是 | `_created_at_must_be_utc` —— **必须带 tz**（naive datetime 拒收） | `z.string().min(1)` |

**两端校验差异（一致性陷阱）**：

| 差异 | server | plugin |
| --- | --- | --- |
| `protocolVersion` | **必填**（Lane F 已对齐） | **必填**（无 default） |
| `createdAt` 时区 | **必须带 tz**（naive datetime 报错） | 仅非空字符串（plugin 端 `new Date().toISOString()` 默认带 Z，所以实际上不会触发） |
| `requestId` | 可选 | 可选 |

### 2.2 完整例子

```json
{
  "protocolVersion": 1,
  "requestId": "550e8400-e29b-41d4-a716-446655440000",
  "scope": {
    "sellerId": "7494763368967603447",
    "shopId": "7494763368967603447"
  },
  "dump": {
    "domain": "orders",
    "mainOrderId": "585971536482567908",
    "endpoint": "https://seller.tiktokshopglobalselling.com/api/fulfillment/order/list?locale=zh-CN&...",
    "method": "POST",
    "request": {
      "params": null,
      "body": {
        "search_condition": { "condition_list": {} },
        "offset": 0,
        "count": 20,
        "sort_info": "6",
        "search_cursor": "",
        "pagination_type": 0
      }
    },
    "response": {
      "status": 200,
      "body": {
        "data": {
          "main_orders": [
            {
              "main_order_id": "585971536482567908",
              "order_status_module": [...],
              "price_module": {...},
              "sku_module": [...],
              ...
            }
          ]
        }
      }
    },
    "createdAt": "2026-09-15T03:52:11.443Z"
  }
}
```

### 2.3 错误码清单（AGENTS.md §4「HTTP success semantics」）

**铁律**：2xx 仅在数据/副作用已落库时返；4xx/5xx 必须带 `code`（string）+ `message` + `requestId`。失败语义按 HTTP code 分类，不依赖 `data.status` 隐式信号。

| HTTP | `code` (response body) | 触发条件 | chrome-plugins 端行为 |
| --- | --- | --- | --- |
| 200 | `code: 0` + `message: "success"` | dump 接受并解析成功（空 list 也是 success，不当 parse_error） | isDumpAccepted 不再存在，2xx 即 success |
| **422** | `code: "PARSE_ERROR"` | 解析失败（parser 抛异常 / 关键字段缺失 / logistics 缺 mainOrderId） | `OrderSyncError('PERMANENT')`（response.status >= 500 才 RETRYABLE） |
| **422** | `code: "EMPTY_RESPONSE_BODY"` | `dump.response.body is None`（插件抓取失败/超时 = TikTok 问题，重试无意义） | `OrderSyncError('PERMANENT')` |
| 400 | `code: "MALFORMED_JSON"` | body 不是合法 JSON | PERMANENT |
| 400 | `code: "SCHEMA_INVALID"` | Pydantic 校验失败（protocolVersion 缺失 / domain 不在 enum / createdAt 无 tz 等） | PERMANENT |
| 413 | `code: "PAYLOAD_TOO_LARGE"` | body > 2 MB | PERMANENT |
| 401 | `code: "UNAUTHORIZED"` | 缺/错 `syncToken`（参见 §1 鉴权） | PERMANENT |
| 5xx | `code: "INTERNAL_ERROR"` | 异常未被捕获 / DB 故障 / 上游依赖不可用 | RETRYABLE |

**4 字段 envelope 200 / 非 200 一致**：

| 字段 | 200 | 4xx / 5xx |
| --- | --- | --- |
| `code` | `0` (int) | string (错误码) |
| `message` | `"success"` | 具体错误描述 |
| `requestId` | request_id（`x-request-id` header 或生成 `req-{uuid}`） | 同上 |
| `data` | 业务负载（dumps 端返空 dict 即可；查询类端点含实际数据）| 不出现 |

### 2.4 dumps 成功响应 envelope

```json
{
  "code": 0,
  "message": "success",
  "requestId": "550e8400-e29b-41d4-a716-446655440000",
  "data": {}
}
```

> `data` 为空 dict —— 硬契约只到 `code === 0`；`rowsWritten` / `logId` / `data.status` 已删除（Phase 3 起，per-domain health 诊断写入 `plugin.plugin_logs` 而非 response body）。

---

## §3 6 域 × dumps 路由总表

> dumps 路由 = `dump.domain` 字段 → intake implementation 调哪个 parser → 落哪些 plugin 表。
> `orders` / `logistics` / `statements` / `after_sales` 是基线 Chrome 协议；
> `order_details` / `order_history` 是后续详情采集协议，旧插件不会发送但服务端保持兼容。

| 域 | chrome 采集 endpoint（plugin `tiktok-*-endpoints.ts`） | dumps `domain` | parser 函数（`tts_erp_v2/plugin/orders/parser.py`） | 落 plugin 表 |
| --- | --- | --- | --- | --- |
| **订单** | `/api/fulfillment/order/list`（POST） | `"orders"` | `parse_order_response` | `orders` / `order_lines` |
| **订单详情** | Seller Center `order/get` | `"order_details"` | `parse_order_detail_response` | `order_details` |
| **订单历史** | Seller Center `order/history` | `"order_history"` | `parse_order_history_response` | `order_timeline` |
| **物流** | `/api/v1/fulfillment/logistic_detail/list`（GET） | `"logistics"` | `parse_logistics_response` | `shipments` / `tracking_events` |
| **售后** | **（chrome 端未采集）** | **`"after_sales"` 已加入 `VALID_DOMAINS`（Lane A）** | `parse_after_sales_response`（**已接入路由表**） | `after_sales` / `after_sale_items` 期待 chrome 端首次真实 dump |
| **结算** | `/api/v1/pay/statement/list/detail`（GET） | `"statements"` | `parse_statement_list_response` 或 `parse_statement_transaction_response`（按 `dump.response.body.data` 是否有 `sku_record` 字段分流） | `settlements` / `settlement_details` |

HTTP adapter 只构造 deep module request：

```python
outcome = intake_dump(
    session,
    request=DumpIntakeRequest(
        domain=DumpDomain(payload.dump.domain),
        shop_id=payload.scope.shopId,
        endpoint=payload.dump.endpoint,
        captured_at=payload.dump.createdAt,
        response_body=payload.dump.response.body,
        main_order_id=payload.dump.mainOrderId,
    ),
)
```

`plugin.orders.intake` implementation 内部拥有 domain 路由、statements list/detail shape 判定、
业务 savepoint、health 记录与 commit。expected payload failure 返回 typed rejected outcome；
SQLAlchemy/数据库异常向上抛出，由 adapter 映射为 `500 INTERNAL_ERROR`。

**关键约束**：
- `mainOrderId` 在 `domain=logistics` 或 `domain=order_history` 时**必填**（缺则 `parse_error`，不写库）
- `order_details.data.main_order` 与 `order_history.data.order_history` 必须显式存在且为 list；显式空 list 是成功空页，缺结构是 `PARSE_ERROR`
- `statementId` + `statementVersion` 在 `domain=statements` 时**强烈建议填**（`has-data` 用作幂等键），但 dumps 端不强校验
- **`domain=after_sales`** 已接入 `VALID_DOMAINS`（Lane `feat/after-sales-routing` 完成）→ chrome 端开始采集 `/return_refund/202309/cancellations/search` 后即可 dump 走通

---

## §4 字段映射（6 张 plugin 业务表）

> 每张表 4 列：API response 路径 → parser 中间变量 → upsert 函数 → plugin 表列（含类型）
> 类型来源于 `tts_erp_v2/db/models/plugin.py`
> parser 中间变量名 = `tts_erp_v2/plugin/orders/parser.py` 实际代码里的变量名

### §4.1 订单域 → `plugin.orders`

**输入**：1 条 `main_orders[i]`（来自 `data.main_orders[]` 或 response body 直接是单订单对象）

| API response path | parser 中间变量 | upsert 函数 | plugin 列 + 类型 |
| --- | --- | --- | --- |
| `main_order_id` | `order_id` (str) | `upsert_order(...)` | `order_id` TEXT NOT NULL |
| `order_status_module[0].main_order_status` | `main_order_status` (int\|None) | `↳` | `main_order_status` Integer |
| `order_status_module[0].sku_display_status` | `sku_display_status` (int\|None) | `↳` | `sku_display_status` Integer |
| `price_module.grand_total.currency` | `currency` (str\|None) | `↳` | `currency` Text |
| `price_module.grand_total.price_val` | `payment_amount` (Decimal\|None) | `↳` | `payment_amount` Numeric(20,4) |
| `price_module.sub_total.price_val` | (不写入 orders，写入 `total_amount` 见下) | `↳` | — |
| `price_module.sub_total.price_val` | `total_amount` (Decimal\|None) | `↳` | `total_amount` Numeric(20,4) |
| `trade_order_module.fulfillment_type` | `fulfillment_type` (int\|None) | `↳` | `fulfillment_type` Integer |
| `trade_order_module.pay_method` | `pay_method` (str\|None) | `↳` | `pay_method` Text |
| `trade_order_module.sale_region` | `sale_region` (str\|None) | `↳` | `sale_region` Text |
| `trade_order_module.create_time` | `order_time` (datetime\|None) | `↳` | `order_time` TIMESTAMP |
| `trade_order_module.update_time` | `update_time` (datetime\|None) | `↳` | `update_time` TIMESTAMP |
| `trade_order_module.latest_rts_time` | `latest_rts_time` (datetime\|None) | `↳` | `latest_rts_time` TIMESTAMP |
| `trade_order_module.latest_tts_time` | `latest_tts_time` (datetime\|None) | `↳` | `latest_tts_time` TIMESTAMP |
| `buyer_info_module.buyer_nickname` | `buyer_nickname` (str\|None) | `↳` | `buyer_nickname` Text |
| `log_id` (dumps 端注入) | `log_id` (int) | `↳` | ~~`log_id` BIGINT FK~~ **已删除**（Phase 3） |
| `shop_id` (dumps 端注入) | `shop_id` (str) | `↳` | `shop_id` Text |

**业务表自然键**：`UNIQUE (shop_id, order_id)` —— dump 同一订单多次上传是 upsert（覆盖写），不是 insert。

### §4.2 订单域 → `plugin.order_lines`

**输入**：每个 `main_orders[i].sku_module[j]`（数组，按 `order_line_id` 关联 order_status_module）

| API response path | parser 中间变量 | upsert 函数 | plugin 列 + 类型 |
| --- | --- | --- | --- |
| `order_id` (来自父 main_order) | `order_id` (str) | `upsert_order_line(...)` | `order_id` Text |
| `sku_id` | `sku_id` (str) | `↳` | `sku_id` Text |
| `product_id` | `product_id` (str\|None) | `↳` | `product_id` Text |
| `product_name` | `product_name` (str\|None) | `↳` | `product_name` Text |
| `sku_name` | `variant_name` (str\|None) | `↳` | `variant_name` Text |
| `product_image.url_list[0]` | `image_url` (str\|None) | `↳` | `image_url` Text |
| `quantity` | `quantity` (Decimal\|None) | `↳` | `quantity` Numeric(20,4) |
| `sku_unit_price.price_val` | `unit_price` (Decimal\|None) | `↳` | `unit_price` Numeric(20,4) |
| `sku_total_price.price_val` | `total_price` (Decimal\|None) | `↳` | `total_price` Numeric(20,4) |
| `unit_price.price_val` 对应的 `currency` | `currency` (str\|None) | `↳` | `currency` Text |
| `order_status_module[matched_by order_line_id].main_order_status` | `main_order_status` (int\|None) | `↳` | `main_order_status` Integer |
| `order_status_module[matched_by order_line_id].sku_display_status` | `sku_display_status` (int\|None) | `↳` | `sku_display_status` Integer |

**业务表自然键**：`UNIQUE (shop_id, order_id, sku_id)` —— 同一 SKU 多次上传 upsert。

### §4.3 物流域 → `plugin.shipments`

**输入**：1 条 `data.package_list[i]`（来自 `logistic_detail/list` 响应，GET）

| API response path | parser 中间变量 | upsert 函数 | plugin 列 + 类型 |
| --- | --- | --- | --- |
| `package_id` | `package_id` (str) | `upsert_shipment(...)` | `package_id` Text |
| `tracking_no` | `tracking_number` (str\|None) | `↳` | `tracking_number` Text |
| `logistic_supplier` | `carrier_name` (str\|None) | `↳` | `carrier_name` Text |
| `logistic_detail.track_list[-1].track_status`（最新一条） | `status` (str\|None) | `↳` | `status` Text |
| `logistic_detail.track_list[0].time`（按时间排序首条） | `shipped_at` (datetime\|None) | `↳` | `shipped_at` TIMESTAMP |
| `logistic_detail.track_list[-1].time`（按时间排序末条，且 status 含 "elivered"） | `delivered_at` (datetime\|None) | `↳` | `delivered_at` TIMESTAMP |
| `dump.mainOrderId`（dumps 端注入） | `order_id` (str) | `↳` | `order_id` Text |
| `dump.scope.shopId` | `shop_id` (str) | `↳` | `shop_id` Text |
| `log_id` (dumps 端注入) | `log_id` (int) | `↳` | ~~`log_id` BIGINT FK~~ **已删除**（Phase 3） |

**业务表自然键**：`UNIQUE (shop_id, package_id)` —— 同一包裹多次上传 upsert。

### §4.4 物流域 → `plugin.tracking_events`

**输入**：每个 `data.package_list[i].logistic_detail.track_list[j]`

| API response path | parser 中间变量（event_key 合成） | upsert 函数 | plugin 列 + 类型 |
| --- | --- | --- | --- |
| `package_id` | `package_id` (str) | `upsert_tracking_event(...)` | `package_id` Text |
| `event_id` 字段（如有） | `event_id` (任意) | `↳` | — |
| `time` | `event_at` (datetime\|None) | `↳` | `event_at` TIMESTAMP |
| `track_status` | `description` (str\|None) | `↳` | `description` Text |
| `location` | `location` (str\|None) | `↳` | `location` Text |
| `{package_id}:{event_id}` 或 5 元组 fallback（`{package_id}:{time}:{track_status}:{action_code}:{location}`） | `event_key` (str) | `↳` | `event_key` Text |
| `dump.scope.shopId` | `shop_id` (str) | `↳` | `shop_id` Text |
| `log_id` (dumps 端注入) | `log_id` (int) | `↳` | ~~`log_id` BIGINT FK~~ **已删除**（Phase 3） |

**业务表自然键**：`UNIQUE (shop_id, package_id, event_key)` —— 同一事件多次上报 upsert。

> `plugin.tracking_events.action_code` 已通过 migration `0034_plugin_tracking_action_code` 持久化。parser 直接写入原始 `track_list[].action_code`；历史行在迁移后保持 NULL，按未知状态继续采集。

### §4.5 结算域 → `plugin.settlements`

**输入**：每条 `data.statement_records[i]`（来自 `statement/list/detail`，GET 全局分页）

| API response path | parser 中间变量 | upsert 函数 | plugin 列 + 类型 |
| --- | --- | --- | --- |
| `statement_id` | `statement_id` (str) | `upsert_settlement(...)` | `statement_id` Text |
| `statement_version` | `statement_version` (int) | `↳` | `statement_version` Integer |
| `bill_period`（毫秒字符串） | `bill_period` (str\|None) | `↳` | `bill_period` Text |
| 派生（`_parse_bill_period` 拆） | `period_start` (date\|None) | `↳` | `period_start` Date |
| 派生 | `period_end` (date\|None) | `↳` | `period_end` Date |
| `settlement_time` (毫秒字符串) | `settlement_time` (datetime\|None) | `↳` | `settlement_time` TIMESTAMP |
| `settlement_id` | `settlement_id` (str\|None) | `↳` | `settlement_id` Text |
| `payment_id` | `payment_id` (str\|None) | `↳` | `payment_id` Text |
| `payment_status`（int 码；`_payment_status_to_text` 转换） | `payment_status` (str\|None) | `↳` | `payment_status` Text |
| `statement_type`（int） | `statement_type` (int\|None) | `↳` | `statement_type` Integer |
| `payment_pending_reason`（int） | `payment_pending_reason` (int\|None) | `↳` | `payment_pending_reason` Integer |
| `settle_amount.amount` | `settle_amount` (Decimal\|None) | `↳` | `settle_amount` Numeric(20,4) |
| `earning_amount.amount` | `earning_amount` (Decimal\|None) | `↳` | `earning_amount` Numeric(20,4) |
| `fee_amount.amount` | `fee_amount` (Decimal\|None) | `↳` | `fee_amount` Numeric(20,4) |
| `adjust_amount.amount` | `adjust_amount` (Decimal\|None) | `↳` | `adjust_amount` Numeric(20,4) |
| `payable_amount.amount` | `payable_amount` (Decimal\|None) | `↳` | `payable_amount` Numeric(20,4) |
| `shipping_amount.amount` | `shipping_amount` (Decimal\|None) | `↳` | `shipping_amount` Numeric(20,4) |
| `total_reserve_amount.amount` | `total_reserve_amount` (Decimal\|None) | `↳` | `total_reserve_amount` Numeric(20,4) |
| `settle_amount.currency` | `currency` (str\|None) | `↳` | `currency` Text |
| `dump.scope.shopId` | `shop_id` (str) | `↳` | `shop_id` Text |
| `log_id` (dumps 端注入) | `log_id` (int) | `↳` | ~~`log_id` BIGINT FK~~ **已删除**（Phase 3） |

**业务表自然键**：`UNIQUE (shop_id, statement_id, statement_version)` —— 同一 statement 不同版本都保留。

### §4.6 结算域 → `plugin.settlement_details`

**输入**：每条 `data.sku_record`（来自 `statement/transaction/detail`，GET 逐 SKU）

| API response path | parser 中间变量 | upsert 函数 | plugin 列 + 类型 |
| --- | --- | --- | --- |
| `statement_sku_detail_id` | `sku_detail_id` (str) | `upsert_settlement_detail(...)` | `sku_detail_id` Text |
| `statement_id`（响应里也有） | `statement_id` (str) | `↳` | `statement_id` Text |
| `statement_version` | `statement_version` (int) | `↳` | `statement_version` Integer |
| `trade_order_id` | `trade_order_id` (str\|None) | `↳` | `trade_order_id` Text |
| `sku_id` | `sku_id` (str\|None) | `↳` | `sku_id` Text |
| `product_name` | `product_name` (str\|None) | `↳` | `product_name` Text |
| `sku_name` | `sku_name` (str\|None) | `↳` | `sku_name` Text |
| `quantity` | `quantity` (Decimal\|None) | `↳` | `quantity` Numeric(20,4) |
| `settlement_status`（int 码，保留 text/int 混合编码） | `settlement_status` (str\|None) | `↳` | `settlement_status` Text |
| `placed_time` | `placed_time` (datetime\|None) | `↳` | `placed_time` TIMESTAMP |
| `settlement_amount.amount` | `settlement_amount` (Decimal\|None) | `↳` | `settlement_amount` Numeric(20,4) |
| `earning_amount.amount` | `earning_amount` (Decimal\|None) | `↳` | `earning_amount` Numeric(20,4) |
| `fees.amount` | `fees_amount` (Decimal\|None) | `↳` | `fees_amount` Numeric(20,4) |
| `currency`（顶层） | `currency` (str\|None) | `↳` | `currency` Text |
| `fee_list[]`（费用树递归展开） | `fee_components` (dict\|None) | `↳` | `fee_components` JSONB |
| `seller_web_cut_flow`（bool） | `seller_web_cut_flow` (bool\|None) | `↳` | `seller_web_cut_flow` Boolean |
| `seller_app_cut_flow`（bool） | `seller_app_cut_flow` (bool\|None) | `↳` | `seller_app_cut_flow` Boolean |
| `dump.scope.shopId` | `shop_id` (str) | `↳` | `shop_id` Text |
| `log_id` (dumps 端注入) | `log_id` (int) | `↳` | ~~`log_id` BIGINT FK~~ **已删除**（Phase 3） |

`fee_components` JSONB 结构：

```json
{
  "fees": [
    {
      "fee_name": "Platform commission",
      "fee_amount": { "amount": "53231", "currency": "VND" },
      "fee_type": "PLATFORM"
    },
    ...
  ],
  "in_come": {...},
  "out_come": {...}
}
```

> 完整 fee_components schema 见 [`docs/reference/enums/settlement-component-code.md`](../reference/enums/settlement-component-code.md) 53 个 EAV 字段定义。

**业务表自然键**：`UNIQUE (shop_id, sku_detail_id)` —— 同一 SKU 明细多次上报 upsert。

---

## §5 已知 gap

> **每项**列出现象 + 数据观察 + 假设根因 + 现状。**不下结论**，留 owner 拍板。

### §5.1 (a) 售后域：完全未接入

| 维度 | 现状（2026-09-15 prod） |
| --- | --- |
| **现象** | `plugin.after_sales` 0 行 / `plugin.after_sale_items` 0 行 |
| Chrome 端采集 | **0 hit** —— 整个 `~/chrome-plugins/ads-data-sync/` 无 `cancellations/search` / `returns/search` / `reverse` 引用（`grep` 0 hit） |
| Dumps 端路由 | `VALID_DOMAINS` **已包含** `after_sales`（Lane `feat/after-sales-routing`）—— chrome 端开始采集后即可走通 |
| Parser 函数 | `parse_after_sales_response` **已接入路由表**（不再是孤儿函数）|
| 假设根因 | (a1) chrome 端未开发 `/return_refund/202309/cancellations/search` 拦截；(a2) 无明确 schedule 触发 |
| 修复路径 | chrome 加采集即可（dumps 端已 ready）|

### §5.2 (历史快照) (b) 结算域：chrome 抓了但 dumps 没收到

| 维度 | 历史观察（2026-09-15） |
| --- | --- |
| **历史现象（2026-09-15）** | `plugin.settlements` 0 行 / `plugin.settlement_details` 0 行；当时以 `plugin.raw_log` 判断，现已改查 `plugin.plugin_logs` 与运行日志 |
| Chrome 端采集 | ✅ 抓到了 —— `plugin.intercepted_requests` 含 statement endpoint **148 条**（`/list/detail` × 19、`/transaction/detail` × 13、`/order/list` × 42 等） |
| Chrome 端 dumps 上传 | 历史快照：当时以 `raw_log` 是否落库判断；当前应结合 `plugin.plugin_logs`、插件 runtime log 和 HTTP 响应判断 |
| 假设根因 | (b1) `logistic_detail` 等失败触发 `clearBoundDataSyncTab('statement_authentication_failed')` 提前退出 → 0 条 statement 上传（`background.ts:768-775`） |
|  | (b2) 60min alarm 没真触发过（绑定的 tab 访问 Finance 页 < 60min） |
|  | (b3) chrome `fetchStatementRows` 在 main-frame fetch schema 校验失败返回 `[]`（`background.ts:724-728` 直接 `recordOrderProgress(... 'ok', '...返回 0 行...')`） |
|  | (b4) 历史实现曾以 200 + 隐式字段表达解析结果；当前解析失败返回 422，并在 `plugin.plugin_logs` 留健康记录（可查 `context->>'domain'='statements'`） |
| 现状 | **数据流路径上有 4 个可能断点**；**未 root cause**。Owner 拍板前不动 |
| 旁路 | `plugin.intercepted_requests.response_body` 已抓到 148 条 statement 响应 —— **A13 不回填**（用户原话 "B4 不需要回填，我重新抓取就可以了"），仅供 Lane C 诊断证据使用 |

### §5.3 (c) 物流域：接口响应全空

| 维度 | 现状（2026-09-15 prod） |
| --- | --- |
| **现象** | `plugin.shipments` 0 行 / `plugin.tracking_events` 0 行 |
| Chrome 端（历史快照） | `logistic_detail/list` 曾出现 `response.body=null`（参见 `docs/plans/plugin-sourced-shop-analytics.md §8`）；当前插件会记录完整诊断并将空 body 作为失败处理 |
| 假设根因 | (c1) Chrome ext `logistic_detail/list` GET 抓取逻辑 bug（不同于 POST `order/list`） |
|  | (c2) TikTok 卖家中心改了 API（auth/session 限制）|
|  | (c3) Chrome ext 没有触发到详情页（点了订单详情才发出 `logistic_detail/list`） |
| 旁路 | `action_code` 已能通过 `/fulfillment/202309/orders/{order_id}/tracking` 服务端 API 拿到（`integration.raw_records.payload[].action_code`，参考 [`docs/reference/enums/action-code.md`](../reference/enums/action-code.md) 24 个事件码字典）—— 但**未写入 plugin.tracking_events** |
| 已完成 | migration `0034_plugin_tracking_action_code` 增加 `plugin.tracking_events.action_code`，并由 parser 写入；物流终态由 action-code 白名单判断 |

### §5.4 (d) 订单域：`order_time` / `update_time` NULL

| 维度 | 现状（2026-09-15 prod） |
| --- | --- |
| **现象** | `plugin.orders.order_time` 1456 行中 **1455 行 NULL**；`update_time` 1456 行中仅 8 行非空 |
| 数据源 | parser 第 124-126 行：`_ts_to_datetime(tom.get("create_time"))` —— 时间戳在响应里**应该有** |
| 假设根因 | (d1) `trade_order_module.create_time` 字段路径解析路径不对（`tom` 是空 dict？） |
|  | (d2) `_ts_to_datetime` 函数对毫秒/秒时间戳判断有 bug（`util._ts_to_datetime`）|
|  | (d3) chrome 端 dumps 上传时未填 `dump.request.body` 内的搜索条件，导致 TikTok 返回的订单字段缺 `trade_order_module` |
| 已知 TODO | `docs/plans/plugin-sourced-shop-analytics.md §7.8` |

### §5.5 lessons learned：字段级静默失败（2026-09-14 教训）

> **背景**：`_ts_to_datetime` 的 `str` 分支只认 ISO 格式，而 `create_time` / `update_time` 实测是**数字字符串**（秒/毫秒/微秒都有），导致 `plugin.orders` 四个时间字段几乎全 NULL 且无任何信号——`parse_error` 只覆盖整 dump 级失败，字段级失败不可观测。

**修复**（commit 122cad1）：数字字符串解析 + 不可解析值 `log.warning`。

**原则**（_ts_to_datetime / _to_decimal 都适用）：
- **字段级解析失败不落 `parse_error`**（避免整批重试）
- **必须 `log.warning` 显式可见**（带 field 标签）—— 这样 `plugin.plugin_logs` 能观测

### §5.6 lessons learned：物流 353 条 dump 全部空 body（跨仓协调）

> **现象**：prod `logistics` 域 353 条 dump 全部 `response.body=null`（插件端 `logistic_detail` 抓取 100% 返回非 JSON / 空 body），但仍上传空 dump 并按 RETRYABLE 无限重试。

**根因**（插件仓）：chrome ext 上传时未判 `response.body == null`。

**修复**（跨仓，chrome-plugins）：
1. `payload == null` 不上传
2. 上报 `responseReadError` 诊断到 `plugin.plugin_logs`

**与本仓 dumps 端的协调**：见 `docs/plans/dumps-tts-erp-refactor-proposal.md` Lane B —— 严格 HTTP 语义下服务端 `empty_response` 改 **422 PERMANENT**（不是 RETRYABLE），plugin 跳过 + 记日志 + 等下次 alarm，不再无限重试。

---

## 附：关键代码定位

| 模块 | 路径 | 行数 |
| --- | --- | --- |
| Dumps HTTP adapter + wire schema | `tts_erp_v2/api/v2/order_sync.py` | — |
| Dump intake public interface | `tts_erp_v2/plugin/orders/intake/__init__.py` | — |
| Domain dispatch + transaction + health | `tts_erp_v2/plugin/orders/intake/_service.py` | — |
| Typed request/outcome | `tts_erp_v2/plugin/orders/intake/_types.py` | — |
| Payload parser implementation | `tts_erp_v2/plugin/orders/parser.py` | — |
| Chrome 端 schema（Zod 镜像） | `chrome-plugins/ads-data-sync/src/core/order-sync-schemas.ts` | 117 |
| Chrome 端 dumps 封装 | `chrome-plugins/ads-data-sync/src/core/order-sync.ts` | ~500 |
| Chrome 端 endpoint 路径常量 | `chrome-plugins/ads-data-sync/src/core/tiktok-order-endpoints.ts` | — |
|  | `chrome-plugins/ads-data-sync/src/core/tiktok-statement-endpoints.ts` | — |
| Chrome 端同步调度 | `chrome-plugins/ads-data-sync/entrypoints/background.ts:141-152` (常量) / `:262-280` (alarm 路由) / `:590-680` (orders alarm handler) / `:681-790` (logistics+statements handler) | — |
| Chrome 端 progress/diagnostic 端点 | `POST /v2/order-sync/reconcile`（订单锚点 / 物流候选） / `POST /v2/order-sync/has-data`（结算存在性诊断） —— **不属于 dumps 写入契约** | — |
| Error outcome 与空响应语义 | `tts_erp_v2/plugin/orders/intake/_service.py` + `tts_erp_v2/api/v2/order_sync.py` | — |

---

## §6 广告消耗（ad 域）

> **独立于订单/物流/结算/售后 dumps 链路**，走另一套 `analytics-sync-v2` 协议 + `POST /v2/analytics/sync/dumps` 端点。**两者协议不同，不要合并**（合并会让 Pydantic schema 复杂度爆炸）。

### 6.1 ad 域表（2026-09-11 由 analytics schema 并入 plugin）

| 表 | 用途 | 字段命名 | 协议 |
| --- | --- | --- | --- |
| `plugin.ad_daily` | 天级广告事实；T+0 滚动观察与 T-1 历史校准按自然键保存最新值 | TikTok API 原名（`mixed_real_cost` / `onsite_roi2_shopping_sku` 等）| v4 daily/today dump |
| `plugin.ad_sync_snapshots` | 每计划/端点/日期的最新快照、内容哈希和重放边界 | 快照元数据 | v4 daily/today dump |
| `plugin.ad_sync_runs` | scope/day 采集轮次及完成状态，包含零选中计划轮次 | 轮次元数据 | today-runs API |
| `plugin.ad_sync_snapshot_parts` | 大计划分片的未组装暂存区，不参与报表查询 | 分片 rows 与 hash | v4 today dump |
| `plugin.ad_raw_log` | 原始 dump（含 today / monthly）| 完整 request+response | dump 协议 |
| `plugin.plugin_logs` | 扩展运行日志 | — | 内部 |

> `plugin.ad_today` 已于 2026-12-12 退役 DROP（迁移 `0109_retire_ad_today`），不恢复该表。
> 现行 T+0 使用 `kind=today` 写 `plugin.ad_daily`，通过 `observed_at` 防止旧快照回写，
> 并以 `source_kind` 区分滚动观察与历史校准。商品 daily Coverage 只统计
> `source_kind='daily'`，避免 T+0 行让次日 T-1 校准被跳过。

coverage 支持商品分析和变更日志端点：

```
POST /oec_ads/shopping/v1/oec/stat/post_product_list
POST /oec_ads/shopping/v1/oec/stat/campaign_opt_log_list
```

历史会话分析 dump 的读取兼容与现行采集范围以代码和
[daily + coverage 方案](../design/daily-sync-with-coverage.md) 为准。

变更日志转储同时持久化 `plugin.campaign_opt_logs` 和 `plugin.ad_raw_log`。两处写入在同一事务内提交后才返回 2xx。任一写入失败时返回可重试的 500，并回滚本次转储。显式提供的 `logs` 结构无效或日志 ID 与其他店铺作用域冲突时，返回不可自动重试的 422。已有原始存档若含 `logs`，覆盖查询会核对每条日志是否存在于同一作用域。旧版 `data.table` 存档沿用原覆盖规则。

### 6.2 现行端点

| 路径 | 处理方式 |
| --- | --- |
| `GET /v2/analytics/sync/coverage` | 只接受 `kind=daily`，按作用域和 endpoint 查询。支持日期范围、重复的 `campaignId` 参数及 `page` / `pageSize`。用响应的 `pagination.hasMore` 继续查询。 |
| `POST /v2/analytics/sync/dumps` | 每个请求一个 v4 dump 或一个 today 分片。解析和契约要求的持久化完成后返回 2xx。 |
| `POST /v2/analytics/sync/today-runs` | 登记 scope/day 轮次、完整列表数和选中计划集合。 |
| `POST /v2/analytics/sync/today-runs/{snapshotId}/complete` | 核对全部选中计划的完整快照后完成轮次；空选中集合合法。 |
| `POST /v2/analytics/sync/plugin-logs` | 接收扩展运行日志。 |

### 6.3 v4 dumps 请求与持久化

请求顶层包含 `protocolVersion: 4`、`requestId`、`scope` 和 `dump`。
`scope` 包含 `sellerId`、`advertiserId`。dump 包含 endpoint、抓取时间、原始
请求和响应，以及 v4 的 `kind`；日级和实时数据按 endpoint 契约携带结构化 `rows`。
可对照 [v4 样例](../../tests/api/_fixtures/cross-repo-analytics-v4-dump.json) 和
[服务端路由](../../tts_erp_v2/api/v2/analytics.py)。

- `daily` 与 `today` 都写 `plugin.ad_daily`，按 `(seller, advertiser, endpoint, campaign, product, day)` 自然键保存 `observed_at` 最新的观察；`monthly` 只写 `plugin.ad_raw_log`。
- `today` 必须携带 `snapshotId`，缺失返回 400 `SCHEMA_INVALID`；旧版显式 `source='tiktok-shop-data-sync'` 且无 `snapshotId` 仅归档 raw log 的兼容分支已移除。单计划完整 rows 超过单请求上限时使用 `chunkIndex/chunkCount` 分片；分片先持久化到 `plugin.ad_sync_snapshot_parts`，收齐并组装成功后才推进计划快照。未组装分片返回 `storage='plugin.ad_sync_snapshot_parts'`、`assembled=false`；完整快照返回 `storage='plugin.ad_daily'`、`assembled=true`。不同 `snapshotId` 的过期观察若仅归档 raw，则返回 `storage='plugin.ad_raw_log'`、`assembled=false`、`applied=false`，不区分单片或多片；该回执只允许按 raw-only ack，旧轮次随即终止并由插件以新 `snapshotId` 重新采集。相同快照的合法重放仍返回完整快照回执，不能与过期观察混淆。
- 相同快照重放不推进数据新鲜度；相同 `snapshotId` 不同完整内容返回 `422 / SNAPSHOT_CONFLICT`。完整空快照推进计划状态但不删除已有日累计事实。scope/day 的业务新鲜度以 completed 轮次的最大 `observed_at` 为准，零选中计划也可完成轮次。
- 从 `ads-data-sync` 0.1.267 起，`today` 的 `post_product_list` 请求也采集商品状态和源 ROI。`plugin.ad_daily` 将商品状态保存在 `metrics_extra.product_status`，将平台返回的源 ROI 写入数值列 `onsite_mixed_real_roi2_shopping`。两者沿用现有 v4 格式，旧插件缺少这两个字段时仍可上报。

小时轮次合并请求当天 V2 计划列表中的状态、名称、起止时间和活动指标。逐页按 `campaignSnapshot` 上报，复用同一批完整响应筛选需查商品的计划。商品状态与源 ROI 仅随商品 `today` 快照上报。其余时段保留每 10 分钟的状态同步。存在待重放页或上游不支持合并字段时可回退到独立查询，两个确认流程互不替代。
- 商品分析行的消耗、成交金额、ROI 和订单量在结构化写入前统一规范化：
  `null`、空白字符串和 `"-"` 表示该指标未知，写入 SQL `NULL`；真实 `0` 保留。
  金额和 ROI 必须是能由 `NUMERIC(20,4)` 表达的有限数，订单量必须是
  `BIGINT` 范围内的整数；布尔值、分数订单量、非有限数及其他非法数值返回
  HTTP `422 / INVALID_AD_METRIC`（`retryable: false`），消息和 `errors[].loc`
  指明行号及字段，整批回滚。原始转储行不修改，成功接收时仍完整保存在原始存档中。
- 变更日志转储和覆盖核对遵循 §6.1 的事务及兼容约束。
- 用 HTTP 状态判断结果，错误响应带 `requestId`。部署地址和排查命令见
  [广告同步运维](../ops/analytics-sync.md)。

### 6.4 历史端点

`/batches`、work-list 和 `/cursor` 单日预检属于早期协议。当前扩展通过 `/coverage`
判断日级覆盖。迁移背景见 [dump 架构记录](../archive/dump-architecture.md) 和
[daily + coverage 方案](../design/daily-sync-with-coverage.md)。

## §7 4 域 ID 映射（核心连接键）

> **关键**：4 域跨表关联**不依赖**硬 FK（plugin 表间无 FK，靠 shared 5 元组 key）—— 与 ad_raw 同模式（D1 决策）。理由：避免 plugin 重写时连锁 cascade 删数据。

```
shop_id                       ← 跨域主键（=oec_seller_id=TikTok shop_id）
  ↓
main_order_id (订单)         ← 业务订单号
  ├─ order_line_id → sku_id → product_id → global_product_id
  ├─ fulfill_unit_id (包裹)    ← 物流粒度
  │     ├─ package_id
  │     ├─ tracking_no
  │     ├─ warehouse_id / name / region
  │     ├─ shipment_provider_id → shipment_provider_info.name
  │     ├─ logistics_service_id → logistics_service_name
  │     └─ delivery_time
  └─ payment_id (支付)        ← 结算粒度
        ├─ statement_id (已结)         ← 结算单
        │     └─ statement_detail_id (SKU 级)
        └─ statement_detail_id (未结时= 0 条)
reverse_order_id (售后/退款)  ← reverse_module[0]
  └─ reverse_status / reverse_type / refund_time
```

**别名映射**（已多 sample 验证）：
- `reference_id`（settlement 端单条 query param）= `trade_order_id`（settlement 字段）= `main_order_id`（订单）
- `oec_seller_id`（URL query）= `seller_id`（body）= `shop_id`（DB 列）

---

## §8 4 域数据流（卖家操作时间线）

```
T0  买家下单
   └─ POST /api/fulfillment/order/list
      → plugin.orders + plugin.order_lines
      → 19 modules 内联（price / delivery / fulfillment / reverse 等）

T1  卖家发货
   └─ POST /logistic_detail/list (per-order 查询)
      → plugin.shipments + plugin.tracking_events
      → 持续更新直到 action_code ∈ {50101, 80101, 110101}（物流终态）

T2  买家签收
   └─ tracking_events 最后一条 = action_code 50101
   └─ order 状态 → DELIVERED / COMPLETED（订单终态）

T3  结算周期触发（7~30 天后）
   └─ POST /api/v1/pay/statement/order/list?settlement_status=1
      → plugin.settlements（每行一个结算单）

T4  卖家看结算明细
   └─ POST /api/v1/pay/statement/transaction/detail
      → plugin.settlement_details（每行一个 SKU 级费用）

退款路径（独立，不影响订单状态）：
T'  买家发起退款
   └─ /return_refund/202309/cancellations/search  （详见 §5.1 (a) 已知 gap）
   └─ 同时：order.list 同 main_order_id 出现 reverse_module[]
```

**关键原则**：物流终态**独立于**订单终态判断。即使订单已 COMPLETED，只要物流还没拿到 50101 签收事件，插件继续拉直到拿到为止（避免漏抓延迟回传的签收事件）。

---

## §9 plugin.* 业务表 ER（plugin schema）

```
plugin.orders
  │ (shop_id, order_id)
  ├── plugin.order_lines         (1:N, shop_id+order_id+sku_id)
  ├── plugin.shipments           (1:N, shop_id+order_id → package_id)
  │      └── plugin.tracking_events  (1:N, shop_id+package_id+event_key)
  ├── plugin.settlements         (1:N, shop_id+statement_id+statement_version)
  │      └── plugin.settlement_details  (1:N, shop_id+sku_detail_id)
  └── plugin.after_sales         (1:N, shop_id+main_order_id → cancel_id)
         └── plugin.after_sale_items    (1:N, shop_id+cancel_id → line_item_id)
```

**重要变化（Phase 3, 2026-09-17）**：`plugin.raw_log` 表已 drop，原 8 张业务表 `log_id` FK 链全部断开。Plugin 间业务表不依赖硬 FK（逻辑链接靠 shared 5 元组 key）。

---

## §10 状态终态判断（关键决策）

| 域 | 终态判断字段 | 终态值 | 决策日 |
| --- | --- | --- | --- |
| 订单 | `main_order_status` | COMPLETED / CANCELLED | 2026-09-12（order-domain-business-rules.md §1）|
| 物流 | `tracking_events[].action_code` | 50101 / 80101 / 110101 | 2026-09-12（同上 §5）|
| 结算 | `settlements[].settlement_time != null` | 已结算 | 2026-09-13（catalog §7.6.2）|
| 售后 | `reverse_module[].refund_time != null` | 已退款 | 2026-09-13（同上 §7.4.4）|

**关键原则**：物流终态**独立于**订单终态判断。即使订单已 COMPLETED，只要物流还没拿到 50101 签收事件，插件继续拉直到拿到为止（避免漏抓延迟回传的签收事件）。

---

## §11 main_order_status 码值实测交叉验证（2026-09-14）

prod 店铺 7494864868604150914，494 单逐码取样 raw_log 原始响应（`order_status_module` + 伴随字段）：

| main_order_status | 单数 | 伴随证据 | 推断文本态 |
| --- | ---: | --- | --- |
| 100 | 1 | 无 tracking_no、无 reverse_module | UNPAID（待付款） |
| 101 | 71 | 有 tracking_no/receipt_id（面单已建）、无 reverse | AWAITING_SHIPMENT（待发货） |
| 102 | 329 | 有 tracking_no、18 单带 reverse | 已发货/运输中（IN_TRANSIT 一类） |
| 103 | 7 | 7/7 带 reverse_module（reverse_type=3 退货） | 售后/退货中 |
| 104 | 86 | 86/86 带 reverse_module（reverse_type=4 买家取消） | CANCELLED |

- raw 响应**只有 int 码**（main_order_status / sku_display_status / main_sub_order_status），无文本枚举
- 104/103 高置信（reverse_module 全量伴随）；101/102 需 Seller Center 页面 tab 对照终验
- **reverse_module 内嵌在 order/list 响应里**（reverse_order_id / reverse_type / reverse_reason / refund_time 齐全），取消/售后可从订单 dump 挖掘；reverse_type 枚举（3=退货 / 4=取消）为样本推断待核实

---

## §12 跨表 JOIN 模板（4 域合一查询）

```sql
-- 找一单的完整链路：订单 + 物流 + 结算 + 退款
SELECT
  o.order_id, o.main_order_status, o.payment_amount,
  s.package_id, s.tracking_number, s.carrier_name,
  st.settlement_id, st.settle_amount, st.earning_amount,
  -- reverse_module 不在 plugin.orders（需 plugin.after_sales 联表）
  ir.response_body->'data'->'main_orders'->0->'reverse_module' AS reverse_module
FROM plugin.orders o
LEFT JOIN plugin.shipments s
  ON s.shop_id = o.shop_id AND s.order_id = o.order_id
LEFT JOIN plugin.settlements st
  ON st.settlement_id IN (
    SELECT jsonb_array_elements(
      ir.response_body->'data'->'order_records'->0->'payment_id'
    )
  )
-- reverse_module 通过 intercepted_requests 链路
LEFT JOIN plugin.intercepted_requests ir
  ON ir.seller_id = o.shop_id
  AND ir.endpoint_path = '/api/fulfillment/order/list'
  AND ir.response_body->'data'->'main_orders'->0->'main_order_id' = o.order_id
WHERE o.shop_id = ?
  AND o.order_id = ?;
```

> 上面 SQL 是**伪码**示意，实际 JOIN 路径以具体查询需求为准。

---

## §13 TODO 清单（out of scope）

| # | 内容 | 状态 | 谁负责 |
|---|---|---|---|
| 1 | ~~dumps 端 `after_sales` 域接入（VALID_DOMAINS 加 + if/elif 链）~~ | ✅ 已完成（Lane `feat/after-sales-routing`） | — |
| 2 | 取消 endpoint 解析器（/return_refund/.../cancellations/search）| ❌ TODO | 同上 |
| 3 | `main_order_status` 状态码字典全集（§11 部分覆盖 100-104）| 🔄 部分 | feature/plugin-shop-analytics |
| 4 | 物流 tracking_events 字段完整结构 | ❌ TODO | 未抓到完整 burst |
| 5 | settlement `reasons_detail[].reason` 码表 | ❌ TODO | catalog §7.4.5 TODO |
| 6 | multi-package 订单 | ❌ TODO | catalog §7.4.6.3 TODO |
| 7 | chrome 端抓取规则 + 权限 | ❌ 跨仓 | chrome-plugins |
| 8 | dumps 上传失败重试策略 | ❌ 跨仓 | chrome-plugins |
| 9 | 物流空 body 修复（插件端 + 服务端 422 落地）| ✅ 已完成 | 插件记录诊断；服务端写 `plugin_logs` 并返 422 |
| 10 | 结算 0 行根因定位（Lane C 诊断 + parser fallback） | ❌ TODO | `dumps-tts-erp-refactor-proposal.md` Lane C（**不做回填**，见 review §G7 A13） |
| 11 | 严格 HTTP 语义落地（empty_response 改 422 + rowsWritten/data.status 删）| ✅ 已完成 | `/v2/order-sync/dumps` 当前以 HTTP 状态和 `code` 为准 |
# 广告计划当前状态快照（protocol v4 扩展，2026-11-29）

`POST /v2/analytics/sync/dumps` 新增 `dump.kind=campaignSnapshot`，与原有
`daily` / `today` 费用同步独立。广告插件每 10 分钟获取所有状态的计划列表，
每个原始响应页上传一次，不依据费用 coverage、是否有消耗或当前是否投放来跳过。
服务端先发布迁移/API，再发布插件；旧服务端会拒绝新 kind，插件不得将这种拒绝
当成成功，也不得为兼容而伪造费用 rows。旧费用 dump 协议继续有效。

```json
{
  "protocolVersion": 4,
  "requestId": "request-uuid",
  "scope": {"sellerId": "seller-1", "advertiserId": "advertiser-1"},
  "dump": {
    "kind": "campaignSnapshot",
    "endpoint": "/oec_ads/shopping/v1/oec/stat/post_campaign_list_v2",
    "method": "POST",
    "snapshotId": "collection-round-uuid",
    "page": 1,
    "pageCount": 1,
    "createdAt": "2026-11-29T08:00:00Z",
    "rows": [{"campaign_id": "campaign-1", "campaign_name": "计划一",
      "campaign_primary_status": "disable", "campaign_status": "campaign_disable",
      "campaign_opt_status": "1"}],
    "request": {"url": "https://ads.tiktok.com/oec_ads/shopping/v1/oec/stat/post_campaign_list_v2",
      "body": {"page": 1}},
    "response": {"status": 200, "body": {"code": 0, "data": {"table_v2": [[
      {"name": "campaign_id", "data": "campaign-1"},
      {"name": "campaign_name", "data": "计划一"},
      {"name": "campaign_primary_status", "data": "disable"},
      {"name": "campaign_status", "data": "campaign_disable"},
      {"name": "campaign_opt_status", "data": "1"}
    ]]}}}
  }
}
```

- `endpoint` 只接受 `post_campaign_list` 和 `post_campaign_list_v2` 两条现有路径。
  `rows` 为该页完整计划数组：保留源字段名，将 `table_v2` / `stat_data` 的
  `{name,data}` 单元格展开。`response` 保留原始 HTTP 响应，不能省略列表结构。
- `snapshotId`、`page`、`pageCount` 必填；`page >= 1`，`pageCount >= 0`。
  空列表允许 `page=1,pageCount=0` 或 `1`。该分支不带 `campaignId`、`day`。
  `method` 只接受源模板实际使用的 `GET` 或 `POST`，原方法随 raw 一起归档。
- `createdAt` 是该页实际采集时间，必须带时区，插件发送 UTC。重试必须复用
  原采集时间，不改成重试时间。超出服务器当前时间 5 分钟的时间戳拒绝。
- 源 HTTP 必须 2xx，源 `body.code` 必须 `0` 或 `"0"`，`data.table` /
  `data.table_v2` 必须数组；上传 rows 与源页条数、计划 ID 和三类状态必须一致。
  每行须有唯一非空计划 ID，以及至少一个非空状态字段。合法空数组成功，
  缺结构、源失败、坏行、部分提取均 422 `INVALID_CAMPAIGN_SNAPSHOT`，整页不入库。
- 状态表 `plugin.ad_campaigns` 自然键为 `(seller_id,advertiser_id,campaign_id)`；
  保存三个原始状态、名称、原字段 JSON、`observed_at`、`received_at`、源 endpoint、
  snapshot ID。只有更大的 `observed_at` 才能更新，同时间重放和旧结果晚到均不覆盖。
- 同事务写状态和 `plugin.ad_raw_log`，raw 的 `kind=campaignSnapshot`、
  `campaign_id/day/product_id=NULL`。原请求字段不变，`request_body.snapshot`
  额外记录 snapshot ID、page、pageCount。数据库失败返回 500 并回滚整页。
- HTTP 2xx 表示该页已完成处理，包括安全忽略重放/旧观察；响应为
  `{"code":0,"requestId":"…","data":{"kind":"campaignSnapshot"}}`。
  没有另一套状态成功信号。`snapshotId` 只用于诊断，不用于推断缺失计划。
- 本轮未见计划不删除、不标记暂停或结束。状态不参与 daily coverage，
  不写 `ad_daily`，不改变 ROI 或消耗计算。

读取 `GET /v2/reporting/ad-daily` 和 SPU 盈利广告明细时，费用行附带
`campaignStatus`：无观察为 `null`；有观察返回 `code,label,detail,observedAt,
receivedAt,isStale,rawPrimaryStatus,rawStatus,rawOptStatus`。这是**当前状态**，不是
费用所属日期的历史状态。按店铺、广告账户、计划三键关联；SPU 广告明细也返回
`seller_id/advertiser_id` 以区别同号计划。

状态映射以已保存采集样例为证：`delivery_ok/campaign_delivery_ok` →
`active/投放中`；`campaign_disable` → `paused/已暂停`；
`delete/campaign_delete` → `deleted/已删除`；其他 `disable` →
`not_delivering/未投放` 并保留原因；其他值 → `unknown/未知状态`。尚未验证的
“结束”码不猜测。样例见插件 `docs/demos/post-campaign-list-baseline-no-delete-response.json`
及本仓 `docs/plugins/monitor/01-api-captures.md`（商品互斥也会 primary=disable）。
`isStale` 由后端按 `min(observed_at,received_at)` 超过 20 分钟判断；浏览器离线或
登录过期时保留最后观察并展示过期，不伪装实时。没有当前状态的费用记录仍正常展示。

实现复用本项目 SQLAlchemy 2 / PostgreSQL 条件 upsert，没有新增依赖；机制参考
[SQLAlchemy 官方 ON CONFLICT 文档](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#insert-on-conflict-upsert)。
生产迁移 `0078_ad_campaign_status` 及 API 发布仍由人工执行。
该迁移用 `NOT VALID` 将原已验证约束的 `daily/today` 允许集合扩大，避免在
发布事务持有 DDL 排他锁时扫描历史 raw 日志；后续新增或修改行仍立即校验。
迁移同时移除 0018 遗留的 `ad_raw_log_kind_check`，仅保留新的
`ck_ad_raw_log_kind`，避免两条并存约束中旧允许集合继续拒绝计划快照。
若需要将数据库约束标记为已验证，人工可在**独立维护事务**执行
`ALTER TABLE plugin.ad_raw_log VALIDATE CONSTRAINT ck_ad_raw_log_kind`；
不要与原 DROP/ADD 共用事务，以免沿用尚未释放的排他锁。
参见 [PostgreSQL ALTER TABLE 文档](https://www.postgresql.org/docs/current/sql-altertable.html)。

---
