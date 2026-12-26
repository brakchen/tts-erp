# tts-erp MCP 服务器

`tts_erp_v2/mcp_server` 是独立的只读 MCP（Model Context Protocol）服务器，把现有 v2 HTTP API 包装成 MCP 工具，供外部 MCP 客户端（桌面 AI 客户端、IDE 插件、通用 Streamable HTTP 客户端）查询 tts-erp 数据。控制台脚本为 `tts-erp-mcp`。

本仓库提供服务器代码、配置契约与测试；生产是否已部署、以何种入口暴露，以生产机实际配置为准，不在本文档中声明已上线。

## 架构

```text
MCP 客户端
  ├─ stdio（默认）：本机子进程启动 tts-erp-mcp / python -m tts_erp_v2.mcp_server
  └─ Streamable HTTP（可选）：HTTPS / Nginx → 127.0.0.1:9879/mcp（Bearer 鉴权）
        ↓
tts-erp MCP 服务器（tts_erp_v2/mcp_server）
  - tools.py：21 个只读工具，仅转发显式参数
  - client.py：httpx 异步 GET 客户端，注入 ERP API Key，30s 超时，响应超过 50,000 字符截断
        ↓ Authorization: Bearer <TTS_ERP_API_KEY>
tts-erp v2 HTTP API（默认 http://127.0.0.1:9877；生产 https://chen.daqiangplatform.com/tts）
        ↓
PostgreSQL / 同步数据
```

- MCP 服务器**不直连数据库**，所有工具调用都走既有 v2 API，角色校验、限流与访问策略仍由 ERP API 统一负责。
- 服务器只发出 GET 请求，所有工具都是只读的；业务公式、日期窗口、阈值和权限保留在后端。
- 工具把后端返回值作为文本原样返回（仅压缩 JSON 空白和超长截断），不在 MCP 侧重算财务口径。
- HTTP 传输为 stateless JSON（`stateless_http=True`、`json_response=True`），请求路径固定为 `/mcp`，不需要会话粘性或 SSE 长连接缓冲。
- 启动提示与配置错误写到 stderr；stdio 模式不在 stdout 输出额外日志，避免污染协议流。

## 鉴权边界

MCP 服务器涉及两套彼此独立的凭据，**不要混用**：

| 凭据 | 环境变量 | 谁校验 | 用途 |
| --- | --- | --- | --- |
| MCP 访问令牌 | `TTS_ERP_MCP_TOKEN` | MCP 服务器自身（`BearerTokenMiddleware`） | 仅用于 Streamable HTTP 模式。客户端必须发送 `Authorization: Bearer <token>`；缺失或错误返回 `401 {"detail":"unauthorized"}` 并带 `WWW-Authenticate: Bearer`。未设置该变量时 HTTP 模式拒绝启动（退出码 2）。 |
| ERP API Key | `TTS_ERP_API_KEY`（回退 `TTS_ERP_SERVICE_KEY`） | tts-erp v2 API | MCP 服务器进程调用 ERP API 时使用，由服务器注入到发往 ERP 的请求头。建议使用 **readonly** 角色 key；权限不足的接口会以工具错误返回 403。 |

- 客户端只持有 MCP token；ERP API Key 只存在于 MCP 服务器进程环境中，不转发给客户端，也不得放进客户端配置。
- MCP token 只用于进入 MCP 服务器，不会发往 ERP API。
- HTTP 模式支持 `--host 0.0.0.0` 外网绑定，但**推荐只绑定回环地址 `127.0.0.1`，由 Nginx 终止 HTTPS 后反向代理**；直接暴露明文 HTTP 会让 MCP token 和 ERP 数据在链路上裸传。
- 传输层不依赖 SDK 的 localhost DNS rebinding 过滤（因已有 Bearer 门禁而关闭）；未携带有效 token 的请求不会进入 MCP 处理逻辑。

## 启动方式

### stdio（默认）

```bash
# 在项目根目录或已安装环境中
.venv/bin/python -m tts_erp_v2.mcp_server

# 或使用控制台脚本
tts-erp-mcp
```

需要设置 `TTS_ERP_API_KEY`（或 `TTS_ERP_SERVICE_KEY`），缺省时进程打印错误并以退出码 2 结束。

### Streamable HTTP（可选）

```bash
export TTS_ERP_API_KEY="ttserp_ro_..."
export TTS_ERP_MCP_TOKEN="<random-mcp-token>"
.venv/bin/python -m tts_erp_v2.mcp_server --transport streamable-http --host 127.0.0.1 --port 9879
```

- 默认监听 `127.0.0.1:9879`，端点 `/mcp`。
- 必须设置非空 `TTS_ERP_MCP_TOKEN`，否则退出码 2。
- 可用 `TTS_ERP_MCP_TRANSPORT=streamable-http` 作为 `--transport` 的默认值；命令行参数优先。

### 外网 HTTPS / Nginx 示例

推荐让 MCP 只监听回环，由 Nginx 在 443 端口提供 HTTPS：

