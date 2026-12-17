# AGENTS.md — tts-erp

> Repository-wide instructions for coding agents. Read this file before changing anything.
> Detailed procedures live in `docs/`; this file keeps only rules that apply to most tasks.

## 1. Instruction scope and precedence

1. Explicit user instructions override repository instructions.
2. Rules in a more specific instruction file override this root file for that subtree.
3. Safety rules in §3 always apply unless the user explicitly authorizes a documented exception.
4. If two repository instructions conflict, stop and ask instead of choosing the less restrictive rule.
5. Before working on a specialized area, read the matching document in §7.

## 2. Repository and production environment

- Purpose: ingest TikTok Shop and Miaoshou data into PostgreSQL, expose read-oriented APIs, and run scheduled synchronization.
- **生产应用机**（域名 `chen.daqiangplatform.com`，SSH 别名 `tts-erp-prod`）运行 ERP API、Sync Worker 和 Nginx。**生产 PostgreSQL 是云实例**（凭据见生产机 `/opt/tts-erp/.env`；直连数据库需登录 API 服务器后在服务器上操作）；**MinIO 也在该云主机**，浏览器经生产机 `/minio/` 代理访问。服务路径、发布和回退见 [部署手册](docs/ops/tts-erp.md)。

## 3. Non-negotiable safety boundaries

- Never execute `DELETE`, `TRUNCATE`, `DROP`, or irreversible `UPDATE` against production data without the documented guard and explicit human authorization.
- Never run `alembic upgrade` against production manually; pending migrations are applied automatically by the deploy pipeline (see §5).
- Do not add an HTTP, CLI, migration, or job path that destroys source-of-truth facts (settlement, order, refund, ad, or config rows) without the shared guard from `tts_erp_v2.api.deps`.
- Credentials must go through `tts_erp_v2.proxy.token_service`; never query legacy `oauth_tokens` or decrypt `integration.credentials` directly.
- Do not reintroduce v1 `public.*` business tables or remove `public.fn_touch_updated_at()`.
- Do not add store-writing TikTok endpoints. This repository is a read-oriented analytics system. The authorized `publishing/daily` exception is the scoped daily video task ledger and pull-executor API (`/v2/daily-video`), including existing-video product links; it does not authorize general shop/order/product/refund writes. See `docs/video-publish/daily/architecture.md` before changing the daily workflow's device admission.
- Do not change middleware registration order in `tts_erp_v2/app.py`.
- Never use repository-wide destructive Git commands such as `git reset --hard`, `git checkout -- .`, or `git clean -f`.

### Submodule boundaries (`plugins/`, `uiautomator2/`)

- `plugins/` holds the external Chrome-extension data collectors that feed this service's plugin intake endpoints; `uiautomator2/tk-auto-post-video` drives real Android phones to publish TikTok videos. Each is its own git submodule with an independent remote, history and release cadence; the remotes are listed in `.gitmodules`.
- The §3 production-safety rules do not apply inside these subtrees: they hold shop sessions or devices, not a database session. Never run migrations, `alembic upgrade`, ERP repository test scripts, or destructive SQL against them.
- This repository's Python tooling already excludes both (`pyproject.toml` `[tool.ruff] exclude`, `pyrightconfig.json`, pytest `testpaths`, setuptools `include`). If you add a tool that scans the whole tree, exclude them too.
- **Never `git add` inside them.** Commit a submodule pointer change only when a pinned commit is intentionally advanced.

Read `docs/guides/agent-safety.md` before any database, credential, migration, destructive, authentication, or production-adjacent change.

## 4. Domain invariants

### Credentials

One exit only: `load_credentials(session, provider="tiktok", external_account_id=shop_id)` in `tts_erp_v2/proxy/token_service.py`.

### TikTok signing

- Implementation: `tts_erp_v2/proxy/tts_shop/signing.py`; the canonical string is pinned by `tests/proxy/test_tts_signing.py`.
- `shop_cipher` stays in the query string; sort signing keys alphabetically; sign the raw `json.dumps(..., ensure_ascii=False)` body and never URL-encode it.
- Read `docs/reference/tiktok-hmac-signing.md` before changing signing code.

### HTTP success semantics

- `2xx` means parsing and contracted persistence/processing completed successfully. Null response bodies, parser failures, and missing required response structures must not return `200`.
- HTTP status is the success/failure signal; do not restore `rowsWritten`, `logId`, or `data.status` as parallel status channels.
- Wire JSON/TypeScript uses `requestId`; Python and database code use `request_id`; headers use `x-request-id`.
- Read `docs/api/dumps-data-contract.md` before changing dumps endpoints or response envelopes.

