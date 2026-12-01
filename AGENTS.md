# AGENTS.md — tts-erp

> Repository-wide instructions for coding agents. Read this file before changing anything.
> Detailed procedures live in `docs/`; this file keeps only rules that apply to most tasks.

## 1. Instruction scope and precedence

1. Explicit user instructions override repository instructions.
2. Rules in a more specific instruction file override this root file for that subtree.
3. Safety rules in this file always apply unless the user explicitly authorizes a documented exception.
4. If two repository instructions conflict, stop and ask instead of choosing the less restrictive rule.
5. Before working on a specialized area, read the matching document in §7.

## 2. Project overview

- Stack: Python 3.13+, FastAPI/uvicorn, SQLAlchemy 2, psycopg3, PostgreSQL 18, APScheduler, MinIO, Fernet, systemd.
- Purpose: ingest TikTok Shop and Miaoshou data into a local analytics database, expose read-oriented APIs, and run scheduled synchronization.
- Main code: `tts_erp_v2/`.
- Tests: `tests/`.
- Operational scripts: `scripts/`.
- Architecture and active contracts: `docs/`.

- **生产应用机**(`85.189.59.112`,SSH 别名 `tts-erp-prod`)运行 ERP API、Sync Worker 和 Nginx。**生产 PostgreSQL 是云实例**(`47.104.129.50:5432`,凭据见生产机 `/opt/tts-erp/.env`);MinIO 仍由 HP desk 承载。服务路径、发布和回退见 [部署手册](docs/ops/tts-erp.md)。

## 3. Non-negotiable safety boundaries

- Never execute `DELETE`, `TRUNCATE`, `DROP`, or irreversible `UPDATE` against production data without the documented guard and explicit human authorization.
- Never run `alembic upgrade` against production; production migration and restart are human-operated.
- Do not add an HTTP, CLI, migration, or job path that destroys source-of-truth facts (settlement, order, refund, ad, or config rows) without the shared guard from `tts_erp_v2.api.deps`.
- Credentials must go through `tts_erp_v2.proxy.token_service`; never query legacy `oauth_tokens` or decrypt `integration.credentials` directly.
- Do not reintroduce v1 `public.*` business tables or remove `public.fn_touch_updated_at()`.
- Do not add store-writing TikTok endpoints. This repository is a read-oriented analytics system.
  The authorized `publishing/daily` exception is the scoped daily video task ledger and pull-executor API (`/v2/daily-video`), including existing-video product links. It does not authorize general shop/order/product/refund writes. Manual Artemis confirmation and retry contracts remain separate. See `docs/video-publish/daily/architecture.md` before changing either workflow's device admission.
- Do not change middleware registration order in `tts_erp_v2/app.py`.
- Never use repository-wide destructive Git commands such as `git reset --hard`, `git checkout -- .`, or `git clean -f`.

### `plugins/` boundary (external data-collector submodules)

- `plugins/` holds the **external Chrome-extension data collectors** that feed this service's plugin intake endpoints. Each is its own **git submodule** with an independent remote, history, and release cadence:
  | path | remote |
  | --- | --- |
  | `plugins/ads-data-sync` | `git@github.com:brakchen/ads-data-sync.git` |
  | `plugins/order-data-sync` | `git@github.com:brakchen/order-data-sync.git` |
  | `plugins/miaoshou-order-capture` | `git@github.com:brakchen/miaoshou-order-capture.git` |
  | `plugins/monitor` | `git@github.com:brakchen/ads-monitor.git` |
  | `plugins/tts-request-intercept` | `git@github.com:brakchen/tts-request-intercept.git` |
  | `plugins/supplier_tag` | `git@github.com:brakchen/supplier_tag.git` (private) |
  | `plugins/buy-assistant` | `https://github.com/brakchen/buy-assistant.git` |
  | `plugins/alibaba-collector` | `https://github.com/brakchen/alibaba-collector.git` |

  They are submodules of this repo directly — not of a `chrome-plugins` superproject.