```nginx
server {
    listen 443 ssl http2;
    server_name mcp.example.com;

    ssl_certificate     /etc/letsencrypt/live/mcp.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/mcp.example.com/privkey.pem;

    location = /mcp {
        proxy_pass http://127.0.0.1:9879/mcp;
        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        # 显式透传 MCP 客户端的 Authorization: Bearer <TTS_ERP_MCP_TOKEN>
        proxy_set_header Authorization $http_authorization;

        proxy_buffering off;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
        client_max_body_size 4m;
    }
}
```

要点：`proxy_pass` 必须指向 `127.0.0.1:9879/mcp`；保留 `Authorization` 请求头（不要被 Nginx 其他规则清空或改写成 ERP key）；为慢查询留足超时。MCP 路径 `/mcp` 与 ERP 的 `/tts` 前缀互不影响，建议使用独立域名或路径并在 Nginx 侧限制来源 IP（如需要）。

### 通用 Streamable HTTP 客户端配置

所有密钥使用占位符，实际值来自客户端密钥管理或环境变量，不要写入仓库或文档。

```json
{
  "mcpServers": {
    "tts-erp": {
      "type": "http",
      "url": "https://mcp.example.com/mcp",
      "headers": {
        "Authorization": "Bearer <TTS_ERP_MCP_TOKEN>"
      }
    }
  }
}
```

部分客户端把 `type` 称为 `streamable-http`；按客户端支持的类型填写，URL 路径保持 `/mcp`。

### stdio 客户端配置

```json
{
  "mcpServers": {
    "tts-erp": {
      "command": "/opt/tts-erp/.venv/bin/python",
      "args": ["-m", "tts_erp_v2.mcp_server"],
      "cwd": "/opt/tts-erp",
      "env": {
        "TTS_ERP_API_KEY": "<readonly ERP API key>",
        "TTS_ERP_BASE_URL": "http://127.0.0.1:9877"
      }
    }
  }
}
```

本地开发可把 `command` 换成仓库内 `.venv/bin/python` 或 `tts-erp-mcp`，`cwd` 指向仓库根目录。若客户端不展开环境变量占位符，请从其密钥配置中注入真实值。

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `TTS_ERP_API_KEY` | —（必需） | MCP 服务器调用 ERP v2 API 的 API Key，建议 `readonly`。 |
| `TTS_ERP_SERVICE_KEY` | — | `TTS_ERP_API_KEY` 未设置时的回退 key。 |
| `TTS_ERP_BASE_URL` | `http://127.0.0.1:9877` | ERP v2 API 基地址；生产示例 `https://chen.daqiangplatform.com/tts`。 |
| `TTS_ERP_MCP_TRANSPORT` | `stdio` | 默认传输方式，`stdio` 或 `streamable-http`；可被 `--transport` 覆盖。 |
| `TTS_ERP_MCP_TOKEN` | — | Streamable HTTP 模式必需；所有 HTTP 请求须带 `Authorization: Bearer <token>`。 |

命令行参数：`--transport {stdio,streamable-http}`、`--host`（默认 `127.0.0.1`）、`--port`（默认 `9879`）。

## 工具列表（共 21 个，全部只读）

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
| | `query_database_table` | `GET /v2/db/query/{schema}/{table}` |

多数业务查询使用内部主键 `shop_pk` / `spu_pk`；TikTok 的 `shop_id` 不能直接当作 `shop_pk`，先用 `list_shops` 或 `GET /v2/commerce/channel-accounts` 解析。

## 通用只读表查询

除业务工具外，新增两个只读端点供 MCP 工具 `list_database_tables` 与 `query_database_table` 使用，也可由 readonly API Key 直接调用：

| 端点 | 角色 | 说明 |
| --- | --- | --- |
| `GET /v2/db/tables` | readonly | 列出可查询的表及列元数据，返回 `{items: [{schema, table, columns: [{name, type, nullable, primary_key}]}], total}`。只返回白名单内且非敏感的表和列；没有可见列的表不列出。安全元数据在进程内缓存 60 秒。 |
| `GET /v2/db/query/{schema}/{table}` | readonly | 查询单表，返回 `{schema, table, items, total, limit, offset, next_cursor}`。`limit` 默认 100（范围 1..500）、`offset` 默认 0（≥0）、`order_by`（可见列名）、`order` 默认 `asc`（`asc`/`desc`）；其余查询参数按列等值过滤。未指定 `order_by` 时按主键列排序。 |

约束：