### Authentication and time

- Production auth mode is `enforce`; roles are `readonly < readwrite < admin`.
- Store timestamps as aware UTC (`datetime.now(UTC)`); CI enforces this with ruff `DTZ`.
- SPU ROI and the shared profitability engine (single/cross-shop windows, daily aggregates and forecasts) use the fixed Vietnam calendar `Asia/Ho_Chi_Minh` (UTC+7), regardless of shop region. Persist timestamps as UTC; other reporting domains retain their own documented calendars.

### Frontend calculation boundary — IMPORTANT

Frontend code may perform **presentation-only** calculations from values already returned for display: choosing an up/down/flat arrow, a displayed absolute difference, a displayed percentage difference with explicit null/zero/negative-denominator handling, and formatting, rounding or grouping. Name such values `display*` / “展示值” when they could be confused with a server decision field.

They must not determine eligibility, severity, state, threshold matches, sample gates, persisted values, audit facts, business totals, or server query scope. ROI, net profit, currency and financial formulas, cross-row aggregation and deduplication, threshold evaluation and alert classification belong on the backend, preferably in Python `Decimal` / database `numeric` so precision and rounding policy have one owner. If a calculation affects a business result, is reused by several consumers, needs exact precision, or is hard to classify, implement and test it on the backend and let the frontend render the result.

### Frontend engineering and component reuse

Read [`docs/guides/frontend-development.md`](docs/guides/frontend-development.md) before frontend work: free/open-source HeroUI first, one shared navigation/Header/Footer/application shell, page-specific content may be customized, minimal styling instead of deep component overrides. Use `frontend/src/app/` and `frontend/src/pages/` for the current React implementation.

- 采集状态、覆盖率、缺失数量、数据时间和汇总范围等事实文案，必须先核对当前 API 处理器、响应契约和本次响应字段，只渲染后端提供的事实。禁止凭字段名、历史文档、示例数据或猜测补写「未采集」「无数据」「已完整」等状态；同页已有相反事实时不得保留冲突文案。改为 Toast、抽屉或弹窗不改变事实来源。
- 正文只保留完成当前任务所需的短文案，避免重复展示公式、时间范围和操作说明。非关键状态提示复用共享 Toast，不为同一结果叠加多个提示。

### 核实现行行为

- 页面以 `accounts/pages.py` 的 `navigation_pages`、`accounts/route_pages.py`、`access/_policy.py` 和实际挂载的路由为准（均在 `tts_erp_v2/` 下）。兼容跳转、插件权限与历史授权记录不能直接计为菜单。
- 定时任务先看 `sync_worker/registry.py` 的 `JOBS` 和 `JobSpec.queued`。排队任务区分 `integration.sync_runs` 批次和 `integration.sync_jobs` 业务尝试。停用周期不会取消在途任务。禁止仅凭心跳超时重放批次。
- 先核对目标分支、迁移和运行开关，再引用会话或设计稿。文档区分主干实现和生产启用状态。页面退役时检查权限、API、任务与替代入口，将失效设计移入 `docs/archive/` 并修复引用。保留历史事实和迁移。
- 只有改动全部位于 `docs/` 才适用下述文档例外。根目录 `README.md` 和 `AGENTS.md` 按普通 PR 跟踪 CI。

## 5. CI/CD(GitHub Actions)

- 质量与发布的**唯一门禁入口**是 `.github/workflows/`；job 清单与步骤以 `ci.yml` 为准，本文件不复述。
- **纯 `docs/` 改动不触发 CI**：`ci.yml` 对 `pull_request` 与 `push` 都设了 `paths-ignore: docs/**`，一次提交/PR 的变更全部落在 `docs/` 下时流水线不运行，PR 可直接合并，也不会触发部署。已知取舍写在 `ci.yml` 顶部注释。
- **合并到 master 即自动发布生产，无审批门**：`deploy.yml` 在 master CI 绿灯后部署，任一服务健康校验失败自动回滚到之前记录的部署版本；也可手动触发部署/回滚到任意 SHA。
- 数据库迁移由部署流水线自动执行：正向部署（目标 commit 为当前部署的后代）且 `alembic/versions` 有变化时，`prod_deploy.sh` 在重启服务前跑 `alembic upgrade head`，失败即中止不重启；回滚部署不跑迁移也不做 downgrade。
- 前端 release 资源放在生产机代码树之外的 `/var/www/tts-erp-frontend/`（Nginx 直发，部署只增不删），详见 [部署手册](docs/ops/tts-erp.md)。
- 部署需要的仓库 secrets：`PROD_SSH_KEY`、`PROD_KNOWN_HOSTS`；可选 vars：`PROD_HOST`。详见 `deploy.yml` 注释与部署手册。

