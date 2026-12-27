# tts-erp MCP 服务器

## 连接 ERP

ERP API 启动时提供 Streamable HTTP 端点 `/mcp`。本地示例为 `http://127.0.0.1:9877/mcp`，使用生产的 `/tts` 部署前缀时为 `https://chen.daqiangplatform.com/tts/mcp`。这里说明的是代码配置，实际可用性取决于部署版本。

在支持自定义请求头的 MCP 客户端中填写 URL 和自己的 ERP API Key。优先使用 readonly Key，并通过客户端的密钥管理功能注入。示例中的占位符不可原样发送。

```json
{
  "mcpServers": {
    "tts-erp": {
      "type": "http",
      "url": "https://chen.daqiangplatform.com/tts/mcp",
      "headers": {"Authorization": "Bearer <ERP_API_KEY>"}
    }
  }
}
```

**已有客户端迁移**　把原来的独立 MCP 地址改到 ERP 的 `/mcp`，把共享 MCP token 换成调用者自己的 ERP Key。移除服务端 `TTS_ERP_MCP_TOKEN` 和专为 MCP 设置的代理 Key。其他 ERP 作业可能仍依赖 `TTS_ERP_SERVICE_KEY`，请保留它们的配置。HTTP 模式无需单独启动 MCP 进程，stdio 配置不变。

### 授权和查询

