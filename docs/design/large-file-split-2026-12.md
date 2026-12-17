# 大文件无损拆分设计（>800 行）

日期：2026-12-18　范围：仓库内所有超过 800 行、且允许改动的源码与测试文件。

## 1. 背景与目标

仓库里有 68 个受控文件超过 800 行。目标是把这些文件拆成职责清晰、每个都不超过 800 行的模块，
并且**行为完全不变**：只移动代码，不改写逻辑。

## 2. 范围

### 纳入（46 个文件，17 个 PR）

| 类别 | 文件数 | 说明 |
| --- | --- | --- |
| 生产源码（Python） | 23 | `tts_erp_v2/`、`miaoshou/` |
| 生产源码（前端/静态） | 4 | `Workspace.tsx`、两个 `*.test.tsx`、`static/js/console.js` |
| 测试与支撑（Python） | 19 | `tests/` 下超过 800 行的测试与 support 模块 |

### 排除（22 个文件）——按仓库规则不能手改

| 文件 | 原因 |
| --- | --- |
| `alembic/base_schema.sql` | 由 `scripts/envsetup/dump-base-schema.sh` 从生产库生成 |
| `docs/schema/schema_tts_erp.sql` | 由 `scripts/regen_schema.py` 生成，禁止手改 |
| `docs/api/_generated/endpoints.md` | 由 `scripts/dump_api_contract.py` 生成 |
| `frontend/package-lock.json` | 锁文件 |
| `alembic/versions/20260829_init_nine_schemas.py` | 历史迁移，只能追加不能改 |
| `docs/archive/**`（13 个） | 历史归档，只读参考 |
| `CHANGELOG.md`、`docs/api/external-api.md`、`docs/plugins/monitor/01-api-captures.md`、`docs/reference/tiktok-seller-center-api-catalog.md`、`docs/api/dumps-data-contract.md` | 文档，不属于代码重构 |

### 例外：`tests/e2e/test_device_agent_real_e2e.py`（A 方案：只拆外围）

该文件 2292 行，其中 `test_real_device_agent_remote_control` 是单个 1598 行的真机验收函数：
按步骤顺序串起整条真实链路（ADB、scrcpy、证书、ASGI 服务、WebCodecs 探针、数据库断言），
局部变量与步骤断言互相交织；把它挪进子模块等于重写流程，超出「只移动代码、不改逻辑」的边界。

因此本文件按 A 方案处理：

- 门面 `tests/e2e/test_device_agent_real_e2e.py` 只保留该测试函数、必要的 import 与从子模块重导出的全部原名字，
  拆分后仍为 1678 行（>800 行）；
- 其余顶层语句全部搬到同目录 sibling 子模块：`_harness.py`（设备 / ADB / HTTP / 证书基建，341 行）与
  `_ui_flows.py`（浏览器与 ADB 页面流程 helper，357 行），均在 800 行内；
- 无损校验（语句恰好移动一次 + 门面名字完整）通过；该函数源码逐字未动。

理由：CI 不采集 `tests/e2e`（`scripts/_run_selected_tests.py` 带 `--ignore=tests/e2e`，`scripts/_test_selection.py`
对 `tests/e2e/` 路径直接要求独立环境验证），本文件没有任何自动化覆盖，唯一可依赖的保证是 AST 等价校验，
保留单体函数能把风险降到最低。

后续可选路径（不在本次范围）：该函数体量来自「一条真实链路、从头跑到尾」，要压到 800 行以内需要按步骤拆成
`_step_*.py`；前提是先在具备真机、ADB、WSL 前端产物的环境里跑过一次真实用例，确认每一步的输入输出可提取，
再配合 `scripts/test_isolated.sh e2e` 的收集与执行结果回归。

## 3. 设计原则

用 `improve-codebase-architecture` / `codebase-design` 的词汇：

