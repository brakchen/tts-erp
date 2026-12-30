# 开发环境与验收

[CI](../../.github/workflows/ci.yml) · [选测规则](../../scripts/_test_selection.py) · [测试域](../../pyproject.toml) · [排障](common-bugs.md)

## 2.1 前端视觉验收

[视觉工作流](../../.github/workflows/visual.yml)的 [Playwright 巡检](../../scripts/visual/check.py)使用固定响应。复核附件中各视口的截断、触控和对齐。涉及真实授权、写操作或在线数据时需要独立证据。

## 5. 本地测试环境（可选）

Linux 或 WSL 在 Linux 原生文件系统下执行，避免 Windows 挂载盘无法提供运行凭据要求的权限。可先用 Windows 的 `pwsh scripts/envsetup/check-local-test-env.ps1` 判断可用性。无本地环境时查看目标提交的 CI。

本地 PostgreSQL 18 还需 `postgresql-18-pgvector`；CI 使用与生产一致的 `pgvector/pgvector:0.8.7-pg18-trixie`。

```bash
bash scripts/envsetup/check-local-test-env.sh
# 缺少依赖时预览安装计划
bash scripts/envsetup/install-local-test-env.sh --dry-run
```

## 6. 本地启动与手动验证

### 6.1 隔离测试

体检通过后，按需预览选测或运行单项。模板陈旧时核实目标再加 `--refresh-template`。模板与临时库仅供[隔离运行器](../../scripts/test_isolated.sh)使用。运行器固定 `PGTZ=UTC`，使时区相关断言与 CI 一致，不受宿主机时区影响。

```bash
export PG_DOCKER=''
bash scripts/test_baseline.sh --scope auto --base origin/master --plan
bash scripts/test_isolated.sh fast tests/accounts/test_passwords.py
```

### 6.2 跑回环实例（页面与接口手动验证）

仅在独立开发库使用未跟踪的 `.env`。回环 HTTP 设置 `TTS_ERP_SESSION_SECURE=0`，需要长会话时可设 `TTS_ERP_SESSION_TTL=604800`。首次建号的密码从标准输入传入，勿写入命令、文件或日志。

```bash
python -m tts_erp_v2.accounts.cli create-user devadmin --name 本地调试 --role admin --password-stdin
bash scripts/build_frontend.sh
.venv/bin/python -m uvicorn tts_erp_v2.app:app --host 127.0.0.1 --port 9877
```

[回环登录](http://127.0.0.1:9877/v2/auth/login)只适用于上述实例。