- 仅支持单表等值过滤、排序和分页，**不支持 raw SQL、表达式过滤或写操作**（无 INSERT/UPDATE/DELETE/DDL）。
- 表名、列名由后端反射结果与白名单校验。不可查询、不存在、敏感表或排除 schema 返回 404；未知或隐藏的过滤列/排序列、非法过滤值、越界分页或非法 `order` 返回 422。
- MCP 工具 `query_database_table(schema, table, filters, order_by, order, limit, offset, cursor, include_total)` 中，`filters` 是 `列名 -> 值` 的等值条件字典；`filters` 里的分页、排序和总数参数会被忽略，以同名显式参数为准。
- HTTP API 的 `include_total` 默认 `true`；设为 `false` 时不执行 `count(*)`，`total=null`。MCP 工具默认 `include_total=false`，需要总数时显式传 `true`。
- 深分页把上一页返回的 `next_cursor` 原样作为 `cursor` 继续查询；`cursor` 不能与非零 `offset` 同用。游标绑定表、过滤条件、排序字段和方向，格式无效或更换条件复用返回 422。
- 游标要求可见的单列主键和可无损往返的标量排序列；自定义排序使用排序列加主键稳定去重，NULL 排在最后。复合或缺少主键、隐藏主键、JSON/数组/bytea 等不支持游标的排序继续使用 offset，`next_cursor=null`；显式对这类查询使用游标返回 422。
- 响应中的金额（Decimal）保持字符串格式，时间序列化为 ISO-8601 字符串，JSON 列保持结构化值；不在客户端转浮点重算。
- `/v2/llm-context` 的动态表目录同样在进程内缓存 60 秒；外部 `Cache-Control: no-cache` 契约不变，部署重启会立即清空缓存。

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
# 先看有哪些可查表和列（同时确认列名是否被隐藏）
curl -sS -H "Authorization: Bearer $TTS_ERP_API_KEY" \
  "http://127.0.0.1:9877/v2/db/tables"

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

## 健康检查与排错

服务器启动成功时 stderr 会输出监听地址（HTTP 模式），例如 `tts-erp-mcp: streamable-http listening on 127.0.0.1:9879/mcp (Bearer token required)`。可用带 token 的 MCP `initialize` 请求验证端到端：

```bash
# 缺少 token 应返回 401 {"detail":"unauthorized"}
curl -i -X POST http://127.0.0.1:9879/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}'

# 带正确 token 应返回 MCP initialize 结果
curl -sS -X POST http://127.0.0.1:9879/mcp \
  -H "Authorization: Bearer $TTS_ERP_MCP_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}'
```

常见现象：

| 现象 | 排查方向 |
| --- | --- |
| 进程退出码 2，提示缺少 API Key | 设置 `TTS_ERP_API_KEY` 或 `TTS_ERP_SERVICE_KEY`。 |
| 进程退出码 2，提示必须设置 `TTS_ERP_MCP_TOKEN` | Streamable HTTP 模式未配置 MCP token。 |
| HTTP 请求返回 401 `unauthorized` | 客户端未发送或发错 `Authorization: Bearer <TTS_ERP_MCP_TOKEN>`；检查 Nginx 是否透传 Authorization 头。 |
| 工具返回 `认证失败(401)` | ERP API Key 无效、被禁用或过期，检查 `TTS_ERP_API_KEY`。 |
| 工具返回 `权限不足(403)` | ERP API Key 角色不足；为 MCP 服务改用 readonly key 并确认接口允许 readonly。 |
| 工具返回 `无法连接 tts-erp API` | 检查 `TTS_ERP_BASE_URL`、ERP API 服务状态和网络连通性。 |
| 工具返回 429 | 触发 ERP API 限流，降低调用频率或检查共享同一 ERP key 的其他客户端。 |
| 工具文本末尾提示「响应过长已截断」 | 单次响应超过 50,000 字符；缩小 `limit`、增加过滤条件或改用分页。 |
| 查询表返回 404 | 表不存在、属于排除 schema/schema 不可见，或命中敏感表排除（如 `integration.credentials`）；先调用 `list_database_tables` 确认可查清单。 |
| 查询表返回 422 | 过滤列或 `order_by` 不在可见列中（含敏感隐藏列）、列值类型不匹配、分页参数非法、游标与 offset 同用、游标失效/上下文变化或表不支持游标。 |
| stdio 客户端无法完成握手 | 确认 stdout 未被额外日志污染；启动错误在 stderr；确认 `cwd` 和 Python 路径正确。 |

## 测试说明

测试位于 `tests/mcp_server/`：

- `test_mcp_client.py`：ERP 客户端环境变量优先级（`TTS_ERP_API_KEY` 优先于 `TTS_ERP_SERVICE_KEY`）、默认 base URL、Bearer 注入、空参数过滤、JSON 压缩、超长响应免重解析截断、401/403/404/422/网络错误映射、非 JSON 文本透传。
- `test_server.py`：21 个工具到 v2 端点的参数映射（含 `list_database_tables` / `query_database_table` 的 `filters` 合并、游标和可选总数）、工具 schema 不泄露密钥、后端错误转为 MCP `ToolError`、Bearer 中间件拒绝缺失/错误 token、缺少 API Key 或 MCP token 时退出码为 2、允许带 token 的 `--host 0.0.0.0` 外网绑定、stdio 握手与工具列表。
- `tests/api/test_db_query.py`：`/v2/db/*` 端点契约，覆盖 readonly key 访问、元数据字段与 TTL 缓存、敏感表/列排除、过滤/offset/游标分页、跳过总数、排序、索引、404/422 边界与类型序列化。

按仓库测试规则，测试须通过隔离入口运行，不得直接调用裸 pytest，也不要对生产形态数据库运行：

```bash
bash scripts/test_isolated.sh
```

测试只使用 mock transport 和本地 stdio 子进程，不访问生产数据。
