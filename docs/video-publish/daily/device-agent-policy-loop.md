# T25 配置联调记录

2026-12-15 在 feature/astra，基于 4cdbde1d。使用独立 PostgreSQL 测试库、应用内 ASGI 路由和两个独立 Linux Go 测试进程。所有身份为随机测试身份。未使用生产服务、真实配对码或真实设备。

在 tools/device_bridge 用 GOOS=linux GOARCH=amd64 go test -c -o /tmp/loop.test ./internal/agent 生成测试进程。在 Linux 仓库根目录执行下列命令。跨系统复制时需保留可执行权限。

~~~sh
ASTRA_LOOP_BIN=/tmp/loop.test PG_DOCKER= bash scripts/test_isolated.sh --template-db tts_erp_test_template_astra5 fast tests/device_agents tests/publishing_daily/test_device_presence.py tests/publishing_daily/test_device_control.py tests/publishing_daily/test_device_bindings.py tests/api/test_device_agent_boundary.py tests/api/test_device_policy.py tests/api/test_runtime_config.py tests/api/test_middleware.py tests/access/test_policy.py tests/access/test_route_page_coverage.py
~~~

实际运行的二进制路径为 ~/astra-be37/loop.test，95 项通过，test_policy_loop 实际执行 1.16 秒。结束后删除隔离库。未设置 ASTRA_LOOP_BIN 时 pytest 跳过跨语言测试。

| 操作 | A 实际上报间隔 | A 已应用版本 | B 独立模板 |
|---|---|---|---|
| 初次发布 | 30 秒 | 1 | v1，20 秒 |
| 仅保存 15 秒草稿 | 30 秒 | 1 | — |
| 发布草稿 | 15 秒 | 2 | v1，20 秒 |
| 重发旧值为新版，A 断网 | 15 秒，远控关闭 | 2 | — |
| A 恢复 | 30 秒 | 3 | — |
| 归档 A 的模板 | 30 秒，远控关闭 | 3 | v1，20 秒 |

每步在 60 秒模拟窗口内比较实际 Reporter.Send 调用间隔，检查配置缓存、待回执队列及数据库 applied_version、last_result 和 last_ack_at。发布走运行配置仓储 publish，归档直接设置测试记录 retired_at。Go 使用本地 TLS 测试服务，转发配置请求和回执至 Python TestClient，后者附加测试凭证并进入服务鉴权。测试时钟、ADB 和心跳发送端为模拟，未覆盖公网、部署网关、真实系统时钟或断电。
