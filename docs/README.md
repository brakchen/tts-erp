# docs/ — tts-erp 文档中心

## 按问题查找

- 页面在哪里、数字怎么核对，先看[运营页面与数据来源](guides/current-pages.md)。
- 查利润与财务，读[盈利公式](business/spu-profitability.md)、[预测与结算复盘](business/profit-forecast-audit.md)、[财务中心](api/external-api.md#财务中心)、[财务切换观察清单](ops/rollout-followups.md)和[数据库索引](schema/README.md)。
- 查数据延迟，读[同步任务](architecture/process-architecture.md)、[广告采集](ops/analytics-sync.md)、[售后水位](ops/after-sales-v2.md)和[中断批次核查](ops/tts-erp.md#中断批次核查与恢复)。
- 查内容生产，读[资产管理](design/media-asset-library.md)、[换装生成](api/runninghub.md)、[每日发布](video-publish/daily/architecture.md)和[设备控制](video-publish/daily/device-control.md)。
- 追溯已下线的页面、旧部署和迁移方案，读[归档索引](archive/README.md)。

## 目录与适用范围

| 目录 | 在这里找什么 | 先读 |
| --- | --- | --- |
| [business](business/) | 业务定义、时间与金额口径 | [术语](business/domain-language.md)、[盈利口径](business/spu-profitability.md) |
| [algorithms](algorithms/) | 模型目标、训练与核对经验 | [未结清利润模型](algorithms/README.md) |
| [api](api/) | 外部协议、权限、错误与请求示例 | [接口契约](api/external-api.md)、[端点清单](api/_generated/endpoints.md)、[插件接入](api/dumps-data-contract.md) |
| [architecture](architecture/) | 进程、系统边界和架构决策 | [概览](architecture/architecture-overview.md)、[事务](architecture/sync-transaction-boundaries.md)、[ADR](architecture/adr/) |
| [schema](schema/) | 数据表、视图、快照与迁移差异 | [结构索引](schema/README.md) |
| [design](design/) | 已实现模块的查询流程与技术选择 | [财务直查](design/finance-direct.md)、[SPU 查询](design/spu-profitability-technical-design.md)、[关注名单](design/focused-spus.md)、[访问策略](design/access-policy-module.md) |
| [guides](guides/) | 开发、协作、测试和排障步骤 | [开发命令](guides/commands-reference.md)、[安全边界](guides/agent-safety.md)、[常见问题](guides/common-bugs.md) |
| [ops](ops/) | 运行配置、发布恢复、观察项与事故记录 | [生产手册](ops/tts-erp.md)、[运行配置](ops/runtime-config-management.md)、[上线观察](ops/rollout-followups.md) |
| [plugins](plugins/) | 扩展专属接口调查、接入和验证 | [Monitor 遥测](plugins/monitor/zabbix-monitor.md)、[广告扩展](plugins/ads-data-sync/) |
| [video-publish/daily](video-publish/daily/) | 每日发布、执行设备与通知 | [架构](video-publish/daily/architecture.md)、[运行](video-publish/daily/operations.md) |
| [reference](reference/) | 枚举、上游资料与特定样本分析 | [枚举](reference/enums/README.md)、[妙手](reference/miaoshou-platform.md)、[订单样本](reference/plugin-order-data-analysis.md) |
| [testing](testing/) | 测试基线、固定样本、历史实测结果 | [测试执行指南](guides/agent-testing.md)、[测试域](guides/test-domains.md) |
| [validation](validation/) | 特定版本的验收证据与截图 | [SPU ROI V2 验收记录](validation/spu-roi-v2/README.md) |
| [plans](plans/) | 尚待验证的设计或计划中未实施的部分 | [插件店铺分析提案](plans/plugin-sourced-shop-analytics.md) |
| [handoff](handoff/) 与 [aegis](aegis/) | 协作入口、按日期保留的工作记录和验证证据 | [交接说明](handoff/README.md)、[Git 流程](guides/agent-git-workflow.md) |
| [archive](archive/) | 退役功能、替换前的架构与旧操作手册 | [历史资料与现行入口对照](archive/README.md) |

## 文档不一致时怎么查

- **业务口径**以对应业务契约为准。发现实现与确认口径不一致时记录差异，不要只按旧实现反推需求。字段语义注明上游、样本、需求或实测依据。
- **实际访问条件**先查[角色策略](../tts_erp_v2/access/_policy.py)和[页面映射](../tts_erp_v2/accounts/route_pages.py)，再看路由依赖及处理器。生成清单未覆盖全部处理器限制。
- **表结构**按目标版本的 Alembic 迁移核对。保留表不等于仍有消费者。生成的端点和 DDL 不手改。
- **是否上线**区分主干实现、实际部署版本、运行开关与数据覆盖。历史测试报告和提案只说明当时状态，不能替代运行核查。

## 维护约定

每个主题选一份现行契约，别处链接引用。提案标注状态，已落地部分整理进对应目录。退役后将旧稿移到归档，标明替代入口并更新相对链接。操作文档只列当前流程，历史发布命令不作为执行授权。提交与 CI 遵循 [AGENTS.md](../AGENTS.md)。

前端改动先读[组件规范](guides/frontend-development.md)，再看[视觉检查](guides/agent-testing.md#21-前端视觉验收)。验证结果要区分自动样本与线上实际页面。
