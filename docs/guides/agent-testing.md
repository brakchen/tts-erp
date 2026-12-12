# Agent 测试指南

本文定义编码 agent 的测试口径。正式质量门禁是 GitHub Actions 的 CI；交付结论以 CI 结果为准。

## 1. 门禁

- 正式门禁是 PR CI 的 `lint`、`frontend`、`backend` 三个 job，其中 `backend` 执行基线门禁。只有 CI 结果能作为交付的最终测试结论。
- 需要判断失败归属时，只重跑最小失败集一次。
- 不得对 `tts_erp`、`tts_erp_prod` 或任何生产形态库名运行测试，也不得用共享生产数据验证测试。
- 本地测试环境是可选的：判定与安装见 §5；Windows 无 WSL、macOS 等主机直接跳过本地测试，用 CI。

## 2. 按改动选择覆盖

- 纯前端组件、样式和页面结构:由 CI 的 `frontend` job 执行类型检查和前端构建,Vitest 组件测试由 `backend` job 的 frontend 阶段经隔离 wrapper 执行;需要人工确认的布局在浏览器中检查目标页面。
- 后端 API、任务、迁移或权限改动：由 CI 的 `backend` job 执行对应基线。
- 文档类改动：核对链接、路径和 Markdown 内容即可，通常不运行应用测试。
- `tests/e2e/` 改动只在其获批环境中运行受影响的 smoke，不把浏览器 smoke 当成常规开工前置。
- 新增测试时跟随现有测试目录、命名和数据规则；测试数据统一加 `TEST_` 前缀。

## 3. 结果判断与失败处理

- 结果只有成功和失败：成功表示没有引入新的稳定失败；失败时先定位直接原因，再修代码或修正测试前提。
- 区分实现错误、测试断言过时、环境不可用和既有基线失败；不要通过删除断言、扩大跳过范围或降低超时掩盖失败。
- 不把“构建成功”“页面能打开”当成完整验收；涉及真实数据、权限、交互或布局时，检查对应的真实状态。
- CI 未覆盖的部分必须在交付说明中明确列出，不能写成已通过。

## 4. 常见约束

- 页面渲染者变更前先搜索依赖旧 DOM 标记的测试，按当前组件的可访问名称与就绪状态更新断言。
- 前端业务计算仍遵守根目录 `AGENTS.md` 的 Frontend calculation boundary；测试只验证服务端结果和展示，不在前端补造权威值。
- 已知常见失败和维护注意事项见 `docs/guides/common-bugs.md`。

## 5. 本地测试环境（可选）

正式门禁仍是 PR CI。本地环境只是推 PR 前自己先跑一遍隔离测试的加速手段，判定按主机走：

| 主机 | 本地测试 | 入口 |
| --- | --- | --- |
| Linux | 支持 | `bash scripts/envsetup/check-local-test-env.sh` |
| Windows + 已装 WSL | 支持（在 WSL 内跑） | `pwsh scripts/envsetup/check-local-test-env.ps1` |
| Windows 没装 WSL | 不支持，跳过 | 推送分支开 PR，用 CI |
| 其它系统（macOS 等） | 不支持，跳过 | 推送分支开 PR，用 CI |

体检退出码：`0` = LOCAL_READY；`1` = LOCAL_NOT_READY（先跑安装脚本）；`10` = SKIP_USE_CI；`2` = 用法错误。
安装脚本缺什么装什么、幂等，支持 `--dry-run`：

```bash
# Linux / WSL 内
bash scripts/envsetup/install-local-test-env.sh --dry-run
bash scripts/envsetup/install-local-test-env.sh
bash scripts/envsetup/install-local-test-env.sh --reset-pg-password   # 仅在确实要把已有集群的 postgres 口令改成本机测试口令时用

# Windows 主机（没有 WSL 时默认跳过本地测试；显式 -InstallWsl 才会装 WSL，需要管理员且可能重启）
pwsh scripts/envsetup/install-local-test-env.ps1 -DryRun
pwsh scripts/envsetup/install-local-test-env.ps1
```

硬性前提：

