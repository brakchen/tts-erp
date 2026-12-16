# tts-erp device bridge（Go 版）

浏览器远程操控手机时使用的**本机桥接进程**。它把 ERP 页面（Tango / WebCodecs）与
Windows 主机上的 ADB Server 连起来：

```
浏览器
  │  HTTPS/WSS 443（Nginx 终止 TLS、转发 WebSocket）
  ▼
生产机 Nginx  ──►  frps :6010
                      ▲
                      │ frp TCP 隧道
                      │
Windows 主机 frpc ────┘
  │  127.0.0.1:15038
  ▼
bridge.exe  ──原始字节──►  127.0.0.1:5037  ADB Server  ──►  USB 手机
```

桥接**不解析 ADB，也不解析 scrcpy 包**：它只做 WebSocket ↔ TCP 的字节转发、
HMAC 令牌校验、scrcpy-server 下发，以及强抢时的旧连接关闭。设备画面、触控协议
全部由浏览器端的 Tango 实现。

> 2026-12 起桥接由 Node.js 改写为 Go 单文件可执行程序，运行时不依赖 Node。
> 旧的 `src/bridge.mjs`、`package.json`、`scripts/fetch-scrcpy-server.mjs` 已删除，
> 可从 Git 历史（PR #78 之前）查阅。

---

## 1. 源码位置与目录结构

仓库内（也是本文档所在目录）：

```
tools/device_bridge/
├── go.mod / go.sum          # 模块依赖：gorilla/websocket、joho/godotenv
├── main.go                  # 入口：flags、http.Server、信号退出
├── config.go                # 环境变量/.env、默认值、文件日志与轮转
├── token.go                 # HMAC-SHA256 令牌校验、Bearer/query 取 token
├── sessions.go              # sid→serial 会话表、4001 强抢关闭
├── relay.go                 # WS↔ADB 字节转发、背压、关闭前排空
├── server.go                # 路由、CORS、WebSocket upgrade、端点实现
├── fetch_server.go          # `-fetch-server`：下载并校验 scrcpy-server
├── bridge_test.go           # 单元测试 + 可选真实 ADB 冒烟
├── scripts/hidden-launch.vbs# 通用无窗口启动器（仅 frpc 示例使用）
├── deploy/                  # frpc.toml / Nginx 配置样例
├── assets/                  # scrcpy-server 3.3.3（gitignore，运行时下载）
├── .env                     # 本机配置（gitignore，含密钥）
├── bridge.exe               # 构建产物（gitignore）
└── bridge.log               # 运行日志（gitignore）
```

本机（Windows 宿主机）的实际路径：

- 源码：`E:\tts-erp\tools\device_bridge\`
- 运行文件：`E:\tts-erp\tools\device_bridge\bridge.exe`
- 配置：`E:\tts-erp\tools\device_bridge\.env`
- 日志：`E:\tts-erp\tools\device_bridge\bridge.log`
- 计划任务：`\TtsErp\TtsErpDeviceBridge`，工作目录为上面的目录

代码采用单包 `main` 的平铺布局：这是一个单命令、约 700 行的小程序，拆
`cmd/`、`internal/` 只会增加跳转成本；如果后续要新增子命令或复用内部包，再拆分。

---

## 2. 构建与运行

要求 Go **1.24+**（`go.mod` 声明，CI 用 `setup-go` 读取该文件）。

```powershell
cd tools/device_bridge

# 生产构建：GUI 子系统，双击/计划任务启动都不会出现终端窗口
go build -trimpath -ldflags "-s -w -H=windowsgui" -o bridge.exe .

# 首次准备 scrcpy-server（下载 → 校验 SHA-256 → 写 assets/）
.\bridge.exe -fetch-server

