# Sync Worker scheduler 职责拆分（方案 B）

> 本文记录拆分时的 19 项任务等价性。后续已批准的旧报表退役将当前注册数改为 17，
> 见 [旧报表退役计划](2026-12-03-retire-legacy-reporting.md)；不应据本历史验证记录重新注册旧任务。

## 批准范围与必要性

用户于 2026-12-03 批准方案 B：将 822 行 scheduler.py 按职责拆分，保持同步行为等价。
仅修改文档不能解决注册、控制、执行和进程生命周期耦合，因此实施最小代码拆分；不引入任务框架、额外依赖、生产迁移或同步策略调整。

TaskStartSnapshot：`origin/master` / `8b1857e599c93afef901a7ea07dc2b046750b860`；任务分支
`refactor/scheduler-responsibility-split`；原有 `plugins/ads-data-sync` 脏状态不属于本任务。
ArchitectureReviewRequired：是；方案已获用户确认，以本文及既有架构文档为实现依据。

## 基线与复用

- `docs/architecture/architecture-overview.md`
- `docs/architecture/process-architecture.md`
- `docs/architecture/sync-transaction-boundaries.md`
- `docs/guides/agent-safety.md`、`docs/guides/agent-testing.md`
- 复用 `commerce.shop_access.authorized_shop_clause`、`jobs.runner.run_job`、
  `sync_worker.job_runner.run_with_sync_job`，不增加资格判断或审计 owner。
- 继续使用已有 APScheduler 3.x（项目约束 `apscheduler>=3.10`，MIT），不升级：
  https://apscheduler.readthedocs.io/en/3.x/userguide.html 。全局 executor worker 数量
  与每 job 的 max_instances 是不同控制，拆分不得混淆。

## 模块与依赖方向

| 模块 | 唯一职责 |
| --- | --- |
| `registry.py` | `JobSpec` 和唯一 `JOBS`；不加载数据库引擎、APScheduler 或业务 job |
| `controls.py` | 持久启停、控制值查询、读取失败 fail-open；依赖 registry |
| `shops.py` | 授权店铺枚举及测试店铺过滤；复用既有资格判断 |
| `execution.py` | 统一一次执行入口、TikTok 逐店执行/重试、系统任务、手动单店选择 |
| `child_process.py` | CLI 子进程、退出码、孤立 running 行补偿 |
| `scheduler.py` | APScheduler 装配、定时开关检查、补跑/错峰/并发策略 |

`main.py` 的 run 和手动 API 共用 execution 的一次执行入口。
定时路径仍是 scheduler → child_process → CLI → execution → jobs；手动 API 仍在原执行环境执行。
新模块不能反向依赖 scheduler；scheduler 对原公开导出作显式重导出，保留导入兼容。
原模块未公开的执行私有函数不做兼容包装；内部调用方和测试迁到真实 owner。
保留既有 `_record_failed_tick` 实现，不借重构删除历史逻辑。

## 行为不变量与复杂度预算

- 19 个注册任务的顺序、模块、入口、周期、scope 标志不变，停用任务不复活。
- UTC、线程池 2、每任务 max_instances=1、coalesce、misfire grace、补跑与 jitter 不变。
- 定时子进程命令不变；非零退出仍由 parent 补偿 running 审计行。
- 定时检查启停，手动运行绕过启停；未知 job 在创建 session factory 前拒绝。
- 授权店铺资格、测试前缀过滤、逐店失败隔离及原重试等待不变。
- 不在调度层增加 commit/rollback；网络与 backoff 不持有业务事务。
- 注册表导入、CLI list 不连接 DB。凭据刷新继续走既有 token owner。
- scheduler 目标约 200 行以内；registry 承载声明，其他模块各聚合一种职责；
  不添加通用执行器类、动态 facade、额外 fallback 或为 monkeypatch 制作转发层。

## TDD 与执行步骤

TDD Route: strict；Mode: auto；Authority: recorded auto decision。
原因：共享调度/生产执行接缝及 CLI/API 消费者迁移存在实际回归风险。
现有行为测试作为特征测试；新增结构与入口测试先 RED，再迁移到 GREEN。

1. 运行现有 sync worker、watchdog 和同步 API 的隔离基线。
2. 新增模块职责、唯一注册表、轻量导入、统一执行入口与失败传播测试，确认 RED。
3. 按 registry → controls/shops → execution/child_process → scheduler 顺序搬迁；
   只统一 CLI/API 的分发入口，不重写业务函数。
4. 更新生产调用方与测试 patch 接缝；测试覆盖实际 owner 而不是兼容重导出。
5. 更新 process-architecture / architecture-overview / sync-transaction 文档的 owner 引用。
6. 隔离运行定向测试、相关事务/代理/任务回归；运行 ruff、未定义名检查及主动 LSP。
   scheduler 为核心基础设施，正式 PR CI backend 可能选择全后端；最终门禁为 lint/frontend/backend。
7. 审查任务 diff、显式路径暂存、本地提交、推送并创建 PR，核验 CI；不合并 master 或操作生产。

## 验证与风险

唯一测试入口为 `bash scripts/test_isolated.sh ...`，使用当前调用创建的 ephemeral test DB；
不启动 daemon、不运行真实同步任务、不触达生产、不绕过隔离护栏。
验收包括原调度注册、补跑、开关、手动单店、退役任务拒绝、逐店失败/重试、token registry、
事务失败传播、子进程异常补偿、CLI 退出码、API 管理契约和 watchdog registry 消费。
新增结构测试证明模块依赖与注册表单源；现有测试迁移只改变导入与 patch 落点，不降低断言。

若基线失败，先区分环境/既有失败与本次引入，记录证据，不删除断言或扩大 skip。
CI 未完成不能声称满足正式交付门禁；生产部署不在本任务执行范围。

## 实施与本地验证记录

- 已拆成上述六个职责模块；`scheduler.py` 从 822 行减至 164 行。
- 对比起始提交 AST：19 项 JOBS 的值及顺序完全一致；16 个搬迁函数在忽略
  文档和类型注解后执行体完全一致。CLI/API 统一入口仅增加可注入 session factory。
- 新增 20 项职责/接口测试先 RED、后 GREEN；原有测试函数未删除，patch 迁到实际 owner。
- 分组隔离回归：worker 220、API 57、邻接 jobs/proxy 459、真实隔离子应用及
  collaborator 消费者 42，均零失败、零错误、零跳过。变更 Python 文件 ruff 与生产树
  未定义名检查通过；主动 LSP 发现的邻接类型问题已处理，接口返回契约保持不变。
- 测试模板最初停在 0080，落后当前 0088；使用 runner 从仓库 base schema 创建专用
  `tts_erp_test_scheduler_split_template`，不刷新其他任务共享模板，也不访问生产。
- 额外诊断：人为将 sync_worker 放在 jobs_tiktok 前面混跑，会让 shipment backfill 的
  11 项全表数量断言和图片扫描的 1 项数量断言失败。对未修改起始提交源码归档运行
  最小 229 项复现，恰好相同 12 个 test ID 失败，证明该跨目录夹具顺序污染不是本次引入。
  未修改无关夹具、未删除断言或增加 skip；最终仍以正常收集/CI 的结果验收。
- 正常目录收集顺序的综合隔离回归：778 项通过，0 failures / 0 errors / 0 skipped。
  命令按 API → jobs → proxy → scripts 消费者 → sync_worker 顺序选择上述受影响测试；
  全部测试使用同一次 runner 创建的 ephemeral clone，执行约 51 秒。