- 仓库必须在 Linux 原生文件系统。WSL 下不要用 `/mnt/<盘>`：隔离入口要求运行凭证目录和文件是 0600 且属主是当前用户，而 Windows 盘在 WSL 下 `chmod` 不生效（实测恒为 777）。
- 本地统一用宿主机 PostgreSQL 18，并以 `PG_DOCKER=''` 运行隔离入口；不要依赖名为 `postgres` 的容器。
- 仍然只用 `scripts/test_isolated.sh` 这一个入口，不设 `TTS_ERP_TEST_OFF=1`，不连生产形态库，不手动跑迁移。
- 模板库由 `scripts/test_isolated.sh --refresh-template` 从 `alembic/base_schema.sql` + 迁移链重建，不需要生产连接串。

实测踩到的三件事：

- **用 root 跑**（WSL 里 sudo 要密码时可以用 `wsl -u root`）：第 1-2 步（系统包、集群与角色）用 root 完成，第 3-7 步（uv/venv、Node、`.env.test`、前端依赖、模板库与冒烟、收尾体检）由脚本以仓库属主身份重新执行自己。root 阶段还会为本进程临时加 `git safe.directory`（不写全局 git 配置）。这样 `.venv` 不会指向 `/root` 下的解释器，`/tmp` 里的锁也属于普通用户。
- **已有集群不改口令**：脚本只在本机新装 PostgreSQL 时设置 `postgres` 的本机测试口令；已有集群先尝试用该口令登录，失败就打印命令并退出，不擅自改口令。确实要改时显式加 `--reset-pg-password`。
- **`.env.test` 不是本机连接串时不做模板刷新**：`--refresh-template` 会对目标服务器 `dropdb`/`createdb tts_erp_test_template`，所以现有 `.env.test`（或环境变量 `TTS_ERP_DB_URL_TEST`）指向别处时，脚本跳过模板刷新与冒烟并提示，不动任何数据库。
- **PostgreSQL 刚启动还在崩溃恢复**时 `psql` 会报 `the database system is starting up`。体检与安装脚本都内置最多 6 次、间隔 5 秒的重试；安装脚本还会把「服务未就绪」和「口令不对」分开报，重试完仍连不上才判失败。
- **WSL 发行版在没有会话时会退出**：下一条命令会重新启动发行版，PostgreSQL 每次启动都要做一次崩溃恢复。长时间跑测试时保持一个 WSL 会话开着更省事。
- **WSL 网络**：DNS 常先返回 IPv6 而本机没有 IPv6 通路（`postgresql.org` 直连超时），安装脚本会自动改用 IPv4 重试。要更快可以让 WSL 走宿主代理：网关地址用 `ip route | awk '/default/{print $3}'` 取，宿主代理端口按本机实际配置填。

## 6. 本地启动与手动验证

### 6.1 跑隔离测试

体检通过后（Linux 或 WSL 内）：

```bash
PG_DOCKER='' bash scripts/test_isolated.sh fast
PG_DOCKER='' bash scripts/test_isolated.sh fast tests/accounts/test_passwords.py
PG_DOCKER='' bash scripts/test_baseline.sh --scope auto --base "$target_sha"
```

`--refresh-template` 只在 schema/迁移改动、或体检提示模板陈旧时加。

### 6.2 跑回环实例（页面与接口手动验证）

- 服务入口是 `tts_erp_v2.app:app`，默认监听 `127.0.0.1:9877`。
- 前端资源先构建：`bash scripts/build_frontend.sh`（内部是 `npm run typecheck` + `npm run build` + 打包到 `/static`）。
- 启动：`.venv/bin/python -m uvicorn tts_erp_v2.app:app --host 127.0.0.1 --port 9877`。
- 实例从 `.env` 读配置。`.env` 是 gitignored 的运维文件；没有它时不要拿生产连接串凑合，改用隔离测试或 CI 验证。
- `tests/e2e/` 需要运行中的服务，基址默认 `http://127.0.0.1:9877`，可用 `TTS_ERP_E2E_BASE` 覆盖；`bash scripts/test_isolated.sh e2e` 仍走隔离入口。
