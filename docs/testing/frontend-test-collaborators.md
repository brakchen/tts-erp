# 受限前端协作者测试接点

本接点只属于 `tests/`。它用于在**本轮官方隔离 clone**内验证真实 API/鉴权/SQL，并将同步任务执行隔离为受控替身，同时启动一个受控 loopback 对象存储实例。不是生产接口、运行开关、真实发布成功证明，也不是新的数据库/provenance owner。

## 启用方式与唯一入口

```python
from tests.support.frontend_p2_binding import current_binding
from tests.support.frontend_p2_live import live_api_server

value, binding = current_binding()
with live_api_server(value, collaborators=True) as child:
    # 原 canary/readback、TEST account 与请求目标检查仍必须使用。
    ...
```

- 默认 `collaborators=False` 的命令、factory、原验证顺序和应用挂载保持不变。
- 参数只接受真正的 `bool`。`True` 仅选择固定 `remaining-console-v1`；不接受任意 factory、模块、回调、URL 或路径。
- 父环境中同名标志由 `child_environment` 清除，只有本次显式启动才能写入固定 profile。子进程拒绝空值/未知 profile。
- 唯一 uvicorn factory 仍是 `tests.support.frontend_p2_live:create_app`。原 run proof、父进程 PID/start、真实 Engine/Session、私有 attestation、HTTP nonce、持有的 Popen liveness、enforce/no-dotenv 校验不删除、不替换。安装后和替身真正激活后再次复用原 `validate_application`。
- `runner`、`conftest`、绑定/proof 格式、鉴权、会话、生产 middleware、业务 API 和数据库 schema 均不修改。任何生产形状、旧 proof 或错误绑定依然拒绝。

## 两类替身

| 协作者 | 行为 | 不代表什么 |
| --- | --- | --- |
| `admin.run_scheduled_job_once` | 只在子进程内记录 `(job_name, shop_id)`；原 API 的权限、CSRF、任务/店铺校验不变 | 不运行同步，不伪造成功/失败的业务事实，不证明真实作业完成 |
| 受控 loopback 对象存储实例（`ControlledObjectStore`） | 独立 loopback HTTP receiver、受控 PUT/OPTIONS、内存对象元数据/版本；只暴露在 `app.state.frontend_test_collaborators` 上 | 不访问 MinIO，不保存上传载荷，不证明真实对象存储/生产上传可用；手工视频发布下线后已无生产端点签发它的能力 URL，因此不再作为依赖覆盖注入 |

仅对上述协作者及其 TEST 配置作生命周期内替换。模块函数与环境值在结束时恢复；本接点不再注入任何 dependency override（手工视频发布的 `get_store` 覆盖已随该子系统下线删除）。不替换 `get_session`、DB getters、角色/认证、业务状态机或任务目录。

worker heartbeat、角色、任务等事实仍由调用方经原 checked Session 明确创建 TEST 夹具。本接点不自动插入“Worker 就绪”或其他业务事实。

## 生命周期与挂载

FastAPI/Starlette **不会自动运行被 Mount 的子应用 lifespan**。固定 profile 返回仅管理替身的 async context manager，由测试外层 Starlette 持有；不新增或启动原先没有执行的生产应用 startup/shutdown 事件。

来源：[FastAPI Lifespan / Sub Applications](https://fastapi.tiangolo.com/advanced/events/#sub-applications)。采用现有 Starlette/FastAPI、pytest `MonkeyPatch` 公有接口，未新增依赖。

## loopback 存储边界

- 只监听 `127.0.0.1` 随机端口，生命周期结束关闭；真实 API origin 与此上传 origin 分离。
- 只有本实例铸造的能力路径可 PUT；CORS 仅允许与 ASGI 实际监听地址一致、经该实例验证并登记的精确 loopback origin。伪造不同端口的 Host 不产生授权。
- 不允许 Cookie、Authorization、X-API-Key 或 ERP CSRF 头；不返回 `Access-Control-Allow-Credentials`。OPTIONS 仅允许 PUT/Content-Type。
- 仅接受声明长度且不超过 32 MiB 的 `video/mp4`。只有完整收到的内容才产生内存 size/opaque ETag/SHA-256 元数据；不保存原始字节。
- 不日志上传 URL、header 值、cookie 或 payload。无法处理的 Worker 下载明确拒绝；不会回退真实存储。remove 仅影响本实例内存对象并保留版本检查。
- 该接点不提供前端请求白名单或浏览器来源授权；调用方仍须核验请求目标，并先验证 owned child/canary。

## 验证范围

最窄命令（必须通过官方 wrapper）：

```bash
bash scripts/test_isolated.sh --template-db tts_erp_test_monitor_health_template fast \
  tests/scripts/test_frontend_test_collaborators.py \
  tests/scripts/test_frontend_p2_live_support.py
```

此私有模板仅在 owner 已确认存在且源码 migration head 为 0070 时 clone-only 使用；不得 refresh/stamp/drop，也不得套用 0069 源码。完整基线按既有环境入口选择同一模板，不修改 runner 或已提交 baseline：

```bash
TTS_ERP_TEST_TEMPLATE_DB=tts_erp_test_monitor_health_template bash scripts/test_baseline.sh
```

测试分层：

1. 接点/环境拒绝、默认序列、安装顺序、错误绑定及失败不签发证明。
2. 外层挂载实际生命周期、替身恢复、原应用 startup 不被额外调用。
3. loopback 实际 PUT/预检、精确 origin、拒绝 ERP 凭证、对象元数据。
4. 独占 clone 冷启真实子进程，root 和 `/tts` 的真实 TEST 登录/CSRF、在每日发布链路上创建批次（`POST /v2/daily-video/batches`）并用 checked session 独立回读真实 SQL 行、同步入口 no-op、真实登出，逐响应验证原 nonce/attestation。

第 4 层不再包含受控上传（手工视频发布下线后已无对应生产端点）。剩余页面的 native、截图、完整业务操作、精确 master 和运行发布仍需各自的证据；本接点绿色不能代替它们。

## 浏览器层退役后的边界

2026-11-29 删除了本地 mock 浏览器回归层及其专属 fence、目标集合和命令事实夹具。原 N1 浏览器准入与 P2 浏览器命令生命周期说明随消费者退役；不把它们当成仍可调用的测试接口。

保留 `frontend_p2_live`、`frontend_p2_binding`、canary、受控协作者以及现有 live-API 支持测试。它们继续通过官方隔离入口验证真实 API/SQL，仍不证明原生浏览器 cookie/CORS/上传进度、取消或视觉效果。`tests/e2e/` 与独立手动 UI 巡检保留，按各自环境契约显式运行。