### 安卓设备助手自动更新发布（强制）

- Windows 安卓设备助手交付物发生变化时，执行开发的 agent 必须在合并 `master` 后继续完成[自动更新发布流程](docs/guides/device-agent-release.md)，无需用户另行催发。仅修改文档、测试、发布编排或无关 ERP 功能时不发助手版。用户明确指定暂不发布时遵从用户指令。
- 从本次合并提交自动递增补丁版本、签名打包、校验并上传，然后通过 ERP「设备绑定 → 客户机 → 软件更新」发布。发布前检查主干 CI，发布后核对在线主机实际版本、更新回执和设备状态，再清理工作树。只有合并、ERP 部署或安装包生成时，不能报助手已发布。
- 保留已注册主机身份和设置。不得用手动覆盖安装冒充自动升级。用户无需逐台配对或确认。遇到登录失效、签名失败、回退或设备离线，按流程报告具体阶段与恢复办法。

## 6. Development workflow

1. **Worktree-first（强制）**：agent 开始任何开发前，先从当前 `origin/master` 创建独立 worktree 并在其中切出任务分支，所有编辑、提交、测试都在 worktree 内完成后推送分支并开 PR 到 `master`；主仓（master checkout）永远保持在 `master`，禁止在主仓新建或切换分支、禁止直接在主仓写代码：
   ```bash
   git fetch origin
   git worktree add .worktrees/<slug> -b <prefix>/<slug> origin/master
   ```
   分支命名用 `fix/`、`feature/`、`redesign/`、`chore/`、`docs/` 前缀加 kebab-case 主题；PR 合并后清理对应 worktree（`git worktree remove .worktrees/<slug>`）与已合并分支。`.worktrees/` 已被 gitignore。多 agent 协作与完整生命周期见 [`docs/guides/agent-git-workflow.md`](docs/guides/agent-git-workflow.md)。
2. 完成定义：CI 对应 job 全绿（`backend` 是正式基线门禁，不允许引入新的稳定失败）；例外是变更全部落在 `docs/` 下时不触发 CI、可直接合并（见 §5）；受影响的契约与运维文档已同步更新；没有混入密钥、生产数据、无关 WIP 或他人文件。
3. 合并到 master 即触发自动部署；需要回到旧版本时，用 `deploy.yml` 手动触发并填入旧 SHA。
4. 禁止使用仓库级破坏性 Git 命令（§3）；stage 一律用显式文件路径，不用 `git add -A` / `git add .`。
5. Commit message 使用 `feat/fix/chore/docs/style/merge` 前缀加简洁中文描述。
6. 交付结论以 CI 结果为准；测试规则细节见 `docs/guides/agent-testing.md`。

### 6.2 Reuse-first implementation policy

实现非平凡功能前先找现成方案：先搜本仓库，再搜官方文档、GitHub 与对应包生态（Python 用 PyPI，JavaScript/TypeScript 用 npm）。优先级依次是仓库既有代码、官方 SDK 与维护中的库、对成熟上游实现的小幅可审计改造，确无合适方案时才自研。找到合适的库或 SDK 时直接采用，无需人工确认；采用前核对与本仓库的兼容性、许可证、维护状态、安全姿态与依赖体积，并固定或约束版本，把上游 URL、版本或 commit 与许可证记在代码注释或技术文档里。不要重复实现成熟依赖已提供的功能；琐碎逻辑不要为此新增依赖或照抄上游代码。

### 6.3 本地调试账号（回环实例页面调试）

手动验证页面时用固定本地账号 + 长会话，免反复登录；会话与登录机制见 `tts_erp_v2/middleware/session_auth.py`。只做一次：

1. 对本地测试库建固定账号（密码策略：≥6 位且同时含大写/小写字母和数字；密码只走 stdin，不进 shell 历史或文档）：

   ```bash
   python -m tts_erp_v2.accounts.cli create-user devadmin --name "本地调试" --role admin --password-stdin
   ```

