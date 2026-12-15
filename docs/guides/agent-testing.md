# Agent 测试指南

本文定义编码 agent 的测试口径。正式质量门禁是 GitHub Actions 的 CI；交付结论以 CI 结果为准。

## 1. 门禁

- 以 [CI 工作流](../../.github/workflows/ci.yml)实际触发的检查为准。`backend_plan` 选测后分片运行后端基线，另有 lint、前端和设备桥接检查。[视觉工作流](../../.github/workflows/visual.yml)按 PR 路径单独触发。
- 需要判断失败归属时，只重跑最小失败集一次。
- 不得对 `tts_erp`、`tts_erp_prod` 或任何生产形态库名运行测试，也不得用共享生产数据验证测试。
- 本地测试环境是可选的：判定与安装见 §5；Windows 无 WSL、macOS 等主机直接跳过本地测试，用 CI。

## 2. 按改动选择覆盖

- 纯前端组件、样式和页面结构:由 CI 的 `frontend` job 执行类型检查和前端构建,Vitest 组件测试由 `backend` job 的 frontend 阶段经隔离 wrapper 执行;需要人工确认的布局在浏览器中检查目标页面。
- 后端 API、任务、迁移或权限改动：由 CI 的 `backend` job 执行对应基线。
- 仅改 `docs/**` 时主 CI 跳过，仍须核对相对链接、示例和引用。根目录 README、AGENTS 等会触发主 CI。`frontend/README.md` 也命中视觉工作流。
- `tests/e2e/` 改动只在其获批环境中运行受影响的 smoke，不把浏览器 smoke 当成常规开工前置。
- 新增测试时跟随现有测试目录、命名和数据规则；测试数据统一加 `TEST_` 前缀。

## 2.1 前端视觉验收

改动图表、表格、弹窗、响应式布局、共享导航或全局样式时，检查当前编译产物的手机、普通桌面和超宽屏效果。PR 的独立 [visual 工作流](../../.github/workflows/visual.yml) 在前端、巡检脚本或工作流本身变化时运行。试运行期间单独报告结果，不改变现有发布条件。未覆盖的页面和状态仍按[前端指南](frontend-development.md)逐项复核。

- [离线巡检](../../scripts/visual/check.py) 使用 Playwright + Chromium，固定时间、语言、时区和合成数据。390、1440、2560 三种宽度下检查全页溢出、查询按钮可点击性（试验点击，不提交请求）及下列内容。浏览器加载真实 Vite 构建和 HeroUI 表格，初始化信息与接口响应由测试提供，未知请求直接失败，无需登录、数据库或线上服务。
- BI 驾驶舱必须画出每日趋势与 ROI 两张图，检查绘图区内五条和四条线的颜色证据。SPU ROI 和广告日明细必须出现指定商品，检查表头与数据列的位置、横滚后的对齐及末列可达性。允许表格内部滚动。SPU 表还验证横滚时商品列保持固定、勾选与取消后导出数量同步。仅当基准提交仍渲染旧 Tabulator 时，SPU 两种实现间的像素差异生成差异图供人工复核，布局与交互断言仍须通过。基准和候选都是 HeroUI 后恢复像素门禁。加载占位或意外空态不算通过。
- 同一运行器分别构建 PR 基准提交和候选版本，用同一套样本比较图表与表格首尾区域。尺寸变化或亮度差超过 24 的像素占比超过 0.2% 时失败。查看 visual-chromium 附件中 base、candidate 的 full.png、局部图及失败时的 diff-*.png。全页图用于人工复核，检查文字截断、信息层级和图表可读性。预期设计变更也会产生差异，在 PR 中说明并复核，禁止自动覆盖基准或放宽阈值。
- 交付时列明页面、视口、数据状态和证据。浏览器缺失、跳过、未触发或构建失败均标明「视觉未验证」。离线样本不覆盖真实权限、接口、查询提交和线上数据。live smoke 仍遵守 §6.2。

本地复核可在独立环境安装工作流固定版本的 Playwright 与 Pillow，并执行 python -m playwright install chromium，确保有中文字体。以下入口仅用于不连接数据库的静态巡检。应用测试仍走 §5 隔离入口。

