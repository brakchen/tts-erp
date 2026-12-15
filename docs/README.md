# docs/ — tts-erp 文档中心

## 按问题查找

- 页面在哪里、数字怎么核对，先看[运营页面与数据来源](guides/current-pages.md)。
- 查利润与财务，读[盈利公式](business/spu-profitability.md)、[预测与结算复盘](business/profit-forecast-audit.md)、[财务中心](api/external-api.md#财务中心)和[数据库索引](schema/README.md)。
- 查数据延迟，读[同步任务](architecture/process-architecture.md)、[广告采集](ops/analytics-sync.md)、[售后水位](ops/after-sales-v2.md)和[中断批次核查](ops/tts-erp.md#中断批次核查与恢复)。
- 查内容生产，读[资产管理](design/media-asset-library.md)、[换装生成](api/runninghub.md)、[每日发布](video-publish/daily/architecture.md)和[设备控制](video-publish/daily/device-control.md)。
- 追溯已下线的页面、旧部署和迁移方案，读[归档索引](archive/README.md)。

## 1. 目录结构

| 目录 | 放什么 | 例子 |
| --- | --- | --- |
| [`business/`](business/) | **业务口径与语义（事实层）**：指标怎么算、字段在业务上代表什么 | [`business/spu-profitability.md`](business/spu-profitability.md)（盈利口径唯一事实文档）、[`business/domain-language.md`](business/domain-language.md) |
| [`api/`](api/) | 端点与协议契约（对外约定，live contract） | [`api/external-api.md`](api/external-api.md)、[`api/dumps-data-contract.md`](api/dumps-data-contract.md) |
| [`reference/`](reference/) | 事实参考手册：枚举值、接口目录、上游平台资料 | [`reference/enums/`](reference/enums/)、[`reference/tiktok-seller-center-api-catalog.md`](reference/tiktok-seller-center-api-catalog.md)、[`reference/tiktok-open-api-pagination.md`](reference/tiktok-open-api-pagination.md)（TikTok Open API 202309 分页与 page_size 实测） |
| [`architecture/`](architecture/) | 系统结构、数据模型、ADR、退役记录 | [`architecture/architecture-overview.md`](architecture/architecture-overview.md)、[`architecture/adr/`](architecture/adr/) |
| [`design/`](design/) | 已落地的技术方案 / 模块设计（含实现决策） | [`design/spu-profitability-technical-design.md`](design/spu-profitability-technical-design.md) |
| [`plans/`](plans/) | 实施计划与提案，按文首状态核对主干 | [`plans/plugin-sourced-shop-analytics.md`](plans/plugin-sourced-shop-analytics.md) |
| [`guides/`](guides/) | 流程、操作、排障指南（agent 流程、测试、命令、常见坑） | [`guides/agent-safety.md`](guides/agent-safety.md)、[`guides/common-bugs.md`](guides/common-bugs.md) |
| [`ops/`](ops/) | 部署、运行维护、备份、事故复盘 | [`ops/tts-erp.md`](ops/tts-erp.md)、[`ops/incident-reports/`](ops/incident-reports/) |
| [`handoff/`](handoff/) | 跨会话协调文档：团队上手说明、环境清单、专题执行记录（**不含实时状态表**） | [`handoff/README.md`](handoff/README.md)、[`handoff/session-summary-2026-11-08.md`](handoff/session-summary-2026-11-08.md) |
| [`archive/`](archive/) | 归档区：过时、已完成、被取代、仅供取证的内容 | 见 [`archive/README.md`](archive/README.md) |

写新文档时按上表选目录；`design/` 与 `plans/` 的区别是**是否已落地**，落地后把
`plans/` 里的方案移进 `design/`（或按情况进 `archive/`）并改状态行。

## 2. 维护原则

- **口径单点定义**：盈利 / ROI / 费率等计算口径只在
  [`business/spu-profitability.md`](business/spu-profitability.md) 定义一次，其他文档只引用，
  不得另行定义或改写公式。同一字段（如 `onsite_roi2_shopping_sku`）的业务语义同理只定义一次。
- **来源标记**：字段语义必须标注来源（`user spec` / `TikTok OEC 文档` / `dump 推断` / 生产实测），
  未验证的标 ⚠️。
- **状态行**：方案类文档开头必须有状态行（待评审 / 待实施 / 已实施 / 已废弃）。状态变了就更新，
  否则它就是"错误引导"。已过时但有取证价值的文档移入 `archive/` 并保留原状态行。
- **变更追踪**：业务语义变更在 commit message 写 `biz:` 前缀，与代码改动同步提交。
- **文档与代码同改**：改端点、字段、口径时同步改契约文档与测试注释里的引用路径。

## 3. 前端开发入口

- **已确认开发标准**：[`guides/frontend-development.md`](guides/frontend-development.md)——免费 HeroUI 优先；导航、Header、Footer 和应用骨架统一复用；页面专用内容可定制，避免大量样式覆盖。
- **现有验证能力**：[`guides/browser-ui-layout-audit.md`](guides/browser-ui-layout-audit.md)、[`guides/agent-testing.md`](guides/agent-testing.md)。