- **The §3 production-safety rules do not apply inside `plugins/`.** Those extensions run in the user's browser, hold shop sessions, and have no database session. Do not run migrations, `alembic upgrade`, the isolated test runner, or any destructive SQL against that subtree.
- `plugins/` has its own TypeScript/WXT toolchain (`vitest`, `wxt`) and its own `.gitignore`. Run `bash scripts/test_isolated.sh ...` only from the repository root, against `tests/`.
- Python tooling is explicitly scoped away from it: `pyproject.toml` `[tool.ruff] exclude`, `pyrightconfig.json` `exclude`. pytest's `testpaths` and setuptools' package `include` are already explicit lists, so they never collect it. If you add a tool that scans the whole tree, exclude `plugins/` too.
- **Never `git add` inside `plugins/`** — changes there belong to the plugin repositories. Commit a submodule pointer change only when a plugin's pinned commit is intentionally advanced.

Read `docs/guides/agent-safety.md` before any database, credential, migration, destructive, authentication, or production-adjacent change.

## 4. Domain invariants

### Credentials

```python
from tts_erp_v2.proxy.token_service import load_credentials

cred = load_credentials(session, provider="tiktok", external_account_id=shop_id)
```

### TikTok signing

- Signing implementation: `tts_erp_v2/proxy/tts_shop/signing.py`.
- `shop_cipher` stays in the query string.
- Sort signing keys alphabetically.
- Sign the raw `json.dumps(..., ensure_ascii=False)` body; never URL-encode the body.
- Read `docs/reference/tiktok-hmac-signing.md` before changing signing code.

### HTTP success semantics

- `2xx` means parsing and contracted persistence/processing completed successfully.
- Null response bodies, parser failures, and missing required response structures must not return `200`.
- HTTP status is the success/failure signal; do not restore `rowsWritten`, `logId`, or `data.status` as parallel status channels.
- Wire JSON/TypeScript uses `requestId`; Python and database code use `request_id`; headers use `x-request-id`.
- Read `docs/api/dumps-data-contract.md` before changing dumps endpoints or response envelopes.

### Authentication and time

- Production auth mode is `enforce`; roles are `readonly < readwrite < admin`.
- Store timestamps as aware UTC using `datetime.now(UTC)`, never `datetime.utcnow()`.
- Reporting dates are grouped by the shop's local timezone, not the UTC calendar day. Bridge nook currently uses Vietnam time (UTC+7).

### Frontend calculation boundary — IMPORTANT

Frontend code may perform **presentation-only simple calculations** from values already returned for display, including:

- choosing an up/down/flat arrow;
- calculating a displayed absolute difference;
- calculating a displayed percentage difference with explicit null/zero/negative-denominator handling;
- formatting, rounding, grouping, and other view-only transformations.

These results are non-authoritative display values. Name or document them as `display*` / “展示值” when they could be confused with a server decision field. They must not determine eligibility, severity, state, threshold matches, sample gates, persisted values, audit facts, business totals, or server query scope.

Complex or business-significant calculations belong on the backend, including ROI, net profit, currency or financial formulas, cross-row aggregation and deduplication, threshold evaluation, alert classification, and any percentage used for a business decision. Prefer Python `Decimal` / database `numeric` so precision and rounding policy have one owner. JavaScript `Number` uses binary floating-point; reproducing exact financial precision in every browser consumer adds cost and creates competing calculation paths.

The purpose of this boundary is not “the frontend may never calculate”. It is to keep one authoritative backend calculation exit while allowing inexpensive UI derivations. If a calculation affects a business result, is reused by multiple consumers, requires exact precision, or is hard to classify, implement and test it on the backend and let the frontend render the result.

### Frontend engineering and component reuse

Read [`docs/guides/frontend-development.md`](docs/guides/frontend-development.md) before frontend work. It records the user-approved standard: free/open-source HeroUI first; one shared navigation/Header/Footer/application shell; page-specific content may be customized; minimal styling instead of deep component overrides. The React/TypeScript/Vite rollout is in [`docs/plans/frontend-progressive-migration.md`](docs/plans/frontend-progressive-migration.md).

## 5. CI/CD(GitHub Actions)

流水线定义在 `.github/workflows/`,是本仓库质量与发布的**唯一门禁入口**:

