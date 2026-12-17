# docs/archive/ — 归档区

**归档 ≠ 删除**：这里的文档只作历史记录与取证用，**不得作为当前口径、契约或操作依据**。
现行文档看 [`docs/README.md`](../README.md) 的目录表。

- 顶层 `.md`：2026-10-03 文档整理时迁入的过时 / 已完成 / 被取代文档，以及原 `tech-doc/_archive/`
  的 v1 时代文档（平铺）。
- `migrate-v1-to-v2-2026-08-29/`、`sync-cron-legacy-2026-08/`：**冻结的历史代码**（v1→v2 迁移脚本与
  旧 cron 同步脚本），仅供取证，**禁止执行或恢复**（见 `AGENTS.md` §3）。

## 2026-12-18 MinIO 承载迁移与 RunningHub 旧执行记录

生产 MinIO 已迁出 HP desk：生产机直连云主机 MinIO，浏览器经生产机 `/minio/` 代理访问；旧经 frp `127.0.0.1:6005` 的链路已停用。当前拓扑见[部署手册](../ops/tts-erp.md#部署拓扑)。

[2026-11-07 RunningHub 执行记录](2026-12-18/aegis/work/2026-11-07-runninghub/20-checkpoint.md)：当日在 HP desk 隔离测试机上的执行与验证证据，浏览器测试层已退役，仅作历史取证。当前契约见 [RunningHub](../api/runninghub.md)。

## 2026-12-15 现行入口与历史资料

[本批资料](2026-12-15/)保留原目录层次。日期为整理日，实际下线时间见各文档和迁移记录。

| 历史资料 | 现在查哪里 |
| --- | --- |
| [SPU 利润劣化告警与表现对比](2026-12-15/spu-profit-deterioration/README.md)、[旧设计](2026-12-15/design/)与[旧统计投影](2026-12-15/business/statistical-projection.md) | 专用页面、API 和任务已移除。盈利分析见[业务口径](../business/spu-profitability.md)。 |
| [原驾驶舱设计](2026-12-15/design/bi-cockpit.md)与[旧趋势图方案](2026-12-15/design/bi-cockpit-zoom-and-roi-trend.md) | [经营概览与兼容接口](../design/bi-cockpit.md)，旧聚合接口仍可用。 |
| [原 API key 方案](2026-12-15/design/api-key-auth-design.md) | [密钥管理](../design/api-key-auth-design.md)和[用户会话](../design/user-account-authz-design.md) |
| [旧数据模型与 linkage](2026-12-15/architecture/) | [数据库索引](../schema/README.md)与 Alembic 迁移 |
| [过往迁移和退役计划](2026-12-15/plans/)、[前端交接](2026-12-15/handoff/) | 涉及旧报表、妙手店铺目录、拦截入口整合、旧调度器、视频处理和页面迁移。查[当前页面](../guides/current-pages.md)与[进程架构](../architecture/process-architecture.md)。 |
| [旧 Monitor 心跳与直连网关](2026-12-15/plugins/monitor/) | [通过 ERP 转发给 Zabbix](../plugins/monitor/zabbix-monitor.md) |
| [旧登录、广告存储、价格与盈利设计](2026-12-15/design/) | [账号与页面权限](../design/user-account-authz-design.md)、[广告日事实](../design/daily-sync-with-coverage.md)、[价格统计](../design/spu-price-statistics.md)、[盈利请求](../design/spu-profitability-technical-design.md) |
| [旧手动店铺升级](2026-12-15/ops/shop-onboarding-upgrade.md)、[旧环境交接](2026-12-15/handoff/dev-env-checklist.md) | [逐店授权](../api/tiktok-shop-oauth.md)、[本地环境指南](../guides/agent-testing.md) |
| [本机 PostgreSQL 容器备份](2026-12-15/ops/pg-backup-design.md) | 当前生产库在云端，见[部署拓扑](../ops/tts-erp.md#部署拓扑)。 |

旧采购助手退款台账由迁移 `0126_retire_buy_refunds` 退役。采购退款改查 1688 数据。每日发布与已下线的手工视频发布分开维护。

### 从旧文件名查找

早期 PRD、源码注释和第三方声明中记录的路径以当时的仓库为准。下表保留旧路径与归档原稿的对应关系。

| 原路径 | 历史原稿 |
| --- | --- |
| `docs/plans/2026-11-13-login-interaction.md` | [登录交互与写操作反馈](2026-12-15/plans/2026-11-13-login-interaction.md) |
| `docs/design/reuse-evaluation-2026-10.md` | [旧组件复用评估](2026-12-15/design/reuse-evaluation-2026-10.md) |
| `docs/handoff/p6-retirement-parallel-plan.md` | [P6 退役安排](2026-12-15/handoff/p6-retirement-parallel-plan.md) |
| `docs/handoff/p6-test-side-retirement-plan.md` | [P6 测试与资产清理](2026-12-15/handoff/p6-test-side-retirement-plan.md) |

## 2026-12-04 退役资料

[`source-listing-price/`](source-listing-price/retirement.md) 保存已下线采购参考信息的旧设计、数据模型版本、查询指南和历史枚举说明。仅供历史取证，不是运行或恢复依据；当前采购价以统一解析器与文件导入流程为准。

## 2026-10-03 新归档清单（原位置 → 归档原因）

| 文件 | 原位置 | 归档原因 |
| --- | --- | --- |
| `spu-real-roi-dashboard.md` | `tech-doc/analytics/` | SPU ROI 看板历史设计稿：M1–M19 旧公式（如 M17 含 `fee_est`）与现行代码 `_formula_v10.py` 不一致，且口径已唯一化到 `business/spu-profitability.md`（M 码对照见该文附录 D） |
| `roi-calc-prompt.md` | `tech-doc/analytics/` | 旧分析 prompt（v9 时代口径，与 v10 冲突）；有用内容已并入 `business/spu-profitability.md` 附录 B/C |
| `shop-fee-rate-definition-gap.md` | `tech-doc/analytics/` | 费率 r̂ 口径定位全过程（2026-09-29 定案）；结论与反证已并入 `business/spu-profitability.md` 附录 B |
| `spu-roi-full-loss-rubric.md` | `handoff/` | v3–v9 版本史 + 2026-09-07 时点数字，本来就是"非计算依据"的历史档案 |
| `spu-roi-v7-refactor.md`、`spu-roi-v8-ad-window.md` | `tech-doc/analytics/` | v7 / v8 时代技术方案，已被 v10 口径取代 |
| `typed-facts-plan.md`、`range-aggregate-history-sync.md` | `tech-doc/analytics/` | v3 区间聚合协议已废弃（migration 0020 清理遗留对象） |
| `reorg-plan.md` | `tech-doc/analytics/` | 状态：已实施（2026-09-05，migration 0007 系列） |
| `dump-architecture.md` | `tech-doc/analytics/` | 自带声明"不再反映现状"；现行 dumps 契约见 `api/dumps-data-contract.md`，广告逐日协议见 `design/daily-sync-with-coverage.md` |
| `ad-product-links-ui.md`、`ad-product-links-view.md` | `tech-doc/analytics/`、`biz-doc/analytics/` | 依赖的 `analytics.ad_product_links` 视图已由 migration 0020 删除，勿作取数依据 |
| `chrome-ext-order-sync-design.md` | `tech-doc/` | 设计稿；`plugin.raw_log` 已下线（Phase 3），§3.2 等内容失效 |
| `browser-login-design.md` | `tech-doc/` | 已被 `design/user-account-authz-design.md` 取代 |
| `procurement-ui-redesign.md` | `tech-doc/` | 自带 SUPERSEDED 声明（2026-08-31） |
| `refactor-tech-plan-v2.md` | `tech-doc/` | v2 重构已切流完成（2026-08-29） |
| `access-policy-module-review.md`、`access-policy-implementation-review.md`、`order-dump-intake-module-review.md`、`dumps-tts-erp-review.md` | `tech-doc/` | 评审过程记录，决策均已落地；模块设计见 `design/` |
| `audit-report-2026-09-12.md` | `tech-doc/` | 一次性审计报告（2026-09-12），结论已处理 |
| `handoff.md` | 仓库根 | 跨 session 交接笔记，最后更新 2026-09-15，已被 tower-do + `handoff/ACTIVE.md` 取代 |
| `sync-cron-legacy.md`（原 `SYNC_CRON_LEGACY.md`）、`migrate-v1-to-v2-archived.md`（原 `scripts/MIGRATE_V1_TO_V2_ARCHIVED.md`） | 仓库根 / `scripts/` | 早已自declare ARCHIVED 的指向性说明 |
| `order-sync-action-code-migration-2026-09-20.md` | `handoff/` | 迁移已完成的交接记录 |
| `biz-doc-readme.md` | `biz-doc/README.md` | 目录说明已并入 `docs/README.md` |

原 `tech-doc/_archive/` 内容（`analytics-sync.md`、`architecture.md`、`compatibility.md`、
`database-schema-design-v1.md`、`data-model-v1.md`、`data-model-survey-v1.md`、
`analytics-v2-migration-plan.md`、`after-sales-migration-v1.md`、`plugin-integration.md`、
`m3-parallel-dev-prompt.md`、`review-remediation-2026-08.md`、`openapi.yaml` 等）按原样平铺迁入，
归档事由沿用各自文档自带的声明。
## 2026-11-12 归档清单

| 文件 | 原位置 | 归档原因 |
| --- | --- | --- |
| `ui-style-system.md` | `design/` | 仍描述 2026-10-03「暖纸编辑体」（米色纸底、陶土橙 `#B8390E`、直角）。现行色板已于 2026-10-30 在 `tts_erp_v2/static/css/tokens.css` 改为墨绿导航、浅色纸面与白色内容面板；本文不再作为当前 UI 契约。 |
