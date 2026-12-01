# Agent 测试指南

本文定义 `tts-erp` 中编码 agent 唯一受支持的测试工作流。测试结果只有成功和失败两种，不需要测试报告或证据归档。

## 1. 环境准备

- 验证机器：开发机或现有 `tts-erp-test` 验证虚拟机（8 CPU / 7.2 GiB，固定容量，不扩容）。浏览器测试与前端构建并行时容易耗尽资源，优先最窄选择；有资源竞争迹象时单独重跑失败用例。
- 前置体检：`bash scripts/envsetup/install-test-deps.sh --check`；缺前置用对应安装脚本补齐。Bash 验证需要 Linux 或 WSL 环境。
- 新 worktree：`.venv`、`.env.test`、`frontend/node_modules` 均被 gitignore，必须先用 `bash scripts/envsetup/prepare-worktree.sh --scope auto --base "$target_sha"` 准备（`--scope backend` 免浏览器；`--scope fast` 完整验证；`--check`/`--dry-run` 不改环境）。
- Node：前端相关选择需要 `frontend/package.json` engine 范围内的 Node，以及 worktree 本地的 `npm ci --prefix frontend`。禁止跨 worktree symlink `frontend/node_modules`（ESM 解析按真实路径走，会解析到另一个 worktree 的 `package.json`），禁止在 lane 间共享可写 `node_modules` 或 Vite 缓存，不要手改 `node_modules`——用 `npm ci`。
- `.env` 规则：禁止编辑指向主仓的 `.env` symlink；禁止提交 `.env`、`.env.test`、凭证或拷贝的密钥；临时覆盖放进程环境或 gitignore 的 worktree 本地文件，用完删除。

## 2. 测试前准备

### 2.1 唯一入口与隔离

- 唯一入口是 `bash scripts/test_isolated.sh ...`：每次运行把 `tts_erp_test_template` 克隆为 per-session 临时 `tts_erp_test_*` 库，注入 `TTS_ERP_DB_URL_TEST`，跑完销毁。不存在直接运行器或共享数据库回退。
- 禁止对 `tts_erp`、`tts_erp_prod` 或任何生产形态库名运行测试；`tests/conftest.py` 在缺少当前隔离 run 证明时以状态 2 硬退出，仅"长得像测试库"的 URL 不构成授权。禁止设置 `TTS_ERP_TEST_OFF=1`。
- 禁止直接调用底层测试框架或低层包装器；禁止选择 `all`、`coverage` 或归档迁移域——`docs/archive/migrate-v1-to-v2-2026-08-29/` 下的套件包含或恢复生产迁移行为。
- 连接身份由 `scripts/_test_db_connections.py` 统一裁决：环境里的 `PG*` 路由/角色变量和未验证的 Docker 路由会被拒绝，不要静默 unset 或猜别的目的地。
- 多个隔离运行互不影响（各自克隆、各自销毁）；浏览器测试与前端构建受主机容量队列调度，排队等待属正常现象。

### 2.2 模板与迁移

- 模板库默认由仓库内的离线基线 `alembic/base_schema.sql` + 迁移链构建，**不需要生产库可达**(CI 与干净开发机同一路径);只有显式 `--from-prod` 才走旧的生产 schema 导入。
- 迁移/表结构变化、模板缺失或过旧时，先刷新模板:`bash scripts/test_isolated.sh --refresh-template fast`。
- 克隆或前置失败时，停止并用 `bash scripts/envsetup/install-test-deps.sh --check` 修复，禁止换用其他运行器或共享数据库。
- 迁移验证只能走 isolated 运行器，对 `tts_erp_test_template` 及其临时克隆进行；迁移变更给 baseline 命令加 `--refresh-template`。
- 基线文件需要刷新时(极少),由运维在有生产访问的机器上跑 `bash scripts/envsetup/dump-base-schema.sh` 并提交。

### 2.3 范围与命令

- 普通改动：跑最窄相关测试。`bash scripts/test_isolated.sh fast` / `unit` / `<domain>` / 具体文件或用例；domain 名可带或不带 `domain_` 前缀。
- 测试基础设施改动（选择、baseline 驱动、隔离、报告、全局收集与夹具）：`bash scripts/test_baseline.sh --scope fast --base "$target_sha"`。
- `tests/e2e/` 变更：在其获批环境中单独跑受影响的 smoke 命令，不进自动门禁。
- 文档类变更：验证链接、引用路径与 Markdown 即可，通常不需要应用测试。
- 前端自动回归保留 Vitest 组件测试、源码/构建契约和后端页面/API 测试；本地 mock 浏览器回归层已于 2026-11-29 退役。Playwright/Chromium 仍供显式 `e2e` smoke 使用；真实布局、焦点和原生浏览器行为按需手动验收，不把组件/HTTP 测试当成等价覆盖。
- 命名场景保留 `page-assets`（页面资产契约）和 `account-page`（账户页面/API 契约）；已删除的登录浏览器场景不再可选。