```bash
npm ci --prefix frontend
npm --prefix frontend run build
python scripts/visual/check.py --out frontend/.cache/visual/current
# 可选，BASE 指向另一个已构建的基准 checkout，两次使用相同环境和候选脚本
python scripts/visual/check.py --root "$BASE" --out frontend/.cache/visual/base
python scripts/visual/check.py --out frontend/.cache/visual/candidate --baseline frontend/.cache/visual/base
```

仅排查单一宽度可加 --width 390。安装了 Chrome 的机器可加 --chrome 本地诊断，不能跨浏览器复用基准。每次使用干净的输出目录。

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

- 仓库必须在 Linux 原生文件系统。WSL 下不要用 `/mnt/<盘>`：隔离入口要求运行凭证目录和文件是 0600 且属主是当前用户，而 Windows 盘在 WSL 下 `chmod` 不生效。
- 本地统一用宿主机 PostgreSQL 18，并以 `PG_DOCKER=''` 运行隔离入口；不要依赖名为 `postgres` 的容器。
- 仍然只用 `scripts/test_isolated.sh` 这一个入口，不设 `TTS_ERP_TEST_OFF=1`，不连生产形态库，不手动跑迁移。
- 模板库由 `scripts/test_isolated.sh --refresh-template` 从 `alembic/base_schema.sql` + 迁移链重建，不需要生产连接串。

脚本行为：

- **用 root 跑**（WSL 里 sudo 要密码时可以用 `wsl -u root`）：第 1-2 步（系统包、集群与角色）用 root 完成，第 3-7 步（uv/venv、Node、`.env.test`、前端依赖、模板库与冒烟、收尾体检）由脚本以仓库属主身份重新执行自己。root 阶段还会为本进程临时加 `git safe.directory`（不写全局 git 配置）。这样 `.venv` 不会指向 `/root` 下的解释器，`/tmp` 里的锁也属于普通用户。
- **已有集群不改口令**：脚本只在本机新装 PostgreSQL 时设置 `postgres` 的本机测试口令；已有集群先尝试用该口令登录，失败就打印命令并退出，不擅自改口令。确实要改时显式加 `--reset-pg-password`。
- **`.env.test` 不是本机连接串时不做模板刷新**：`--refresh-template` 会对目标服务器 `dropdb`/`createdb tts_erp_test_template`，所以现有 `.env.test`（或环境变量 `TTS_ERP_DB_URL_TEST`）指向别处时，脚本跳过模板刷新与冒烟并提示，不动任何数据库。
- **PostgreSQL 未就绪时重试**：体检与安装脚本对连接失败最多重试 6 次、间隔 5 秒；安装脚本把「服务未就绪」和「口令不对」分开报，重试完仍连不上才判失败。
- **下载失败改用 IPv4**：安装脚本在直连超时后自动改用 IPv4 重试。

## 6. 本地启动与手动验证

### 6.1 跑隔离测试

体检通过后（Linux 或 WSL 内）：

```bash
git fetch origin master
target_sha="$(git rev-parse origin/master)"
PG_DOCKER='' bash scripts/test_isolated.sh fast
PG_DOCKER='' bash scripts/test_isolated.sh fast tests/accounts/test_passwords.py
PG_DOCKER='' bash scripts/test_baseline.sh --scope auto --base "$target_sha"
```

`--refresh-template` 只在 schema/迁移改动、或体检提示模板陈旧时加。

### 6.2 跑回环实例（页面与接口手动验证）

- 服务入口是 `tts_erp_v2.app:app`，默认监听 `127.0.0.1:9877`。
- 前端资源先构建：`bash scripts/build_frontend.sh`（内部是 `npm run typecheck` + `npm run build` + 打包到 `/static`）。
- 启动：`.venv/bin/python -m uvicorn tts_erp_v2.app:app --host 127.0.0.1 --port 9877`。
- 实例从 `.env` 读配置。启动前确认指向独立开发库，勿使用测试模板、临时克隆或生产库。`.env` 是 gitignored 的运维文件；没有它时不要拿生产连接串凑合，改用隔离测试或 CI 验证。
- `tests/e2e/` 需要运行中的服务，基址默认 `http://127.0.0.1:9877`，可用 `TTS_ERP_E2E_BASE` 覆盖；`bash scripts/test_isolated.sh e2e` 仍走隔离入口。