2. 本地 `.env`（gitignored，禁止提交）加两行，再启动回环实例（启动方式见 `docs/guides/agent-testing.md` §6.2）：

   ```
   TTS_ERP_SESSION_SECURE=0    # 本地 http 必须，否则 cookie 不生效
   TTS_ERP_SESSION_TTL=604800  # 会话 7 天（默认 12h），免反复登录
   ```

3. 浏览器登录一次 `http://127.0.0.1:9877/v2/auth/login`；会话存本地库 `security.user_sessions`，跨实例重启有效。本地脚本若反复登录触发 429，调 `TTS_ERP_LOGIN_RATE_LIMIT`（默认 10 次/分钟）。

边界：建号只允许对本地/测试库执行，禁止对生产库或任何生产形态库名执行；该账号的密码不得写入代码、文档或密钥文件。纯接口调试不需要账号，用 `TTS_ERP_SERVICE_KEY` Bearer（约定见 `tests/e2e/conftest.py`）。

## 7. Required context by task

按任务类型先读对应文档；§3 的红线在任何场景下都生效。

| 主题 | Read first |
| --- | --- |
| 架构、目录结构、进程托管 | `docs/architecture/architecture-overview.md`;`docs/architecture/process-architecture.md` |
| 破坏性操作、迁移、生产、鉴权、凭证 | `docs/guides/agent-safety.md` |
| 安卓设备助手、Windows 客户端更新与发布 | `docs/guides/device-agent-release.md` |
| 测试与门禁 | `docs/guides/agent-testing.md`;已知常见失败见 `docs/guides/common-bugs.md` |
| dumps 端点与 HTTP envelope | `docs/api/dumps-data-contract.md` |
| 对外 API、角色、分页、schema | `docs/api/external-api.md`；端点清单（method/path/角色/参数/状态码/响应字段）见生成物 `docs/api/_generated/endpoints.md` |
| MCP 服务器、外部 MCP 客户端与通用只读表查询 | `docs/guides/mcp-server.md` |
| 同步批次、取消、中断与补跑 | `docs/architecture/process-architecture.md`、`docs/architecture/sync-transaction-boundaries.md`、`docs/ops/tts-erp.md` |
| 财务中心、结算来源与 V15 | `docs/api/external-api.md`、`docs/business/spu-profitability.md`、`docs/business/profit-forecast-audit.md` |
| 售后监控、广告采集、每日发布 | 按域看 `docs/ops/after-sales-v2.md`、`docs/ops/analytics-sync.md`、`docs/video-publish/daily/architecture.md` |
| TikTok 签名 | `docs/reference/tiktok-hmac-signing.md` |
| 妙手集成 | `docs/reference/miaoshou-platform.md` |
| ERP 前端组件、导航/布局、样式、迁移（不含 `plugins/`） | `docs/guides/frontend-development.md`;页面索引 `docs/guides/current-pages.md` |

测试红线：不得对 `tts_erp`、`tts_erp_prod` 或任何生产形态库名运行测试。本地测试环境可选：Linux 直接用，Windows 需已装 WSL（在 WSL 内跑），其它情况跳过本地测试用 CI；判定与安装用 `scripts/envsetup/{check,install}-local-test-env.{sh,ps1}`。

`docs/archive/` is historical reference only. Do not restore or execute archived code.

## 8. Code conventions

- Use `from __future__ import annotations` and type hints in Python modules（CI 的 ruff `FA` 规则强制）。
- Use SQLAlchemy 2 `select()`/`Session` patterns.
- Never run synchronous psycopg/database work inside an async handler.
- Prefix test data with `TEST_`.
- 新增的一次性脚本放 `scripts/` 并用 `oneoff_` / `probe_` / `smoke_` / `dump_` 前缀；已有的常驻脚本（`regen_schema.py`、`check_undefined_names.py`、`watchdog_sync.py` 等）不适用该前缀。
- 环境准备与安装脚本放 `scripts/envsetup/`，必须幂等、可重复执行，并支持 `--dry-run` / `--check`；不要与一次性数据脚本或部署文档混放。
- Use internal primary keys such as `shop_pk` and `spu_pk` for API filters; do not assume `shop_id` is accepted.
- Keep naming conventional by layer: JSON/TypeScript camelCase, Python/SQL snake_case, HTTP headers lowercase-with-hyphens.
- Do not restate formatter, linter, or type-checker rules here; follow the configured tools.