- **seam（职责边界）优先于行数**：按「这个模块回答什么问题」切，不按行数平均切。
- **deep module**：门面只暴露接口，实现藏在子模块里；HTTP 适配层不得伸手进私有实现文件。
- **locality（局部性）**：一个概念的理解与修改尽量落在同一个文件里。
- **删除测试**：拆完之后如果删掉某个子模块，复杂度应当集中而不是搬家——否则说明切错了位置。

## 4. 无损迁移机制

拆分由一次性脚本 `oneoff_split_module.py`（不在仓库内）执行，保证：

1. **逐字移动**：每个顶层语句连同其上方注释与空行整块搬运，不重排、不改写。
2. **恰好一次**：每个非 import 顶层语句在新文件集合中恰好出现一次（AST 等价校验）。
3. **门面完整**：原模块路径（`__init__.py` 或原文件）重导出原模块绑定过的全部运行时名字，
   外部 `from X import Y` 与 `patch("X.Y")` 继续可用。
4. **只允许新增 import**：拆分后用 ruff 清掉子模块里未使用的 import，其余代码不动。
5. **门禁**：`ruff check --select F,E4,E7,E9,DTZ,FA`、`py_compile`、
   `scripts/check_undefined_names.py`、`scripts/check_repo_rules.py` 本地全绿；带库测试以 PR CI 为准。

工具还会拒绝两种会破坏无损性的拆分：子模块之间循环导入、模块级名字被 `global` 重绑定却跨模块引用。

## 5. 两种拆分模式

| 模式 | 用在哪 | 形态 | 为什么 |
| --- | --- | --- | --- |
| `package` | 生产模块 | `foo.py` → `foo/__init__.py` + `foo/_part.py` | 导入路径不变，私有实现藏在包内，符合既有 `spu_profitability/` 约定 |
| `sibling` | 测试与 support 模块 | 原文件路径保留为门面，同目录新增 `_part.py` | `scripts/_test_selection.py` 按精确路径引用测试且有存在性守卫，`tests/api`、`tests/analytics`、`tests/support` 又不是包，改成包会让 CI 少跑或变红；子模块名不以 `test_` 开头，pytest 不会重复收集，用例 node id 不变 |

## 6. PR 划分

按模块分批，每批一个 agent、一个 worktree、一个 PR，文件互不重叠：

1. `spu_profitability` 四个私有模块
2. `analytics` 核心（cockpit / bi_preagg / spu_roi / forecast_audit）
3. `api/v2` analytics + sync_status + config
4. `api/v2` media + runninghub + intercept
5. `jobs`（tiktok finance + miaoshou packages/purchase_price_clean）
6. `plugin/orders`（repository + parser）
7. `db/models/plugin` + `storage/raw_archive`
8. `publishing/daily/service` + `miaoshou/endpoints/tk_collect_box`
9. 前端三个文件
10. `static/js/console.js`
11-17. 测试与 support 模块（spu-roi、spu-price、api-a、api-b、cockpit、jobs、misc）

## 7. 验收标准

- 范围内每个文件拆分后都不超过 800 行（唯一例外：`tests/e2e/test_device_agent_real_e2e.py`，见 §2「例外：A 方案」一节——1598 行单体真机验收函数原样保留，只拆外围）。
- 无损校验（语句恰好移动一次 + 门面名字完整）通过。
- PR CI 全绿；合并后 master CI 与生产部署成功。
- 不引入新的门禁违规（白名单是存量登记，不新增条目）。

## 8. 风险与回退

- **合并即部署**：master 无分支保护，合并后 `deploy.yml` 自动发布生产。每个 PR 合并后都要确认 master CI 与部署结果；健康校验失败会自动回滚到上一个部署版本。
- **并行冲突**：各组文件互不重叠；共享文件（CI 配置、门禁白名单、测试选择器）一律不动，需要改动时上报由主控统一处理。
- **路由顺序**：FastAPI 路由模块按原语句顺序生成门面与子模块，保证 `scripts/dump_api_contract.py --check` 不变红。
- **回退**：任一 PR 出问题可直接关闭，不影响其它 PR；已合并的用 `deploy.yml` 手动回滚到旧 SHA。