日常改动先用 `bash scripts/test_baseline.sh --scope auto --base "$target_sha" --plan`
查看选择，不把 `fast` 当成每个小改动的默认范围。选择器复用已登记的 provider/consumer
映射；未知路径、共享底层、删除测试及显式 `--scope fast` 仍保留宽范围。当前补充的映射：

| 改动 | 自动选择的回归边界 |
| --- | --- |
| `api/v2/reporting.py` | 报表与采购写入 API、事务/权限、价格下游、真实 API 消费者，以及 dashboard/manual-costs 组件 |
| `jobs/tiktok/shipment_stubs.py`、对应 one-off backfill | TikTok 订单/详情/物流/回填、Worker 事务，以及 analytics/ROI 读取方 |
| 已登记 `plugins/*` gitlink、`.gitmodules` | 子模块元数据一致性与 ERP 插件接收契约；采集器自身测试仍由独立插件仓库负责 |

只匹配登记的具体路径；未知插件、插件目录内意外的主仓文件、相邻新模块不会继承窄范围。
增加映射时同时补选择器测试，核对生产者、读取方和权限/事务边界；不得用路径匹配省掉
真实消费者。测试选择器、全局夹具等基础设施本身变更，最终仍按 §3 跑一次完整门禁。

### 2.4 测试数据规则

- 测试数据加 `TEST_` 前缀；夹具只清理自己创建的行。
- 不假设生产形态的表为空；不删除或改动非测试行；不依赖执行顺序或其他测试遗留数据。

API 隔离夹具保留每例前后清理和缓存重置。其有序清理 SQL 在同一事务内批量提交给
PostgreSQL，减少客户端往返；不省略清理时点、不共享跨例 Session，也不改变删除谓词
和外键顺序。清理失败必须回滚并使测试失败。

组件参数矩阵按责任保留覆盖：请求参数/分页/权限检查可以使用少量行，另保留真实满页
的分页→筛选→清除链；纯请求测试可以隔离无关汇总子树，但保留真实汇总的布局、日期、
指标解释和写入后刷新联动用例。不得通过减少断言、增加超时或关闭全局隔离换取提速。

### 2.5 后端耗时定位与准备成本

先读已有门禁的阶段耗时和慢用例，再对相同小范围比较 `setup`、`call`、`teardown`：

```bash
bash scripts/test_isolated.sh fast tests/scripts/test_test_runtime.py --durations=0
```

`test_execution` 包含 pytest 启动和退出收尾，可能大于 `pytest_total`；阶段耗时还包含
隔离环境准备与销毁。不要把差额全部记为数据库成本，也不要为测量再次跑完整基线。
函数级 profiler 会放大 Python 执行成本，用它定位调用链，用未启用 profiler 的相同
用例比较实际时间。

- 合成构建项目的缓存测试使用可控 Node/npm 版本命令，仍验证版本变化导致缓存失效；
  真实前端构建和运行时版本检查继续使用实际工具链。
- 媒体测试可复用按模块生成的不可变输入，每例复制到自己的目录和对象存储替身；
  编码输出、失败恢复和导出仍在真实处理链上验证，不共享可变工作目录。
- 在事实查询前拒绝的参数用例只准备真实授权店铺；需要检查来源完整性或查询结果的
  用例仍准备完整事实。夹具提交前保存后续所需标量 ID，避免为读取 ID 再刷新 ORM 对象。
- 除 §2.6 限定的真实服务 provider 外，不缓存跨例可变应用；不共享跨例数据库 Session
  或可变事实，不关闭垃圾回收或 pytest 异常检查。
  普通库名检查复用 `db_safety` 的纯分类函数，不加载 HTTP 依赖；实际重建仍调用
  `api.deps` 的同一个破坏性操作 guard。HTTP 权限模型只在实际角色检查时加载。

### 2.6 复用测试环境的边界

- Remaining-console 的六个真实 API 模块通过同一 pytest Session 内的 provider，按
  根路径和 `/tts` 各复用一个真实子进程。每次取用重新核对运行证明、进程及 HTTP nonce；
  启动或身份校验失败就关闭 provider，不能自动重启掩盖失败，也不跨隔离运行复用。
  模块仍独立创建账号、canary 和数据库工厂；每例的可变事实、提交和精确清理不变。
