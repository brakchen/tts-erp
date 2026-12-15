# tts-erp 常见 bug + 修复

> 本文档包含 tts-erp 项目的常见 bug 和修复方案。
> 通用约束和边界规则见 `AGENTS.md`。

## 1. 常见 bug 表格

| 症状 | 原因 | 修复 |
| --- | --- | --- |
| `106001 invalid sign` | 签名格式错（最常见） | `TTS_DEBUG_SIGN=1` 看 canonical，对比 §2.1 |
| `105005 Access denied` | app 没勾 scope | Partner Center 改 app scope + 重新授权 |
| `36009004 PageSize is required` | body 字段名/格式错 | 查 TikTok API 文档 Request Body 章节 |
| v2 端点传 `?shop_id=` 没过滤 | v2 只认内部 id，静默忽略 | 先查 `shop_pk`（§2.4） |
| 物流数据多日不更新 | 调度、授权、执行或水位异常 | 见 §2.5 |
| `psycopg.OperationalError` | 连接目标、网络或服务异常 | 按环境排查，见 §2.6 |

## 2. 详细说明

### 2.1 签名错误（106001 invalid sign）

**原因**：签名格式错（最常见）

**修复**：

1. 只在本地隔离环境使用虚构凭据与测试请求，设置 `TTS_DEBUG_SIGN=1`。不要共享原始调试输出
2. 查看 stderr 输出的 canonical 字符串
3. 对比 `docs/reference/tiktok-hmac-signing.md` 中的规范
4. 检查 keys 是否按字母序、shop_cipher 是否在 query、body 是否 URL-encode 了

### 2.2 权限错误（105005 Access denied）

**原因**：app 没勾 scope

**修复**：

1. 登录 TikTok Partner Center
2. 找到对应 app
3. 修改 app scope 勾选所需权限
4. 重新授权

### 2.3 字段缺失（36009004 PageSize is required）

**原因**：body 字段名/格式错

**修复**：

1. 查 TikTok API 文档 Request Body 章节
2. 确认字段名拼写和格式
3. 检查必填字段是否都传了

### 2.4 过滤无效（v2 端点传 `?shop_id=` 没过滤）

**原因**：v2 只认内部 id，静默忽略

**修复**：

1. 先查 `shop_pk`（内部主键）
2. 用 `?shop_pk=<内部 id>` 过滤
3. 参考 `docs/api/external-api.md` 中的过滤规则

### 2.5 物流数据不更新

1. 在定时任务页核对 `tiktok.logistics` 的周期、开关、授权店铺和最新批次。查该店的尝试记录，其他店成功不代表本店成功。
2. 对照[部署手册](../ops/tts-erp.md#运行状态与日志)检查生产应用机的系统级 Worker 及日志。若批次阻塞，先按恢复流程核实，不按心跳年龄直接重跑。
3. 检查 `integration.sync_jobs.extra.logisticsV2` 的冻结目标、成功、失败、未处理数和 `published`。售后按各店订单、物流和售后来源确定签收统计范围，见[售后排查](../ops/after-sales-v2.md)。

### 2.6 数据库连接错误

- 生产使用云 PostgreSQL。在应用机核对服务日志、到云库的网络和白名单。不要把 HP desk 测试容器当作生产库重启。
- 本地测试先检查宿主机 PostgreSQL 18、测试配置与 `PG_DOCKER=''`，按[本地指南](agent-testing.md)检查环境。回环应用单独使用开发库。
- 排查只记录错误类型、时点和已脱敏的环境信息。发现历史导入残留时先确认归属与保留要求，不要批量清理未知文件。