- **`ci.yml`**(`pull_request` + `push: master`):
  - `lint`:ruff、`scripts/check_undefined_names.py tts_erp_v2`(生产树必须为零)、gitleaks 密钥扫描(配置 `.gitleaks.toml`)。
  - `frontend`:`npm ci` → `tsc --noEmit` → Vitest → `scripts/build_frontend.sh`。
  - `backend`:postgres:18 service 容器 + `scripts/test_baseline.sh` 基线门禁。PR 跑 `--scope auto --base origin/master`,master 跑 `--scope fast --base HEAD`。`backend-plan` 作业决定分片:master 全量或选择命中 `backend_all`(schema/核心基建变更)时拆 3 个并行分片(`backend (0..2)`,按 `sha256(nodeid) % 3` 确定性分配,frontend 用例固定在 0 号分片),小范围 PR 保持单作业。本地/单作业不设 `TTS_ERP_TEST_SHARD`,行为不变。
- **`deploy.yml`**(`workflow_run: ci 绿灯` + `workflow_dispatch`):master CI 通过后**自动发布生产,无审批门**;任一服务健康校验失败自动回滚到之前记录的部署版本;也可手动触发部署/回滚到任意 SHA。部署历史通过 GitHub Environment `production` 记录。
- 数据库迁移**永远是人工操作**,不在任何流水线内;部署脚本检测到新迁移只警告。

部署需要的仓库 secrets:`PROD_SSH_KEY`(生产机专用部署私钥)、`PROD_KNOWN_HOSTS`;可选 vars:`PROD_HOST`。详见 `deploy.yml` 注释与 [部署手册](docs/ops/tts-erp.md)。

分支保护建议:master 要求 `lint` / `frontend` / `backend` 全部 check 通过才能合并(分片后 backend 显示为 `backend (0)` 等矩阵 check,建议用规则集按名称模式 `backend` 匹配,或要求全部三个分片)。

## 6. Development workflow

1. 从当前 `origin/master` 建任务分支,推送后开 PR 到 `master`。
2. PR 的完成定义(Definition of done):
   - 本地自验跑最窄相关的测试(见 §6.1 命令表;跑不动或不完整时以 CI 为准,正式门禁是 CI,不是本地全量);
   - CI 三个 job 全绿(`backend` 即正式基线门禁,不允许引入新的稳定失败);
   - 受影响的契约与运维文档已同步更新;
   - 确认没有混入密钥、生产数据、无关 WIP 或他人文件。
3. 合并到 master 即触发自动部署;需要回到旧版本时,用 `deploy.yml` 手动触发并填入旧 SHA(或 re-run 历史成功部署)。
4. 禁止使用仓库级破坏性 Git 命令(§3);stage 一律用显式文件路径,不用 `git add -A` / `git add .`。
5. Commit message 使用 `feat/fix/chore/docs/style/merge` 前缀加简洁中文描述。

### 6.1 本地验证命令

| Task | Command |
| --- | --- |
| 快速测试套件(隔离临时库) | `bash scripts/test_isolated.sh fast` |
| 单元层 | `bash scripts/test_isolated.sh unit` |
| 单个域 | `bash scripts/test_isolated.sh <domain>` |
| 基线门禁(与 CI backend 一致) | `bash scripts/test_baseline.sh --scope auto --base origin/master` |
| 刷新测试模板库(默认离线基线) | `bash scripts/test_isolated.sh --refresh-template fast` |
| 从生产 schema 刷新模板(需生产可达) | `bash scripts/test_isolated.sh --refresh-template --from-prod fast` |
| 重新生成离线基线 schema(运维) | `bash scripts/envsetup/dump-base-schema.sh` |
| 未定义名检查 | `python scripts/check_undefined_names.py tts_erp_v2` |
| 测试前置依赖体检 / 安装 | `bash scripts/envsetup/install-test-deps.sh --check` / `sudo bash scripts/envsetup/install-test-deps.sh` |
| 新 worktree 测试环境准备 | `bash scripts/envsetup/prepare-worktree.sh` |
| 紧急手动生产发布(绕开流水线) | `bash scripts/prod_deploy.sh <sha>` / `bash scripts/prod_sync_deploy.sh <sha>` |

- 测试模板库默认由 `alembic/base_schema.sql`(提交的离线基线)+ 迁移链构建,**不再需要生产库可达**;迁移链基缺失(`0001_init_nine_schemas` 不在仓库中)由该文件承载。
- 完整命令参考:`docs/guides/commands-reference.md`;测试规则细节:`docs/guides/agent-testing.md`。