1. 每个 HTTP 请求由 ERP 按[现有访问规则](../design/access-policy-module.md)鉴权。有效的 `tts_erp_session` 优先，其次是 `Authorization: Bearer <key>`，再其次是 `X-API-Key`。同源浏览器可使用已登录的会话。桌面客户端不会自动继承浏览器 Cookie。这里使用 ERP 自有凭据，未提供 OAuth 2.1 授权服务器或自动发现。
2. ERP 对 `POST /mcp` 要求 readonly 及以上，按调用者限流。工具清单描述全部 22 个只读工具。每次调用仍按目标 GET 的实际路径、查询参数、角色、页面权限和处理器规则检查。有效的低权限会话无法通过同时携带高权限 Key 提权。普通 API Key 没有个人页面权限，通用查表返回空目录。业务工具沿用各自的 ERP 授权规则。
3. [官方 Python SDK](https://github.com/modelcontextprotocol/python-sdk)（MIT，`mcp>=2.3,<3`）负责协议处理。ERP [管理 SDK 生命周期](https://py.sdk.modelcontextprotocol.io/run/asgi/)，使用无状态 JSON 响应。每条消息发往同一个 [Streamable HTTP](https://modelcontextprotocol.io/specification/latest/basic/transports/streamable-http) 地址，GET 不开长连接，返回 405。
4. 工具只发出预定义的 v2 GET。HTTP 模式通过进程内 ASGI 调用同一个 ERP 应用，仅传递当前请求的授权结果。不会转发调用者的明文凭据，不读取外部 API 地址或服务 Key，内部 GET 不重复消耗限流额度。stdio 适配器通过 HTTP 调用 ERP。两种模式共用工具定义和响应格式，不直连数据库，不重算财务指标。

### 部署

部署前在 ERP API 的虚拟环境中确认已安装 `pyproject.toml` 声明的 `mcp>=2.3,<3`。部署脚本默认不更新依赖。SDK 缺失或站点源配置不合法时，已认证的 MCP 请求会收到 503，其余 ERP 路由仍可用。

沿用 ERP 的 HTTPS 入口和反向代理。代理需保留部署前缀、原始 Host、Origin、Authorization 及 MCP 协议请求头。默认接受本机回环地址和 `https://chen.daqiangplatform.com`。使用其他公网域名时将 `TTS_ERP_MCP_ORIGIN` 设为该站点源，例如 `https://erp.example.com`，不含路径。未携带 Origin 的桌面客户端仍须通过 Host 和 ERP 身份校验。

已有独立监听端口的部署仍可运行 `tts-erp-mcp --transport streamable-http --host 127.0.0.1 --port 9879`，仅暴露 `/mcp`。这个兼容入口加载同一 ERP 应用，需要完整的 ERP 服务环境和数据库配置。原来只配远端地址和共享 Key 的代理请改连 ERP 主入口。避免向公网暴露明文 HTTP。

### 本地 stdio

支持子进程的客户端可以使用 `tts-erp-mcp` 或 `python -m tts_erp_v2.mcp_server`。默认传输为 `stdio`，也可通过 `--transport` 指定，优先于 `TTS_ERP_MCP_TRANSPORT`。

```json
{
  "mcpServers": {
    "tts-erp": {
      "command": "tts-erp-mcp",
      "args": ["--transport", "stdio"],
      "env": {
        "TTS_ERP_API_KEY": "<ERP_API_KEY>",
        "TTS_ERP_BASE_URL": "http://127.0.0.1:9877"
      }
    }
  }
}
```

仅 stdio 读取 `TTS_ERP_API_KEY`，为空时兼容 `TTS_ERP_SERVICE_KEY`。两者都未设置时退出码为 2。`TTS_ERP_BASE_URL` 默认为本机 `http://127.0.0.1:9877`，远程使用可信的 ERP HTTPS 基地址（含部署前缀，不含 `/mcp`）。请求超时 30 秒。

## 工具列表（共 22 个，全部只读）

| 分组 | 工具 | 对应 ERP API |
| --- | --- | --- |
| 上下文与店铺 | `get_llm_context` | `GET /v2/llm-context` |
| | `list_shops` | `GET /v2/commerce/channel-accounts` |
| 盈利与经营 | `spu_roi` | `GET /v2/analytics/spu-roi` |
| | `business_cockpit` | `GET /v2/bi/cockpit` |
| 广告 | `ad_daily` | `GET /v2/reporting/ad-daily` |
| | `ad_daily_options` | `GET /v2/reporting/ad-daily/options` |
| 订单 | `list_orders` | `GET /v2/commerce/sales-orders` |
| | `get_order` | `GET /v2/commerce/sales-orders/{order_pk}` |
| | `get_order_lines` | `GET /v2/commerce/sales-orders/{order_pk}/lines` |
| 商品与成本 | `list_products` | `GET /v2/commerce/channel-products` |
| | `get_product` | `GET /v2/commerce/channel-products/{spu_pk}` |
| | `get_product_variants` | `GET /v2/commerce/channel-products/{spu_pk}/variants` |
| | `missing_cost_products` | `GET /v2/reporting/missing-cost-products` |
| | `list_purchase_prices` | `GET /v2/reporting/purchase-prices` |
| | `focused_spus` | `GET /v2/reporting/focused-spus/{shop_pk}` |
| 售后 | `after_sales_cases` | `GET /v2/after-sales/cases` |
| 同步健康 | `sync_status` | `GET /v2/sync/status` |
| | `sync_freshness_overview` | `GET /v2/sync/freshness-overview` |
| | `sync_freshness` | `GET /v2/sync/freshness?shop_pk=...` |
| 通用只读表查询 | `list_database_tables` | `GET /v2/db/tables` |
| | `describe_database_table` | `GET /v2/db/tables/{schema}/{table}` |
| | `query_database_table` | `GET /v2/db/query/{schema}/{table}` |

多数业务查询使用内部主键 `shop_pk` / `spu_pk`；TikTok 的 `shop_id` 不能直接当作 `shop_pk`，先用 `list_shops` 或 `GET /v2/commerce/channel-accounts` 解析。

## 通用只读表查询

先用 `list_database_tables(schema="commerce", q="product", limit=10, offset=0)` 搜索，按 `next_offset` 取下一页。选中表后，用 `describe_database_table(schema="commerce", table="products_spu")` 查看字段，再用 `query_database_table` 筛选数据。

目录、字段详情、查询和 `get_llm_context` 动态表清单每次按当前身份检查权限。目录的 `total` 只统计可见且匹配的表。查询的 `total` 和游标只在授权行范围内生效。

- 内置 `admin` 角色和管理员 Key 可查全部通过安全检查的业务表。自定义角色只把 API 档位设为 `admin` 不会获得这个特权。
- 普通登录用户按对应业务 GET 的页面权限和档位查表。页面授权取各角色并集。只有表规则列出的字段可读，隐藏字段不能参与筛选或排序。
- 普通 readonly、readwrite Key 没有页面归属，目录为空，直接查表或查列返回 404。其他业务工具仍按各自的授权规则运行。
- 新建表默认仅管理员可查。管理员直接查询无需配置，目录最多延迟 60 秒刷新。向普通账号开放时，在 [TABLE_RULES](../../tts_erp_v2/accounts/table_access.py) 按完整 schema 和表名登记现有 GET 路由、可读列和行条件，补充权限测试。现有表新增列也需显式登记。

| 业务表 | 复用的业务范围 |
| --- | --- |
| `commerce.shops`、`commerce.products_spu`、`commerce.products_sku` | 店铺和商品接口。商品仅限已授权店铺，店铺管理视图权限允许查看待授权店铺 |
| `procurement.manual_product_costs`、`reporting.focused_spus` | 采购价和关注 SPU 接口各自的页面权限。仅含授权店铺，关注记录需有效且商品仍存在 |
| `plugin.ad_daily`、`plugin.intercepted_requests` | 广告日报和拦截请求接口各自的页面权限。拦截记录仅含无 seller 或已授权店铺的统计字段 |
| `analytics.bi_shop_daily`、`analytics.bi_scope_daily` | 经营驾驶舱的授权店铺日汇总 |
| `finance_next.component_types`、`finance_next.payouts` | 财务中心的费用类型和已授权 TikTok 店铺最新已发布打款记录 |

以下接口还会执行上述逐表检查。

| 端点 | 角色 | 说明 |
| --- | --- | --- |
| `GET /v2/db/tables` | readonly | `schema` 精确匹配，`q` 搜索表名或全名，均忽略大小写。按 schema、表名排序。`limit` 默认 50（1–100），`offset` 默认 0。返回 `{items: [{schema, table, column_count}], total, limit, offset, next_offset}`，最后一页 `next_offset=null`。MCP 始终分页。HTTP 完全不带参数时兼容旧版，返回所有可见表与可见列 `{items: [{schema, table, columns}], total}`。 |
| `GET /v2/db/tables/{schema}/{table}` | readonly | 字段详情 `{schema, table, columns: [{name, type, nullable, primary_key}], total, limit, offset, next_offset}`。默认每页 100 列，上限 100。 |
| `GET /v2/db/query/{schema}/{table}` | readonly | 查询单表，返回 `{schema, table, items, total, limit, offset, next_cursor}`。`limit` 默认 100（范围 1..500）、`offset` 默认 0（≥0）、`order_by`（可见列名）、`order` 默认 `asc`（`asc`/`desc`）；其余查询参数按列等值过滤。未指定 `order_by` 时按主键列排序。 |

约束：

- 仅支持单表等值过滤、排序和分页，**不支持 raw SQL、表达式过滤或写操作**（无 INSERT/UPDATE/DELETE/DDL）。
- 表名、列名由后端反射结果与白名单校验。不可查询、不存在、敏感表或排除 schema 返回 404；未知或隐藏的过滤列/排序列、非法过滤值、越界分页或非法 `order` 返回 422。
- MCP 工具 `query_database_table(schema, table, filters, order_by, order, limit, offset, cursor, include_total)` 中，`filters` 是 `列名 -> 值` 的等值条件字典；`filters` 里的分页、排序和总数参数会被忽略，以同名显式参数为准。
- HTTP API 的 `include_total` 默认 `true`；设为 `false` 时不执行 `count(*)`，`total=null`。MCP 工具默认 `include_total=false`，需要总数时显式传 `true`。
- 深分页把上一页返回的 `next_cursor` 原样作为 `cursor` 继续查询；`cursor` 不能与非零 `offset` 同用。游标绑定表、过滤条件、排序字段和方向，格式无效或更换条件复用返回 422。
- 游标要求可见的单列主键和可无损往返的标量排序列；自定义排序使用排序列加主键稳定去重，NULL 排在最后。复合或缺少主键、隐藏主键、JSON/数组/bytea 等不支持游标的排序继续使用 offset，`next_cursor=null`；显式对这类查询使用游标返回 422。
- 响应中的金额（Decimal）保持字符串格式，时间序列化为 ISO-8601 字符串，JSON 列保持结构化值；不在客户端转浮点重算。
- 进程内只缓存元数据 60 秒。`/v2/llm-context` 的动态表清单仅对管理员显示估算行数，个性化结果禁止共享缓存。

### 安全排除清单

以下 schema 不暴露：`information_schema`、`public`、`pg_*`。

以下表不会出现在 `GET /v2/db/tables` 中，也不可通过 `GET /v2/db/query/{schema}/{table}` 查询（返回 404）：

- `integration.credentials`
- `integration.tiktok_app_credentials`
- `security.api_keys`
- `security.user_sessions`
- `security.users`

表名或列名命中敏感词（`password`、`token`、`api_key`、`secret`、`credential`、`cipher`、`encrypted`、`cookie`，大小写不敏感子串匹配）时同样排除：整表不列出且不可查询，敏感列同时从表元数据和查询结果中隐藏，且不能作为过滤或排序列（422）。凭证解析仍只走 `tts_erp_v2/proxy/token_service.py`，通用表查询不提供绕过路径。

### 过滤示例

```bash
# 以下示例限管理员 Key。普通用户可在 ERP 同源会话中请求对应路径。
curl -sS -H "Authorization: Bearer $TTS_ERP_API_KEY" \
  "http://127.0.0.1:9877/v2/db/tables?schema=commerce&q=shop&limit=10&offset=0"

curl -sS -H "Authorization: Bearer $TTS_ERP_API_KEY" \
  "http://127.0.0.1:9877/v2/db/tables/commerce/shops"

# 按等值条件过滤 + 排序 + 分页；不需要总数时跳过 count(*)
curl -sS -H "Authorization: Bearer $TTS_ERP_API_KEY" \
  "http://127.0.0.1:9877/v2/db/query/integration/sync_jobs?job_name=tiktok.orders&status=succeeded&order_by=started_at&order=desc&limit=20&include_total=false"

# 下一页：NEXT_CURSOR 取上一页响应的 next_cursor，过滤与排序保持不变
curl -sS -H "Authorization: Bearer $TTS_ERP_API_KEY" \
  "http://127.0.0.1:9877/v2/db/query/integration/sync_jobs?job_name=tiktok.orders&status=succeeded&order_by=started_at&order=desc&limit=20&include_total=false&cursor=$NEXT_CURSOR"

# 店铺表：内部主键与平台等值过滤
curl -sS -H "Authorization: Bearer $TTS_ERP_API_KEY" \
  "http://127.0.0.1:9877/v2/db/query/commerce/shops?platform=tiktok&order_by=shop_id&order=asc&limit=50"
```

MCP 中等价的 `query_database_table` 调用参数示例：

```json
{
  "schema": "integration",
  "table": "sync_jobs",
  "filters": {"job_name": "tiktok.orders", "status": "succeeded"},
  "order_by": "started_at",
  "order": "desc",
  "limit": 20,
  "offset": 0,
  "include_total": false
}
```

后续页面移除 `offset`，添加 `"cursor": "<上一页 next_cursor>"`，其余过滤和排序参数保持不变。

完整端点语义见 [`docs/api/external-api.md`](../api/external-api.md#通用只读表查询v2db)。

## 验证与排错

用支持握手的客户端检查 `initialize`、`tools/list`，再调用 `list_shops` 验证数据访问。也可对本机执行以下请求，凭据从环境注入。

```bash
curl -i http://127.0.0.1:9877/mcp \
  -H "Authorization: Bearer $TTS_ERP_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}'
```

| 现象 | 排查方向 |
| --- | --- |
| HTTP 401 | 未携带 ERP 凭据、凭据失效或仍在使用旧 MCP token。检查代理是否透传请求头。 |
| HTTP 403 或 421 | 核对浏览器 Origin、代理 Host 和站点域名。 |
| 工具返回 403 | 核对相同 v2 GET 的角色与页面权限，以及是否有优先使用的浏览器会话。 |
| HTTP 429 | 命中 ERP 限流，按 `Retry-After` 等待。 |
| 查表工具返回 404 或 422 | 先核对 `list_database_tables` 白名单，再检查过滤列、排序和分页参数。 |
| 响应过长已截断 | 最多返回 50,000 字符正文，过长时缩小查询范围或分页。 |

按[测试指南](agent-testing.md)通过隔离入口检查协议、鉴权和工具映射。

```bash
bash scripts/test_isolated.sh fast tests/mcp_server tests/api/test_mcp_http.py tests/api/test_db_query.py tests/access
```
