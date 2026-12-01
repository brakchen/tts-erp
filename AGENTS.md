# AGENTS.md — tts-erp

> Repository-wide instructions for coding agents. Read this file before changing anything.
> Detailed procedures live in `docs/`; this file keeps only rules that apply to most tasks.

## 1. Instruction scope and precedence

1. Explicit user instructions override repository instructions.
2. Rules in a more specific instruction file override this root file for that subtree.
3. Safety rules in this file always apply unless the user explicitly authorizes a documented exception.
4. If two repository instructions conflict, stop and ask instead of choosing the less restrictive rule.
5. Before working on a specialized area, read the matching document in §9.

## 2. Project overview

- Stack: Python 3.13+, FastAPI/uvicorn, SQLAlchemy 2, psycopg3, PostgreSQL, APScheduler, MinIO, Fernet, systemd.
- Purpose: ingest TikTok Shop and Miaoshou data into a local analytics database, expose read-oriented APIs, and run scheduled synchronization.
- Main code: `tts_erp_v2/`.
- Tests: `tests/`.
- Operational scripts: `scripts/`.
- Architecture and active contracts: `docs/`.
- Sole live task/lane registry for non-Codex sessions: tower-do (`tower_do`, `tower_do_talk`, `tower_do_status`; see §8).
- Stable lane lifecycle and board record format: `docs/guides/agent-git-workflow.md`. `docs/handoff/ACTIVE.md` is only a relocation notice; do not maintain live rows there.

- **207 是生产应用机**，运行 ERP API、Sync Worker 和 Nginx。**HP desk 承载生产 PostgreSQL 和 MinIO**。服务路径、公开入口、发布和回退见 [部署手册](docs/ops/tts-erp.md)。
- 自动化验证与手动页面验证的环境要求见 §9.2。

## 3. Non-negotiable safety boundaries

- Never execute `DELETE`, `TRUNCATE`, `DROP`, or irreversible `UPDATE` against production data without the documented guard and explicit human authorization.
- Never run `alembic upgrade` against production; production migration and restart are human-operated.
- Do not add an HTTP, CLI, migration, or job path that destroys source-of-truth facts (settlement, order, refund, ad, or config rows) without the shared guard from `tts_erp_v2.api.deps`.
- Recomputing a derived snapshot the same job owns (for example `analytics.spu_deterioration_alerts`, whose rows are rebuilt from source facts on the next run) is not a destructive path and does not take that guard; adding a release switch to it reintroduces the mismatch. If a new write path is unclear, ask before adding it.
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
- `tts-request-intercept` was extracted from `chrome-plugins` (2026-10-10) with `git subtree split`, so its 13 prior commits are preserved as real history rather than one squashed initial commit. It is the only plugin that talks to `/v2/intercept`.
- **The §3 production-safety rules do not apply inside `plugins/`.** Those extensions run in the user's browser, hold shop sessions, and have no database session. Do not run migrations, `alembic upgrade`, the isolated test runner, or any destructive SQL against that subtree.
- `plugins/` has its own TypeScript/WXT toolchain (`vitest`, `wxt`) and its own `.gitignore`. Run `bash scripts/test_isolated.sh ...` only from the repository root, against `tests/`.
- Python tooling is explicitly scoped away from it: `pyproject.toml` `[tool.ruff] exclude`, `pyrightconfig.json` `exclude`. pytest's `testpaths` and setuptools' package `include` are already explicit lists, so they never collect it. If you add a tool that scans the whole tree, exclude `plugins/` too.
- **Never `git add` inside `plugins/`** — changes there belong to the plugin repositories, not to this lane. Commit a submodule pointer change only when a plugin's pinned commit is intentionally advanced.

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

Read [`docs/guides/frontend-development.md`](docs/guides/frontend-development.md) before frontend work. It records the user-approved standard: free/open-source HeroUI first; one shared navigation/Header/Footer/application shell; page-specific content may be customized; minimal styling instead of deep component overrides. The React/TypeScript/Vite rollout is in [`docs/plans/frontend-progressive-migration.md`](docs/plans/frontend-progressive-migration.md); P0–P6 are implemented and merged. See the [deployment runbook](docs/ops/tts-erp.md) for observed production versions.

## 5. Canonical commands