# 手动排障运行：-console 同时把日志写到 stderr
.\bridge.exe -console
```

说明：

- `-H=windowsgui` 让进程不附带控制台；因此日志**始终**写 `bridge.log`
  （启动时若单文件已超过 5 MiB，会轮转为 `bridge.log.1`，只保留一份历史）。
- `DEVICE_BRIDGE_LOG` 可覆盖日志路径。
- 没有 Go 的机器可以直接使用发行包（见 §10.1）；运行不需要 Go、Node 或 Python。
- `.env.enc` 存在时优先于 `.env` 加载；两者都在时以 `.env.enc` 为准（DPAPI 解密失败会直接退出）。
  已存在 `.env.enc` 时安装器会拒绝重新 `Apply`，避免写入与密封配置不一致的 `.env`；需要换配置时先删除 `.env.enc`。
- 启动后默认监听 `127.0.0.1:15038`，可通过 `DEVICE_BRIDGE_HOST/PORT` 调整。

---

## 3. 配置项

启动时加载：环境变量优先；其次工作目录的 `.env`；最后尝试 `bridge.exe` 同目录的 `.env`。
`.env` 不覆盖已存在的环境变量。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DEVICE_BRIDGE_HOST` | `127.0.0.1` | 监听地址。**公网部署也必须保持 127.0.0.1**，由 frp/Nginx 暴露 |
| `DEVICE_BRIDGE_PORT` | `15038` | 监听端口，1–65535 |
| `DEVICE_BRIDGE_SECRET` | 无（必填） | 与 ERP `TTS_ERP_DEVICE_BRIDGE_SECRET` 相同，至少 32 字符 |
| `DEVICE_BRIDGE_ALLOWED_ORIGINS` | `https://chen.daqiangplatform.com,http://localhost:5173,http://127.0.0.1:5173` | 逗号分隔的浏览器 Origin 允许列表；请求不带 Origin 时放行（非浏览器客户端） |
| `DEVICE_BRIDGE_SCRCPY_SERVER` | `<exe目录>/assets/scrcpy-server-v3.3.3` | scrcpy-server 路径；安装器写绝对路径 |
| `ADB_SERVER_HOST` | `127.0.0.1` | 本机 ADB Server 地址 |
| `ADB_SERVER_PORT` | `5037` | 本机 ADB Server 端口 |
| `DEVICE_BRIDGE_LOG` | `<exe目录>/bridge.log` | 日志文件路径 |
| `ADB_BINARY` | 自动探测 | 指定 adb 可执行文件；默认依次找 `platform-tools/adb.exe`、`platform-tools/adb`、`adb.exe` |
| `TTS_ERP_API_URL` | 空 | ERP 地址（如 `https://chen.daqiangplatform.com/tts`）；与 `TTS_ERP_API_KEY` 同时设置才启用在线状态上报 |
| `TTS_ERP_API_KEY` | 空 | ERP readwrite API Key；只用于上报设备在线状态 |
| `DEVICE_PRESENCE_INTERVAL_SECONDS` | `30` | 在线状态上报间隔（1–3600 秒） |

`DEVICE_BRIDGE_SECRET` 低于 32 字符时进程拒绝启动；端口非法同样拒绝启动。

---

## 4. 端点契约

所有响应都带 CORS 头：`Vary: Origin`、`Access-Control-Allow-Headers: Authorization, Content-Type`、
`Access-Control-Allow-Methods: GET, POST, OPTIONS`；Origin 命中允许列表时回写
`Access-Control-Allow-Origin`。`OPTIONS` 恒返回 `204`。

### `GET /healthz`

无需鉴权，返回 `200 {"status":"ok","service":"tts-erp-device-bridge"}`。安装器与监控用它判断存活。

### `WS /bridge`

浏览器与 ADB Server 的原始字节通道。

- 新客户端：upgrade 后首条文本帧发送 `{"type":"authenticate","token":"<HMAC>"}`；桥接在 5 秒 / 4 KiB 限制内验证，返回 `{"type":"authenticated"}` 后才连接 ADB；失败关闭 code `4003`；
- 过渡兼容：旧客户端仍可使用 query `token`，或 `Authorization: Bearer <token>`；该兼容路径只保留一个发布过渡期，新前端不再生成 query 令牌；
- Origin：缺失或不在允许列表 → `403`；
- 旧 query/Bearer 路径先连接 ADB Server，再完成 upgrade：ADB 不可达 → `502`，不会出现“握手成功马上断开”；
- 帧：只转发二进制帧，文本帧忽略；单帧上限 8 MiB；
- 关闭：ADB 端 EOF 时先把已读数据写回浏览器（最多 1 秒排空）再正常关闭，避免
  frp/Nginx 截断最后一段响应（`host:devices` 曾出现截断）；浏览器关闭时立即断开 ADB；
- 强抢：ERP 调用 `/sessions/close` 后，旧连接收到 close code **4001**、reason `control preempted`。

