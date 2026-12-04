# 退役旧成本快照与利润日报

## 授权、基线与必要性

用户在读写链路分析后明确要求“可以激进的做下线和删除”。本轮删除旧代码和公开接口；已披露仓库外消费者未核查，旧接口停止服务属于本次获批范围。不是生产数据删除授权。

TaskStartSnapshot：`origin/master` / `d2a9da89aa0c2b769be4716f2fcf02a22e632c59`；工作区原为干净的 master。任务分支 `chore/retire-legacy-reporting`。
前一项已批准的调度器拆分尚未合入 master，先将其提交 `66b7fc3e` 等价 cherry-pick 为 `23530581`，再仅在唯一 registry 移除两项任务。最终 PR 包含两项已批准工作，不改 master、不触碰 plugins。

ArchitectureReviewRequired：是。沿用现行 SPU 盈利与采购价 owner；不增加 owner、替代任务、兼容 endpoint、fallback 或第二套利润口径。只停开关或改文档不能关闭旧 CLI/API 入口，也不能消除重复写入，因此 Decision: code-change。

## 依据与边界

- `docs/guides/agent-safety.md`、`agent-testing.md`、`docs/architecture/sync-transaction-boundaries.md`。
- `docs/design/spu-profitability-technical-design.md`：当前盈利唯一 owner 为 `analytics.spu_profitability`。
- `reporting.purchase_cost` 保留统一生效采购价；采购价维护、导入、缺价、历史和首页覆盖率不变。
- 旧任务仅维护两张追加版本的旧派生表，不是现行 SPU 盈利来源。旧日报缺少 FX/费用/退款，不应再扩展。
- 物理历史表 `reporting.product_cost_snapshots` 和 `reporting.product_profit_daily` 保留，原始数据、审计记录不改；不增加删表迁移，不修改 base schema，不执行生产任务、SQL、迁移或服务操作。

## 退役清单

1. 删除 registry 两个 job，注册总数 19→17；CLI 和手动管理接口按现有 unknown-job 语义拒绝，不保留隐藏执行入口。
2. 删除 `jobs/reporting.py`、`reporting/cost_snapshots.py`、`reporting/profit_daily.py` 及只为旧报表服务的代码/导出。旧 coverage helper 如无生产调用则一起删除，不删除合法采购价 owner。
3. 删除 GET `/v2/reporting/cost-snapshots` 和 `/v2/reporting/profit-daily`、专用响应 DTO 和 SQL。认证调用返回标准 404；OpenAPI 不再声明，不保留 200 空数组或兼容壳。
4. 删除 coverage 的 `calculation_version` 字段及旧快照查询；四项业务计数仍直接读取统一采购价解析 SQL。首页消费字段不变。
5. 删除无运行职责的旧 ORM 映射/导出；物理历史表仍由已提交 SQL baseline/历史 migration 表达，不对真实表做 DDL。Alembic 现有 `include_object` 定点排除这两张无 ORM 的反射历史表，避免未来 autogenerate 建议 DROP；不扩大其他表的排除范围。保留必要的测试数据库历史表清理和历史 schema 描述，并明确其非运行态角色。
6. 删除旧实现专用测试；新增退役不变量和消费者验收，不削弱采购价、费率、盈利、授权、审计及事务测试。通用 scheduler 测试改用仍存续的系统任务。
7. 更新 API、LLM 自描述、PRD、架构及相关操作脚本和测试选择规则；历史归档/旧迁移不重写。新的盈利指导指向现行 analytics API，而非把旧日报伪装成新利润。

## TDD Route

Mode: auto；Decision: strict；Authority: recorded auto decision。
原因：公开 API 下线、跨模块删除以及 producer/consumer 边界，存在显著回归风险。
RED：新增测试验证 17 项注册、退役任务无法手动运行、旧路由/OpenAPI 缺席、coverage 无快照版本字段/SQL、旧专用模块/ORM 不可导入、LLM 不再推广旧链路。原实现应失败。
GREEN：最小删除旧链路、迁移通用测试接缝，覆盖 API 实际调用和采购价消费者。保留现有主功能断言。

## 验证与交付

1. 从只读分析确认的 owner/消费链复核当前代码；写此计划及 RED 测试。
2. 通过 `scripts/test_isolated.sh` 的任务专用 template 和 ephemeral clone 观察 RED，再完成删除并观察 GREEN。
3. 隔离回归 sync_worker、reporting（保留功能）、采购价/首页覆盖/LLM/API、当前盈利及 fixture/schema/测试选择检查；用正常目录顺序，避免既有跨域夹具顺序污染。已知环境/基线失败只做一次最小归属复现，不扩大 skip。
4. 对变更 Python 文件跑 ruff、生产树未定义名检查、主动 LSP、存活引用与代码/数据边界检查。
5. 明确路径 stage、中文 commit、推送任务分支并创建 PR；正式门禁以 lint/frontend/backend CI 为准。不自行合并，不部署。

验收：旧链路无法注册/导入/HTTP 调用，现行采购价和 SPU 盈利链路可用，历史表和数据未删除；无新 compatibility owner 或 fallback。未验证的外部旧调用会因获批 API 退役失败，须在 PR 说明中披露。

## 实施与本地验证记录

- 两项任务与全部旧执行/读取模块、DTO、ORM 已删除；当前 registry 恰为 17 项。
  AST 对比证明另 17 项的定义及顺序不变。生产树与 React 源码没有旧任务、旧表或旧模型的静态运行引用。
- 退役契约首轮 RED：16 项中 15 失败、1 通过；GREEN 与统一采购价规则测试合计 25 项通过。
  采购价仍由 `reporting.purchase_cost` 拥有；现行盈利模块和前端源码没有业务改动。
- 扩展回归迁移了仍要求旧路由、旧 LLM 推荐和 19 项注册数的断言；最终正常目录顺序
  **647 passed / 0 failures / 0 errors / 0 skipped**，包括采购价维护/导入、缺价、盈利、LLM、
  endpoint index、历史表 fixture cleanup、scheduler、模型与测试选择。
- 额外防止 ORM 删除触发未来 autogenerate 删表：6 项保留边界测试先观察仅两张历史表失败，
  加定点过滤后与退役/采购价测试合跑 **31 passed**；最终过滤器复查 **6 passed**。
  测试仅加载可信仓库 AST 中的纯过滤器和常量，不导入迁移环境、不执行 migration。
- 以上测试均经 `scripts/test_isolated.sh`，使用专用模板的 ephemeral clone；无生产连接或操作。
  本地 frontend 依赖落后且 `NODE_ENV=production` 会省略 devDependencies，已通过
  `npm ci --include=dev --prefix frontend` 按现有锁文件补齐；未更改依赖声明或绕过前端构建。
- 对整个合并交付差异的 42 个 Python 文件执行 CI 同口径 Ruff，通过；生产树未定义名与
  `git diff --check` 通过。关键文件主动 LSP 没有未处理错误；固定 SQL 及测试可信 AST 的
  静态安全告警经逐项审阅处置。全仓 Ruff 仍有既有债务，不将其说成全仓清零。
- 历史 migration、SQL baseline、两张物理表及历史数据未删除；没有新增 revision 或生产迁移。
  当前外部旧 API 客户端未知；这是已批准的破坏性 API 退役，不保留兼容壳。
  本地验证不替代 GitHub Actions 正式门禁，未合并或发布生产。