- 每个模块/前缀使用独立真实回环源地址，保持原来相互独立的登录限流预算；所有 ERP
  客户端由 `OwnedClone.client()` 新建 cookie jar 和连接池。不得伪造转发 IP、关闭限流，
  或跨模块/前缀共享客户端与数据库 Session。provider 在 Session 结束时关闭全部子进程；直接测试进程生命周期
  和隔离拒绝的用例继续使用原始启动接口。
- Vitest 使用原生 `projects`：只有 `vite.config.ts` 显式列出的、已审计为无 DOM 依赖的
  文件进入 Node 项目；其他文件默认进入 jsdom 并加载现有 DOM setup。两个文件清单互斥，
  路径/用例名筛选与 JSON 报告保持一致，共用原来的 3/2 worker 预算和逐文件隔离。
  不能按 `.ts` 后缀自动迁移；存储、bootstrap、hook 或间接导入组件的测试仍需浏览器环境。

### 本地启动与手动验证

手动验收在开发机运行回环实例，使用本地测试配置和独立测试库；通过已生成的前端产物验证页面时先执行前端构建：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
npm ci --prefix frontend
PATH="$PWD/.venv/bin:$PATH" bash scripts/build_frontend.sh
```

在 Git 忽略的 `.env.local` 设置本地测试数据库 URL、测试用 Fernet key，以及页面需要的本地存储配置。启动前核对当前 shell 未继承生产数据库连接或其他生产环境变量。

```bash
.venv/bin/python -m uvicorn tts_erp_v2.app:app --env-file .env.local --host 127.0.0.1 --port 9877
# 从另一个终端检查本地实例
curl --fail --silent --show-error http://127.0.0.1:9877/healthz
```

自动化用例仍通过 `scripts/test_isolated.sh` 运行；手动验证的应用连接与隔离运行器每次创建的库属于不同生命周期。用完关闭本地进程。

## 3. 测试基准

- 正式门禁：`bash scripts/test_baseline.sh --scope auto --base "$target_sha"`，在集成锁下对已提交的 prospective merge **跑一次**；`target_sha` 是其第一父（精确同步的 master）。用 `--plan` 可先查看选择计划。
- 结果只有成功和失败：成功 = 相对目标基线零新增失败；失败 = 出现新增失败。失败时只对最小失败集重跑一次来定位，修好后再算完成；禁止反复全量重跑。
- master 基线是 master 的属性，提交在 `docs/testing/baseline-fast.txt`，lane 不重新测量。基线过期时只能从**干净 master worktree** 用 `bash scripts/test_baseline.sh --update` 重新生成；lane 禁止为了让自己通过而重生成基线。
- 查看基线：`bash scripts/test_baseline.sh --show`。分支未集成交付时，对其已提交 HEAD 跑对应 baseline，并说明集成待定。

## 4. 测试后清理

隔离运行器正常结束会自己销毁临时库，只有发现遗留 `tts_erp_test_*` 库时才需要手动清理：

1. 只删自己 lane 创建的库（库名含 branch/session/timestamp/pid）；禁止按前缀批量删除（`LIKE 'tts_erp_test_%'` 会误删其他 lane 正在使用的库）。
2. 批量清理前确认没有活动隔离运行：`pgrep -f "pytest -q"` 和 `pgrep -f test_baseline` 都为空。
3. 禁止删除模板族：`tts_erp_test_template` 及所有 `*_template_*`（`template_ads_ack`、`template_price_data` 等是其他 lane 的基线）。
4. 逐条执行 `DROP DATABASE`，不要用 `psql -f`（整个脚本包在单事务里，`DROP DATABASE` 在事务内被拒，整批静默失败）。

手动验证的本地进程用完关闭。

## 5. 常见问题

- **模块双实例导致 patch 静默失效**：同一文件经不同导入路径加载成两个对象，patch 可能打在消费者未使用的那个实例上。先核对 `sys.modules` 身份；共享支持逻辑放进明确模块，避免跨测试目录导入裸名 `conftest`。
- **页面渲染者变更**：旧 DOM 断言可能只报等待超时。切换前用 `git grep -n "<old-element-id>" -- tests/ frontend/src/` 找出依赖旧标记的测试；按当前组件的可访问名称与就绪状态更新相关组件测试和显式 e2e smoke。
- **删 import 后名字残留**：`grep` 仍找得到名字、模块仍能导入，只有真正调用时才炸。删 import/常量/类后跑 `python scripts/check_undefined_names.py tts_erp_v2`（生产树必须为零）；测试树的既有记录见 `docs/testing/undefined-names-baseline.txt`，名字移动或新增即红。
- **`--scope auto` 空计划返回 0 但不跑测试**：文档类变更或 `head == base` 时会打印 `no application tests selected` 并退出 0。要看 master 真实状态用 `--scope fast`；信任 auto 结论前先看 `--plan`。