### `GET /scrcpy-server`

下发固定版本的 scrcpy-server，`Content-Type: application/octet-stream`、`Cache-Control: no-store`。
新客户端使用 `Authorization: Bearer <HMAC>`；旧 query `token` 仅在过渡期兼容。令牌无效 `401`；文件缺失 `503`（用 `bridge.exe -fetch-server` 补齐）。
当前固定 **3.3.3**，SHA-256
`7e70323ba7f259649dd4acce97ac4fefbae8102b2c6d91e2e7be613fd5354be0`。

### `POST /sessions/close`

仅供 ERP 服务端在被强抢后调用。

```http
POST /sessions/close
Authorization: Bearer <admin-token>
Content-Type: application/json

{"serial": "73d44fe9", "exceptSid": "<新会话 sid>"}
```

- 只认 `Authorization`，不认 query；
- 关闭该 `serial` 下除 `exceptSid` 之外的所有 WebSocket，每个 socket close code `4001`；
- 成功 `200 {"closed": <关闭数量>}`；令牌无效 `401`；body 非 JSON/字段类型不对/超过 8 KiB → `400`；
- 这是 best-effort：桥接不可达时 ERP 依赖旧会话心跳 `409 DEVICE_CONTROL_PREEMPTED` 兜底。

---

## 5. 令牌格式

ERP（Python）签发，桥接只校验。算法与 `tts_erp_v2/publishing/daily/device_control.py::_sign` 一致：

```
body = base64url( json(payload, separators=(",", ":"), sort_keys=True) )   # 无 = 填充
sig  = base64url( HMAC-SHA256(secret, body) )                             # 无 = 填充
token = body + "." + sig
```

校验步骤：签名常量时间比较 → JSON 解析 → `v == 1` → `aud` 匹配 →（管理员）`scope` 匹配 →
`exp > now`。任何一步失败都按无效令牌处理，不区分原因。

普通控制令牌 payload：

| 字段 | 说明 |
| --- | --- |
| `v` | 固定 `1` |
| `aud` | 固定 `tts-erp-device-bridge` |
| `sub` | 操作者标识（仅审计，桥接不校验） |
| `serial` | 手机序列号，用于强抢分组 |
| `sid` | ERP 控制会话 UUID，同一会话的所有 socket 共享 |
| `generation` | 租约代数，仅随令牌透传 |
| `iat` / `exp` | Unix 秒；有效期由 ERP 决定（当前 120 秒） |

管理员关闭令牌 payload：`aud=tts-erp-device-bridge-admin`、`scope=close-session`，
带 `serial`、`exceptSid`，有效期 30 秒。

> 令牌等价于“该 ADB Server 的原始访问权”，不是单设备权限。只通过 HTTPS 入口传递，
> 桥接自身不记录 token 或请求体。

---

## 6. 会话与并发

- 内存表：`sid → { serial, sockets }`。同一 `sid` 的多个 WebSocket 会一起被强抢关闭。
- 连接关闭时自动从表里移除；表为空时删除该 `sid`。
- **单写者**：同一台手机的人工互斥由 ERP 的 `daily_device_control_leases` 保证
  （TTL 90 秒、20 秒心跳、`generation` 递增）。桥接只负责“已知需要强抢时尽快断开旧连接”。
- 桥接重启会丢失内存会话表，但所有旧 socket 也会随进程退出断开；ERP 侧租约仍以心跳为准。

---

## 7. 转发与背压

- WebSocket → ADB：二进制帧直接写 TCP；ADB 写失败即断开。
- ADB → WebSocket：读入 32 KiB 分块，最多排队 128 块（约 4 MiB）。队列满时停止读
  ADB，TCP 反压回传给 ADB Server，内存不会无限增长（与旧 Node 版 4 MiB 阈值一致）。
- 写 WebSocket 有 30 秒 deadline，慢客户端不会无限占住连接。
- 每次握手拨号最多 3 次：单次 2 秒超时、间隔 200 毫秒，覆盖 `adb kill-server/start-server` 的空窗；仍失败才返回 `502`。

---

## 8. 设备在线状态上报（可选）

设置 `TTS_ERP_API_URL` 与 `TTS_ERP_API_KEY` 后，桥接每 `DEVICE_PRESENCE_INTERVAL_SECONDS`（默认 30 秒）执行一次：

