# tts-erp 架构概览

## 1. 数据来源

[Sync Worker](process-architecture.md)从 TikTok Shop、妙手等上游同步业务事实。[浏览器插件](../api/dumps-data-contract.md)另行上报卖家中心的观察结果。两条链路有各自的采集时间和范围，核对差异时先确认[关联键](../business/endpoint-join-keys.md)和业务口径。

[数据库索引](../schema/README.md)区分现行读源和历史表。[页面索引](../guides/current-pages.md)按运营问题定位界面与接口。[部署拓扑](../ops/tts-erp.md#部署拓扑)说明 API、Worker、数据库和对象存储的位置。

## 2. 访问边界

[API](../../tts_erp_v2/app.py)托管页面、业务路由和 [MCP](../guides/mcp-server.md)。[端点清单](../api/_generated/endpoints.md)列出路由的最低角色。判断具体用户能否访问时，还要核对[页面授权](../../tts_erp_v2/accounts/route_pages.py)和处理器对会话、店铺范围的限制。详见[对外契约](../api/external-api.md)。

## 3. 同步状态

[批次、业务尝试和游标](process-architecture.md)回答不同问题。一次成功尝试可以没有新数据，多店批次也可能只有部分目标成功。状态与审计字段见[同步模型](../../tts_erp_v2/db/models/integration.py)。

## 4. 上游凭证

ERP 的访问身份与上游店铺授权分开管理。[凭证服务](../../tts_erp_v2/proxy/token_service.py)负责上游凭证生命周期，[刷新并发测试](../../tests/sync_worker/test_transaction_boundaries.py)验证旧请求不会覆盖新授权。留存与归档的未决事项见[数据库维护清单](../ops/database-maintenance-todos.md)。

## 5. 多供应商视频生成

[视频生成合同](../api/video-generation.md)以 workflowId/version 固定输入输出。中立 worker 复用 RunningHub 的持久任务与归档状态机，供应商 adapter 分别处理托管任务和云扉实例池；AIGate 资源按批次确认卡数创建并在批内复用，dry-run 全程本地模拟，不调用真实供应商。
