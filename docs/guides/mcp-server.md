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

HTTP 请求沿用 [ERP 授权](../design/access-policy-module.md)。同源浏览器的有效会话优先于 API Key，桌面客户端需要单独提供自己的 Key。ERP 不提供 OAuth 2.1 自动发现。

工具清单由 `tools/list` 返回，名称与查询参数见[工具定义](../../tts_erp_v2/mcp_server/tools.py)。能看到工具不代表能读取业务数据。实际调用还会检查目标 GET 的角色、页面权限和查询范围。

### 部署

部署前在 ERP API 的虚拟环境中确认已安装 [pyproject.toml](../../pyproject.toml) 声明的 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)（MIT，`mcp>=2.3,<3`）。部署脚本默认不更新依赖。SDK 缺失或站点源配置不合法时，已认证的 MCP 请求会收到 503，其余 ERP 路由仍可用。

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

## 通用只读表查询

用 `list_database_tables` 搜索可见表，`describe_database_table` 查看可用列。普通 API Key 没有个人页面权限，目录为空时可改用已授权的业务工具。普通用户的查表范围见 [TABLE_RULES](../../tts_erp_v2/accounts/table_access.py)。

以下示例需要管理员权限。在 MCP 客户端调用 `query_database_table` 查看最近成功的订单同步尝试。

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

如有 `next_cursor`，下一页以 `cursor` 传回并移除 `offset`，保持筛选和排序不变。权限边界、敏感数据排除和分页限制见[查表契约](../api/external-api.md#通用只读表查询v2db)。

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