1. 直连 `ADB_SERVER_HOST:ADB_SERVER_PORT`，发送 ADB smart-socket 请求 `host:devices`（不依赖 `adb` CLI）；
2. 解析 `serial<TAB>state`，把 `device / offline / unauthorized` 原样保留，其余状态归一为 `unknown`；
3. `POST {TTS_ERP_API_URL}/v2/daily-video/device-presence`，`Authorization: Bearer <TTS_ERP_API_KEY>`，
   body 为 `{"devices":[{"deviceSerial":"...","adbState":"device"}]}`。

ERP 侧每个设备只保留最近一次观察，**90 秒内且状态为 `device` 才算在线**；超过窗口自动显示离线，不需要桥接
再发“离线”事件。ADB 查询失败或没有设备时不会上报空列表，保留上一次状态并写日志。

未配置 URL/Key 时上报器静默禁用（启动日志会说明），桥接其余功能不受影响。API Key 由运维在 API 服务器上创建：

```bash
cd /opt/tts-erp && .venv/bin/python api_keys.py create --role readwrite --name device-bridge-presence
```

## 9. 安全边界

- 监听地址默认 `127.0.0.1`；**不要**直接监听公网。公网入口用 frp + Nginx TLS，
  按需叠加 IP/身份白名单。
- Origin 允许列表是浏览器侧的第二道闸，不替代令牌。
- `.env` 权限由安装器收紧为当前用户 / `SYSTEM` / `Administrators`。
- 管理员令牌与普通令牌共用密钥，但 audience 与 scope 分离，且有效期很短。
- 日志不含 token、请求体和密钥。

---

## 10. Windows 部署

### 10.1 发行包（新机器推荐）

仓库提供一键打包脚本，产出可直接发给另一台 Windows 的 ZIP：

```powershell
pwsh -NoProfile -File scripts/envsetup/build-device-bridge-package.ps1 `
  -OutputDirectory dist -Version 20261207
# 可选：-SkipAdb 不打包 platform-tools；-PlatformToolsZip 用离线 zip
```

包内容：

```
tts-device-bridge-<version>/
  bridge.exe                  windowsgui，无控制台
  assets/scrcpy-server-v3.3.3
  platform-tools/             adb.exe + DLL + NOTICE（固定 r37.0.3，SHA-256 校验）
  install-device-bridge.ps1
  setup.ps1                   交互式 Apply 入口
  .env.example / QUICKSTART.md / README.md
```

目标机步骤：解压 → 右键 `setup.ps1` 用 PowerShell 运行（或
`powershell -ExecutionPolicy Bypass -File .\setup.ps1`；Windows 自带 PowerShell 5.1 即可）→ 输入
`DEVICE_BRIDGE_SECRET`（与 ERP 相同）和可选的 `TTS_ERP_API_KEY`。脚本会启动随包 ADB Server、
写 `.env`、注册登录任务并检查 `/healthz`。目标机不需要 Go/Node。

platform-tools 来自 Google（Apache-2.0，包内保留 `NOTICE.txt`）；scrcpy-server 为 Apache-2.0。

### 10.2 安装器

`scripts/envsetup/install-device-bridge.ps1`（在仓库根目录执行）：

```powershell
$env:TTS_ERP_DEVICE_BRIDGE_SECRET = '<与 ERP 相同>'

pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Check
pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode DryRun
pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Apply `
  -AllowedOrigins 'https://chen.daqiangplatform.com'
pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Uninstall
```

| Mode | 行为 |
| --- | --- |
| `Check` | 只读检查 `bridge.exe`、scrcpy-server、密钥；不满足时退出码 2，`reasonCode` 说明原因 |
| `DryRun` | 输出计划（含 `buildNeeded`），不构建、不写文件、不注册任务 |
| `Apply` | 缺少 exe 时用 Go 构建 → `bridge.exe -fetch-server` → 写 `.env` 并设 ACL → 注册登录任务并启动 → 校验 `/healthz` |
| `Uninstall` | 停止并删除任务、结束本目录的 `bridge.exe`；保留 `.env`、exe、asset |

未传 `-BridgeSecret` 时依次使用 `$env:TTS_ERP_DEVICE_BRIDGE_SECRET`、已有 `.env`、交互式提示。

### 10.3 计划任务