| Task | Command |
| --- | --- |
| DoD validation (select once from the synchronized target SHA) | `bash scripts/test_baseline.sh --scope auto --base "$target_sha"` |
| Full regression for test infrastructure changes | `bash scripts/test_baseline.sh --scope fast --base "$target_sha"` |
| Show / refresh the committed master baseline | `bash scripts/test_baseline.sh --show` · `--update` (master only) |
| Undefined-name gate (AST; production tree must be zero) | `python scripts/check_undefined_names.py tts_erp_v2` |
| Fast test suite (isolated DB) | `bash scripts/test_isolated.sh fast` |
| One test domain (isolated DB) | `bash scripts/test_isolated.sh <domain>` |
| Unit layer (isolated DB) | `bash scripts/test_isolated.sh unit` |
| Refresh isolated test template | `bash scripts/test_isolated.sh --refresh-template fast` |
| 测试前置依赖体检 / 安装 | `bash scripts/envsetup/install-test-deps.sh --check` / `sudo bash scripts/envsetup/install-test-deps.sh` |
| 新 worktree 测试环境准备 | `bash scripts/envsetup/prepare-worktree.sh` |
| 生产 API 发布或回退（人工） | `bash scripts/prod_deploy.sh <sha>` |
| 生产 Sync Worker 发布或回退（人工） | `bash scripts/prod_sync_deploy.sh <sha>` · `--rollback <installed-sha>` |
| 生产服务与版本检查 | [部署手册](docs/ops/tts-erp.md#运行状态与日志) |

- 常用测试命令见上表；执行规则统一维护在 `docs/guides/agent-testing.md`（§9.2 只保留概述）。
- Run `bash scripts/envsetup/prepare-worktree.sh --scope auto --base "$target_sha"` for a committed worktree; use `--scope backend` for browser-free backend-only preparation or `--scope fast` for full validation. It reuses `.venv` and `.env.test` and installs private frontend dependencies only when selected; `--check`/`--dry-run` do not modify the environment.
- Full command reference: `docs/guides/commands-reference.md`.

### 5.1 Reuse-first implementation policy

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

## 6. Code conventions

- Use `from __future__ import annotations` and type hints in Python modules.
- Use SQLAlchemy 2 `select()`/`Session` patterns.
- Never run synchronous psycopg/database work inside an async handler.
- Prefix test data with `TEST_`.
- Put one-off scripts under `scripts/` with a descriptive `oneoff_`, `probe_`, `smoke_`, or `dump_` prefix.
- Put environment-preparation and installation scripts under `scripts/envsetup/` (e.g. `scripts/envsetup/install.sh`, `scripts/envsetup/install-test-deps.sh`). These are idempotent, safe to re-run, and support `--dry-run` / `--check`. Do not mix them with one-off data scripts (`scripts/oneoff_*`) or with deployment docs (`docs/ops/*.md`).
- Use internal primary keys such as `shop_pk` and `spu_pk` for API filters; do not assume `shop_id` is accepted.
- Keep naming conventional by layer: JSON/TypeScript camelCase, Python/SQL snake_case, HTTP headers lowercase-with-hyphens.
- Do not restate formatter, linter, or type-checker rules here; follow the configured tools.

## 7. Worktree, review, and completion rules

- Every task starts in a dedicated branch/worktree created from current `origin/master`. Do not develop task code in the main master worktree; use it only for short registry updates, or use a clean temporary coordination worktree when foreign WIP is present.
- Before the first task edit, non-Codex sessions must register a lane record in the canonical board's `lane-registry` thread with the real Pi session UUID, board identity, branch/worktree and explicit file ownership. Read back the record and check all current lanes and child reservations; no ACTIVE edit or registry-only Git commit is required. Codex sessions may omit this board registration and its read-back; all other worktree, ownership, validation, commit, and push requirements still apply.
- Track task decomposition, dependencies and progress on ordinary board tasks. Lane phases and file ownership live in the board lane records, not a second Markdown registry.
- `draft`/`active`/`blocked` lanes reserve their declared files unless explicitly released. A `ready` branch is immutable and may be integrated by any session; session identity never blocks merge or cleanup.
- Ready lanes merge in `readyAt` order by default. Before entering `ready`, merge current `origin/master`, resolve conflicts, run relevant narrow checks, commit and push; record full lane HEAD, synchronized master SHA and evidence. The sole formal baseline gate runs on the prospective merge under the integration lock, not again on the branch. If master advances, resynchronize and repeat checks affected by that integration, then build a fresh prospective merge. Imported legacy ready claims require revalidation; task `completed` is not lane `ready`.
- Serialize final master merge, post-merge validation, push and board closure with `/tmp/tts-erp-master-merge.lock`. Build the prospective master commit in a clean temporary integration worktree, merge with `--no-ff`, validate that exact commit, then push without force. Close the lane on the board after successful push; no registry cleanup commit.
- Do not modify or stash another lane's work. For shared hotspots, keep one writer and exchange a patch or create an explicit successor lane instead of waiting for the original session to return.
- Keep each writable worktree owned by one writer unless separate worktrees are used.
- Commit and push the task branch before merge or before pausing for user input. If the network is unavailable, commit locally and report that push remains pending.
- Commit messages use `feat/fix/chore/docs/style/merge` plus a concise Chinese description.
- In a worktree, never use `git add -A`, `git add .`, or `-A`-style wildcards for staging. They sweep in the worktree's `.venv` symlink, `.env*`, and other gitignored-but-not-protected local files, and the resulting commit will silently wipe a teammate's real venv on merge checkout. Always stage with explicit file paths (e.g. `git add tts_erp_v2/.../spu-roi.js tests/...`). If you used `-A`, run `git status` before `git commit` and unstage anything that is not your own change.

### 7.1 pi-lens 抑制注释的正确写法

`pi-lens-ignore` 必须写在被标记行的 **紧邻上一行**（`docs/dispositions.md`），
**行尾注释无效**；而且规则 id 必须**精确**，`— 原因` 后缀会让匹配失败：

```python
# ✅ 正确
# pi-lens-ignore: python-sql-injection
conn.execute(text("..."))
```

```python
# ❌ 无效（行尾）
conn.execute(text("..."))  # pi-lens-ignore: python-sql-injection
# ❌ 无效（带原因后缀，规则 id 匹配不上）
# pi-lens-ignore: python-sql-injection — bound params
conn.execute(text("..."))
```

仓库里历史遗留的抑制注释大多是行尾写法，因此从未生效。新写的请按上面的正确形式。

另：pi-lens 自带的 ruff 配置（`config/ruff/core.toml`，`select` 含 `I`）与仓库
`pyproject.toml` 不一致时，以 **能同时通过两者的写法** 为准；若两边都报而重排无法
同时满足，先用 `.venv/bin/ruff check --config <pi-lens 自带 core.toml> <file>` 核实
是否为误报。

Definition of done:

1. Run the narrowest relevant test command.
2. Run the formal baseline gate once on the committed prospective merge, under the integration lock: `bash scripts/test_baseline.sh --scope auto --base "$target_sha"`, where `target_sha` is its first parent and exact synchronized master. Branch preparation uses relevant narrow checks, not a duplicate full baseline. Add a named `--scenario` for an affected page/API contract (`page-assets` or `account-page`); live e2e smoke remains an explicit, separately prepared check. Changes to selection, baseline driving, isolation, reporting or global collection require `--scope fast --base "$target_sha"` on that prospective merge. If a branch is delivered without integration, run the corresponding baseline on its committed HEAD and report integration pending. The committed target baseline must only be regenerated from clean master.
3. The default requirement is zero failures. If master has an explicitly recorded stable baseline, the change must introduce zero new stable failures; isolate and rerun only the individual failing tests once to distinguish flakes.
4. A lane needs **one** suite execution in the normal case. If the tool reports new failures, rerun the smallest failing selection — never the whole suite — to classify them. Repeated full-suite runs are what previously pushed worker sessions past their wall-clock cap.
4. Update contracts and operational documentation affected by the change.
5. Confirm no secrets, production data, unrelated WIP, or staged foreign files are included.
6. Confirm the lane was synchronized with the master revision it integrated, then confirm the worktree and master are clean and the required branch/master pushes succeeded.
7. For non-Codex sessions, reconcile tower-do: post evidence and actual `changedFiles` in a task-thread message, complete verified work tasks, close the integrated lane record, leave honest blockers, and reply to relevant messages. Codex sessions may omit these board updates. `changedFiles` is not a native tool argument.

Detailed lifecycle, environment setup, conflict handling, and cleanup: `docs/guides/agent-git-workflow.md`.

## 8. 多会话 / 多 agent 协调（tower-do）

本仓库已安装 Pi 扩展 `tower-do`。主仓协调会话共享同一实时板，其他 worktree 会话和子 agent 通过主仓 coordinator/parent 协调，记录任务、归属、依赖、留言和 findings。复杂开发任务默认优先在板上拆解；只要涉及多会话或多 agent 并行，就必须用板协调，避免撞文件、重复劳动和交接丢失。

**Codex 例外：** 使用 Codex（包括 Codex 桌面端和 Codex Work）执行任务时，可以跳过 tower-do 的任务登记、lane-registry 登记、看板读取/认领/状态更新和完成回写。其他 Git worktree、文件归属、验证、安全和交付要求仍然适用；若实际需要多会话或多 agent 协作，仍须明确协调文件所有权与交接。

**board 是唯一实时状态源，不再维护 `ACTIVE.md` 登记表。** 普通任务负责拆解与进度，常驻 `lane-registry` 任务的消息线程负责文件归属、branch/worktree 和 ready 队列。记录格式与完整生命周期见 `docs/guides/agent-git-workflow.md`。

当前扩展按 checkout 路径分板，不会自动合并 worktree/插件仓的 board。协调会话必须从 `/home/schan/tts-erp` 使用主仓 board，代码/Git 命令显式指定各 worktree 路径。开工先核对 `tower_do_status` 的 board 路径；不同 board 的会话须由主仓 coordinator/parent 登记和转达，不能自行另起归属。board 不可用时停止依赖协调的写入，不回退到 Markdown。

### 8.1 三个工具

- `tower_do_status`：查看任务、owner、依赖、留言、board 路径和当前 revision；开工、交接、结束前都要读。`taskKey=lane-registry` 定位登记索引，完整 lane 消息须按工作流从日志只读投影，不能依赖默认消息窗口。
- `tower_do`：按 key upsert，只列新增或变化的任务；认领用 `owner` + `in_progress`，阻塞用 `blocked` + `blockedBy`，验证后才 `completed`。每次带最新 `baseRevision`；不支持 `scope`、`changedFiles` 或 lane 状态字段。
- `tower_do_talk`：发送任务证据、范围外 findings 和 lane 完整 JSON 记录；lane 记录使用 `taskKey=lane-registry`、`subject=lane:<laneId>`、前驱消息 ID。`inbox` 会确认已读，纯查看优先用 status。当前工具无独立 finding API，发现用普通任务/消息跟踪。

### 8.2 开工前先拆解

- 对非 Codex 会话，三步以上的开发任务应先上板拆解，再改文件。一个任务应对应一次可独立提交、验证或交接的结果；不要把整个大特性塞进一个模糊任务。
- `key` 使用稳定、简短的小写标识；`subject` 写祈使句；`description` 只写耐久任务陈述，临时日志和证据放留言或 finding。
- 在 lane JSON 的 `scope` 和 `reservations` 中声明文件/glob、排除项、child 实际 UUID 与释放条件；这不是原生 task 参数。并行写域尽量不相交，同一文件同一时刻只允许一个 writer；发现冲突先联系 owner，扩展不会替你自动锁文件。
- 有顺序关系的任务用 `dependsOn`；依赖未完成时不得把后继任务置为 `in_progress` 或 `completed`。等待外部动作或非任务标识时，用 `blocked` + `blockedBy` 明确写出等待对象。
- 大特性优先拆成可并行的设计、后端、前端、测试、文档等子任务。用户允许委派且 scope 独立时，尽量交给不同 agent / 会话并行执行；需要串行的部分用 `dependsOn`，不要靠口头约定。

### 8.3 认领、写板与完成纪律

- 非 Codex 会话开始工作前先读 `tower_do_status`，然后把 `owner` 与 `status: in_progress` 在同一次写入中设置；不要修改其他 owner 的任务，应用 `tower_do_talk` 联系对方。Codex 会话可跳过这些看板操作。
- 每次 `tower_do` 写入都要携带最近一次读取或写入返回的 `baseRevision`。遇到 stale 拒绝时重新读板、合并同伴更新后再提交。
- `tower_do` 是 upsert，不是整板替换：只列变化的 key，省略的任务和字段保持原值；删除须显式 `remove`。先读 board，stale 时重读再合并提交，不得重放整板覆盖同伴。lane 消息则是带前驱 ID 的完整记录，短 read/check/send/read-back 用 `/tmp/tts-erp-lane-registry.lock` 串行；分叉先停下协调，不能简单取最后一条。
- owner 保护适用于任务所有字段。owner 自身在该任务上连续 6 小时无活动时，才可按工具契约接管未完成任务：第一次写入只改 `owner`，第二次再更新内容或状态。
- 任务只有在实现和验证都完成后才能标记 `completed`；先在线程消息附证据和实际改动的仓库相对路径 `changedFiles`，再更新状态。失败、未验证或部分完成保持 `in_progress` 或诚实 `blocked`。
- 非 Codex 会话离开、暂停或最终回复前再次读板并对账：自己的任务都有明确状态，相关留言已回复，认领的 finding 已完成、拒绝或附原因延期。Codex 会话可跳过看板对账。

### 8.4 多 agent 并行与交接

- 每个可写 worktree 只安排一个 writer；写域以主仓 board 的 lane 记录为准。child 写入前将其 reservation 登记到 parent lane；其他 board 的 child 由 parent relay。任务闲置接管不等于 lane 文件/WIP 自动释放。§7 的测试、提交、推送和合并护栏不变。
- 把 `tower_do_status` 返回的 board 文件路径交给参与任务的子 agent，作为共享的 file-as-state；替子 agent 记账时使用其真实 id 作为 `as`。
- agent 完成子任务后回写证据消息（含 `changedFiles`）和验证后的任务状态，父会话再汇总依赖、运行整体验证并释放 reservation。不要只在聊天里说完成。
- 发现范围外问题时建普通任务或消息通知 owner，不顺手改他人的 lane；关闭或延期写明原因，不调用并不存在的 finding 生命周期 API。

## 9. Required context by task

按任务类型先读对应文档；§3 的红线在任何场景下都生效。

### 9.1 后端开发

规则本体：安全红线见 §3，领域不变量（凭证、签名、HTTP 语义、认证与时间）见 §4，代码规范见 §6。下表只列"动什么先读什么"：

| 主题 | Read first |
| --- | --- |
| 架构、目录结构、进程托管 | `docs/architecture/architecture-overview.md`；`docs/architecture/process-architecture.md` |
| 破坏性操作、迁移、生产、鉴权、凭证 | `docs/guides/agent-safety.md` |
| dumps 端点与 HTTP envelope | `docs/api/dumps-data-contract.md` |
| 对外 API、角色、分页、schema | `docs/api/external-api.md` |
| TikTok 签名 | `docs/reference/tiktok-hmac-signing.md` |
| 妙手集成 | `docs/reference/miaoshou-platform.md` |

### 9.2 测试

测试的完整规则（隔离机制、命令与范围选择、失败分类、测试数据与证据要求）都维护在 [`docs/guides/agent-testing.md`](docs/guides/agent-testing.md)；已知常见失败见 `docs/guides/common-bugs.md`。本节只保留概述：

- 唯一入口是 `bash scripts/test_isolated.sh ...`：每次从 `tts_erp_test_template` 克隆临时库、注入 `TTS_ERP_DB_URL_TEST`、跑完销毁；不存在直接运行器或共享库回退，前置失败先修环境而不是换运行器。
- 不得对 `tts_erp`、`tts_erp_prod` 或任何生产形态库名运行测试；迁移验证同样只走 isolated 运行器对模板及其临时克隆。
- DoD 顺序见 §7：先跑最窄相关测试，正式 baseline gate 只在集成锁下对 prospective merge 跑一次；默认零失败，新失败只重跑最小失败集做分类。

### 9.3 前端开发

| When touching | Read first |
| --- | --- |
| ERP frontend components, navigation/layout, styling, or migration (not `plugins/`) | `docs/guides/frontend-development.md`; migration design: `docs/plans/frontend-progressive-migration.md` (P0–P6 implemented and merged) |

### 9.4 协作

| When touching | Read first |
| --- | --- |
| Worktrees, handoff, merge, push, conflict handling | `docs/guides/agent-git-workflow.md` |
| 多会话 / 多 agent 协调 | §8（tower-do） |

注：§8 的 tower-do 协调依赖 tower-do 工具支持（skill / MCP / plugin）。当前环境若没有任何 tower-do 接入，可忽略该协调规则。

### 9.5 特定产品

| When touching | Read first |
| --- | --- |
| SPU profit-deterioration product, design, implementation, or tests | `docs/spu-profit-deterioration/01-product-proposal.md`, then the matching numbered document in that directory |

`docs/archive/` is historical reference only. Do not restore or execute archived code.