### 6.2 Reuse-first implementation policy

Before implementing non-trivial functionality, agents must first search for a maintained existing solution:

1. Search this repository for an existing equivalent.
2. Search official documentation, GitHub, and the relevant package ecosystem:
   - Python: PyPI
   - JavaScript/TypeScript: npm
3. Prefer, in order:
   - existing project code;
   - official SDKs and maintained libraries;
   - small, auditable adaptations of a proven upstream implementation;
   - a new in-house implementation only when no suitable reusable solution exists.

When a suitable library, SDK, or upstream implementation satisfies the request, adopt it directly without requesting human confirmation. Before adoption, verify compatibility with this repository, licence, maintenance status, security posture, and dependency footprint. Pin or constrain dependency versions appropriately. Record the upstream URL, package version or commit, and licence in relevant code comments or technical documentation.

Do not reimplement functionality that a suitable maintained dependency already provides. Do not add a dependency or copy upstream code for trivial logic where a small local implementation is clearer and safer.

## 7. Required context by task

按任务类型先读对应文档;§3 的红线在任何场景下都生效。

### 7.1 后端开发

规则本体:安全红线见 §3,领域不变量见 §4,代码规范见 §8。下表只列"动什么先读什么":

| 主题 | Read first |
| --- | --- |
| 架构、目录结构、进程托管 | `docs/architecture/architecture-overview.md`;`docs/architecture/process-architecture.md` |
| 破坏性操作、迁移、生产、鉴权、凭证 | `docs/guides/agent-safety.md` |
| dumps 端点与 HTTP envelope | `docs/api/dumps-data-contract.md` |
| 对外 API、角色、分页、schema | `docs/api/external-api.md` |
| TikTok 签名 | `docs/reference/tiktok-hmac-signing.md` |
| 妙手集成 | `docs/reference/miaoshou-platform.md` |

### 7.2 测试

测试的完整规则(隔离机制、命令与范围选择、失败分类、测试数据要求)维护在 [`docs/guides/agent-testing.md`](docs/guides/agent-testing.md);已知常见失败见 `docs/guides/common-bugs.md`。要点:

- 唯一入口是 `bash scripts/test_isolated.sh ...`:每次从 `tts_erp_test_template` 克隆临时库、注入 `TTS_ERP_DB_URL_TEST`、跑完销毁;不存在直接运行器或共享库回退。
- 不得对 `tts_erp`、`tts_erp_prod` 或任何生产形态库名运行测试。
- 模板库来源默认是仓库内的 `alembic/base_schema.sql`;只有显式 `--from-prod` 才走生产导入。

### 7.3 前端开发

| When touching | Read first |
| --- | --- |
| ERP frontend components, navigation/layout, styling, or migration (not `plugins/`) | `docs/guides/frontend-development.md`; migration design: `docs/plans/frontend-progressive-migration.md` |

### 7.4 特定产品

| When touching | Read first |
| --- | --- |
| SPU profit-deterioration product, design, implementation, or tests | `docs/spu-profit-deterioration/01-product-proposal.md`, then the matching numbered document in that directory |

`docs/archive/` is historical reference only. Do not restore or execute archived code.

## 8. Code conventions

- Use `from __future__ import annotations` and type hints in Python modules.
- Use SQLAlchemy 2 `select()`/`Session` patterns.
- Never run synchronous psycopg/database work inside an async handler.
- Prefix test data with `TEST_`.
- Put one-off scripts under `scripts/` with a descriptive `oneoff_`, `probe_`, `smoke_`, or `dump_` prefix.
- Put environment-preparation and installation scripts under `scripts/envsetup/` (e.g. `scripts/envsetup/install.sh`, `scripts/envsetup/install-test-deps.sh`). These are idempotent, safe to re-run, and support `--dry-run` / `--check`. Do not mix them with one-off data scripts (`scripts/oneoff_*`) or with deployment docs (`docs/ops/*.md`).
- Use internal primary keys such as `shop_pk` and `spu_pk` for API filters; do not assume `shop_id` is accepted.
- Keep naming conventional by layer: JSON/TypeScript camelCase, Python/SQL snake_case, HTTP headers lowercase-with-hyphens.
- Do not restate formatter, linter, or type-checker rules here; follow the configured tools.