- 名称/路径：`\TtsErp\TtsErpDeviceBridge`；触发：当前用户登录时；
- 操作：直接运行 `bridge.exe`，工作目录 `tools/device_bridge`；
- Windows GUI 子系统 → **不弹终端**；
- 失败每分钟重试，最多 999 次；无执行时限；忽略重复实例；
- 以当前用户运行，才能看到该用户 `%USERPROFILE%\.android\adbkey` 下已授权的 ADB 密钥；
- 机器重启后需要该用户登录才会启动。若要求“开机即启、无需登录”，改用 Windows 服务
  （WinSW/NSSM，需管理员），并验证服务账户能看到 `adb devices`，不要直接拿 LocalSystem 上线。

### 10.4 公网入口

参考 [每日发布设备：浏览器远程操控](../../docs/video-publish/daily/device-control.md)：

- 生产机 Nginx 提供 `devices.<域名>` 的 HTTPS/WSS；
- `proxy_pass http://127.0.0.1:6010`（frps 的 remotePort）；
- 本机 frpc 把 `127.0.0.1:15038` 映射到生产机；样例见 `deploy/frpc.toml.example`；
- 多台 Windows 主机使用不同 `remotePort` 与子域名；同一台主机可接多台手机。

---

## 11. 运维与排障

### 日志

```powershell
Get-Content tools/device_bridge/bridge.log -Tail 50
# 连接/关闭、sessions/close 数量、ADB 连接失败都会记录（不含 token）
```

启动时若 `bridge.log` 超过 5 MiB，会轮转为 `bridge.log.1`（只保留一份历史）。

### 常用检查

```powershell
Invoke-RestMethod http://127.0.0.1:15038/healthz
Get-NetTCPConnection -LocalPort 15038 -State Listen
Get-ScheduledTask -TaskName TtsErpDeviceBridge -TaskPath '\TtsErp\' | Select TaskName,State
Get-ScheduledTaskInfo -TaskName TtsErpDeviceBridge -TaskPath '\TtsErp\'
adb devices
```

### 端口占用、进程退出与网络中断

| 场景 | 桥接行为 | 恢复方式 |
| --- | --- | --- |
| 启动时端口被占用 | `net.Listen` 失败，日志只写 `listen: listen tcp ... bind: ...`，进程以退出码 1 结束（不会误报 listening） | 计划任务在 1 分钟后重启（最多 999 次）；占用释放后自动恢复。手动运行时直接退出，需要自己重跑 |
| 进程崩溃/被结束 | 无进程内自愈逻辑 | 同上，由计划任务重启 |
| ADB Server 未启动 | 每个 WebSocket 连接先拨号，最多 3 次（单次 2 秒、间隔 200ms）；仍失败返回 HTTP `502`，日志记录尝试次数 | 启动 `adb start-server` / `adb devices` 后，用户重新点“远程操控”；下一次连接会重新拨号 |
| 手机掉线 / `unauthorized` | ADB 侧报错或关闭连接，桥接随即关闭该 WebSocket | 恢复 USB 与授权后重新连接 |
| 浏览器与桥接之间断网 | 桥接读到 WS 关闭后立即关闭对应 ADB 连接；桥接自身不做重连 | 前端自动重连：1/2/4/8/10 秒退避、最多 5 次；心跳继续续期租约，令牌过期时通过 ERP `/session/{sid}/token` 续签。被强抢（4001/409）则停止重连 |
| frpc 与 frps 断线 | 桥接无感知（它只监听本机） | frpc 自带重连；计划任务每分钟兜底重启；生产机 `6010` 恢复监听后入口自动可用 |
| ERP 调 `/sessions/close` 失败 | 服务端 3 秒超时、best-effort、只记 warning，不重试 | 旧会话在下一次心跳收到 `409 DEVICE_CONTROL_PREEMPTED` 后自行关闭 |

桥接是**服务端**：它不主动连接 ERP，也没有“重连服务器”的循环。需要重连的是两层——
frpc（隧道）和浏览器（WebSocket）。浏览器已实现带退避的自动重连，复用原 `sid/generation`，
令牌过期时通过 ERP 的会话续签端点换取新令牌；frpc 断线由自身重连、任务每分钟兜底。
桥接进程本身没有需要“重连”的外部连接，它只在下一次握手时重新拨号 ADB Server。

### 故障对照

