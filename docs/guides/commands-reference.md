# 开发与排查命令

命令从仓库根目录执行。Linux 或 WSL 需使用 Linux 原生文件系统及宿主机 PostgreSQL。完整前提和失败处理见[测试指南](agent-testing.md)。

## 1. 环境与选测

```bash
bash scripts/envsetup/check-local-test-env.sh
# 需要安装时先预览
bash scripts/envsetup/install-local-test-env.sh --dry-run
```

Windows 先在 PowerShell 执行 `pwsh scripts/envsetup/check-local-test-env.ps1`。没有 WSL 时按[环境指南](agent-testing.md#5-本地测试环境可选)走 CI。

体检通过后，在 Linux 或 WSL 内获取目标版本并预览选测。`--plan` 仅列出计划。

```bash
export PG_DOCKER=''
git fetch origin master
target_sha="$(git rev-parse origin/master)"
bash scripts/test_baseline.sh --scope auto --base "$target_sha" --plan
bash scripts/test_baseline.sh --scope auto --base "$target_sha"
```

需要定向复现时选择一条。基线脚本最终通过 `test_isolated.sh` 创建独立临时库。

```bash
export PG_DOCKER=''
bash scripts/test_isolated.sh fast tests/api/test_auth_login.py::test_login_page_renders_username_password_form
bash scripts/test_isolated.sh api tests/api/test_frontend_pages.py
bash scripts/test_isolated.sh frontend
```

测试选择器、隔离器或全局收集改动使用 `bash scripts/test_baseline.sh --scope fast --base "$target_sha"`。不要通过重写已提交的基线来消除失败。

## 2. 模板与数据

默认模板来源为 `alembic/base_schema.sql` 和本地迁移链。只有修改 schema、迁移或体检提示模板过期时，才在已核对测试连接的环境中运行以下命令。沿用上一节的 `target_sha`。

```bash
PG_DOCKER='' bash scripts/test_baseline.sh --scope auto --base "$target_sha" --refresh-template
```

测试入口为每轮创建独立的 `tts_erp_test_*` 库。准备数据使用测试夹具和 `TEST_` 前缀。生产数据、用户凭据及生产库连接均不属于测试准备步骤。DDL 快照维护见[结构索引](../schema/README.md)。

## 3. 本地页面与接口

构建和回环实例见[启动指南](agent-testing.md#62-跑回环实例页面与接口手动验证)。开发应用使用 `.env`，测试配置使用 `.env.test`。启动前核对实际数据库和监听地址。

```bash
curl -fsS http://127.0.0.1:9877/healthz
curl -fsS http://127.0.0.1:9877/endpoints
```

本地可视化检查见[浏览器巡检](browser-ui-layout-audit.md)。显式端到端测试只在准备好的环境运行 `PG_DOCKER='' bash scripts/test_isolated.sh e2e`。外部已运行的服务不会自动改用测试克隆库。

## 4. 发布与日志

合并 master 的正式发布由部署工作流触发。旧版本的手动升级、导入和回退命令不作为日常步骤。需要应急处理时按[部署与回退](../ops/tts-erp.md#发布与回退)核对版本与授权。生产应用机上的只读检查如下。

```bash
systemctl status tts-erp.service tts-erp-sync.service
journalctl -u tts-erp-sync.service -n 50 --no-pager
```

任务状态、批次与业务尝试分开检查，见[中断批次核查](../ops/tts-erp.md#中断批次核查与恢复)。签名调试只在隔离环境使用测试数据，日志不得包含密钥、令牌或 Cookie。