| 现象 | 原因与处理 |
| --- | --- |
| `/bridge` 握手 `401` | token 过期/签名不符/aud 不对；检查 ERP 与桥接的 `DEVICE_BRIDGE_SECRET` 是否一致、两端时钟 |
| `/bridge` 握手 `403` | 浏览器 Origin 不在 `DEVICE_BRIDGE_ALLOWED_ORIGINS`；补上精确 origin（含 scheme/端口） |
| `/bridge` 握手 `502` | ADB Server 未运行或端口不对；执行 `adb start-server`、`adb devices`，核对 `ADB_SERVER_PORT` |
| `/scrcpy-server` `503` | 资产缺失或被移动；运行 `bridge.exe -fetch-server` |
| 端口占用 / `EADDRINUSE` | 已有桥接或手动进程占用 15038；先 `-Mode Uninstall`，或按监听 PID 结束 |
| 设备列表为空 / `unauthorized` | 手机未授权调试、USB 线/驱动问题；计划任务用户与 `adbkey` 所属用户不一致 |
| 登录后仍有终端窗口 | 旧任务仍指向 `node.exe`/`wscript`；重新 `Apply` 覆盖任务，或检查任务 `Actions.Execute` |
| 强抢后旧画面未立即断开 | 桥接不可达或版本过旧；旧页面会在下一次心跳（≤20 秒）收到 `409` 关闭 |
| 发行包启动失败 `PLATFORM_TOOLS_CHECKSUM_MISMATCH` | 下载的 platform-tools 不完整；删除 `platform-tools/` 后重跑 `setup.ps1`，或提供官方 zip 的 `-PlatformToolsZip` |
| `adb start-server failed` | 检查 `platform-tools/adb.exe` 与两个 DLL 是否齐全；端口 5037 是否被其他程序占用 |
| 设备一直显示离线 | 检查桥接日志 `presence:` 行、ERP API Key 是否有效（401）、ERP 地址是否正确、`adb devices` 是否有该设备 |
| 任务不启动 | 用户未登录、`bridge.exe` 被移动/删除；查看 `LastTaskResult` 与 `bridge.log` |

---

## 12. 测试

```powershell
cd tools/device_bridge
go vet ./...
go test ./...
```

覆盖：healthz、令牌签名/过期/受众、Origin 拒绝与放行、字节回显、强抢 `4001` 且保留当前会话、
管理员鉴权、超长 body、默认配置与短密钥拒绝。

可选真实 ADB 冒烟（只读 `host:devices`）：

```powershell
$env:TTS_TEST_REAL_ADB = '1'
go test -run TestRealADBRelay -v ./...
```

CI 在 `.github/workflows/ci.yml` 的 `bridge` job 中执行 `go vet`、`go test` 和
`GOOS=windows GOARCH=amd64` 交叉构建。

---

## 13. 升级与回滚

- 升级：拉取新代码后重新 `Apply`（Go 可用时会重建 exe，否则复用现有 `bridge.exe`）。
- 只换二进制：停止任务 → 覆盖 `bridge.exe` → 启动任务；协议不变时 ERP 无需改动。
- 回滚：切回旧 checkout 后重新 `Apply`；`Uninstall` 不会删除 `.env`、exe 和 asset。
- scrcpy-server 版本必须与前端 `@yume-chan/adb-scrcpy` 匹配（当前 3.3.3）。升级时要同时改
  `fetch_server.go` 中的版本和 SHA-256。

---

## 14. 上游与许可证

- 转发形态参考 Tango Bridge（`tango-adb/bridge-rs`，MIT）：
  <https://github.com/tango-adb/bridge-rs>
- `github.com/gorilla/websocket` 1.5.3（BSD-2-Clause）：
  <https://github.com/gorilla/websocket>
- `github.com/joho/godotenv` 1.5.1（MIT）：
  <https://github.com/joho/godotenv>
- Android platform-tools 37.0.3（Apache-2.0，Google）：随发行包分发时保留 `NOTICE.txt`
- `github.com/billgraziano/dpapi` 0.5.0（MIT）：<https://github.com/billgraziano/dpapi>
- scrcpy server 3.3.3（Apache-2.0）：
  <https://github.com/Genymobile/scrcpy/releases/tag/v3.3.3>
- 浏览器端 Tango / ya-webadb（MIT）：<https://github.com/yume-chan/ya-webadb>
