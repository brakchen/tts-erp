# 每日发布设备：浏览器远程操控

使用 Windows 安卓设备助手时，远控只依赖设备接入、操作权限、远控策略和实时状态。未绑定店铺的手机也可远控。下文旧桥接的绑定要求仅适用于旧版连接。

每日发布页面提供“远程操控”。它让操作者在浏览器里看到手机画面并直接触控，用于处理验证码、登录和人工接管，不替代发布台账。

## 远程操控与连接诊断

从「数据工具 → 设备绑定」或「每日发布」进入。读写用户可在获授权的任一页面发起普通连接，设备可用性和抢占资格以服务端为准。控制一台设备时，先确认机号，再点画面操作。关闭、退出页面、授权失效和不可恢复的错误都会关闭连接并尝试释放租约。手动重连总是普通申请。

| 控制端 | 操作 |
| --- | --- |
| Android Chrome | 点击、单指拖动和长按，点「文字」展开输入栏，点「收起」还原画面。横屏时导航移到右边。 |
| 桌面 Chrome 或 Edge | 点击画面聚焦后输入或粘贴。滚轮滑动，右键返回，中键回主页。Alt+B、Alt+H、Alt+R 对应返回、主页、最近任务。 |
| 两端 | 点顶栏速率查看详情、重连或切换全屏。全屏依赖浏览器许可。需安全上下文和可用的 H.264 WebCodecs 解码器。 |

支持短点合并时，浏览器在短按松开后发送一次点击，设备助手在本地连续完成按下和抬起，减少网络抖动把短点变成长按的情况。拖动和长按保留原来的操作方式。视频显示「局域网直连」时，触控和按键仍经过网关。若画面流畅但点击响应慢，请同时记录操作时间、设备尾号、视频通道和是否出现长按菜单，避免连续点击同一按钮。

| 指标 | 含义与排查 |
| --- | --- |
| ↓ kbps / Mbps | 最近采样周期接收字节数按实际耗时折算。设备助手统计视频二进制包，旧桥接包含 ADB 下行开销。 |
| FPS | 画到画布上的帧率。scrcpy 在静屏时可以停发，0 FPS 本身不触发重连。 |
| ERP ms | 最近一次申请、换票或心跳的 HTTP 往返时间，包含服务器处理时间。无法由它推算手机 Wi-Fi 信号。 |
| 首次出画 | 从发起本次会话到画布完成首次绘制。 |
| 操作后首帧 | 从有待响应的第一次输入到下一次绘制的时间。动画中的下一帧也可能是旧画面，不能证明 Android 已执行操作。 |
| 视频通道 | 「局域网直连」表示视频直接从设备助手传到浏览器。「网关中转」表示仍由 ERP 网关传递视频。打开页面先中转，直连成功后在新关键帧处切换。 |
| 画面未更新 | 发送操作后两秒仍无绘制，在下次采样时提示。先确认所点位置应该有变化，再检查设备或重连。 |

如多台手机同时掉线，先在设备主机检查 `adb devices -l`。Windows 事件查看器中 `Microsoft-Windows-Kernel-PnP/Device Management` 的 1010 事件与 ADB 设备消失同时出现时，优先排查 USB 线、端口、供电和驱动。看到 `unauthorized` 应在手机上核对并确认 USB 调试授权。不要反复强抢。

## 设备助手架构与技术选择

已迁移设备由 ERP 签发单次票据，浏览器经 WSS 网关接到 Go 设备助手，助手固定 ADB 传输并运行 scrcpy，浏览器用 WebCodecs 解码 H.264。高频移动按约 16 ms 合并，抬手前提交末次移动，避免高刷屏冲击网关 120 次/秒限制。切屏后等待新首帧，首帧解码出错可尝试一次软件解码。网关对短暂中断保留约 15 秒换票窗口。设备断开、抢占和租约失效由用户重新申请。

画面由 [scrcpy 3.3.3](https://github.com/Genymobile/scrcpy/blob/v3.3.3/doc/video.md) 采集。助手和浏览器在局域网可达时通过 [Pion WebRTC](https://github.com/pion/webrtc) 直送视频，避免画面绕行公网。双方只交换受限的私网连接信息。输入与授权仍经过现有网关。跨网或无法协商时通过网关按收帧回执调节在途量，控制端无需更改网络设置。旧版桥接继续使用 [Tango](https://github.com/yume-chan/ya-webadb)。

## 旧版桥接架构

```
ERP 页面（每日发布 / 设备绑定）
  │  POST /v2/daily-video/device-control/session
  │  ← 120 秒 HMAC 令牌 + 桥接地址
  │  POST .../device-control/session/{sid}/token   ← 断线重连时续签令牌
  ▼
浏览器 Tango 客户端（@yume-chan/adb / adb-scrcpy / WebCodecs）
  │  wss://devices.daqiangplatform.com/bridge
  │  首帧 {"type":"authenticate","token":"..."}
  ▼
生产机 Nginx（TLS + WebSocket）→ frps → frpc
  ▼
Windows 主机 tools/device_bridge（只转发 ADB Server 字节）
  │  127.0.0.1:5037
  ▼
adb server → USB 真机

反向：Windows 桥接每 30 秒 POST /v2/daily-video/device-presence（Bearer API Key）
      上报 ADB 设备列表，ERP 用 90 秒新鲜度判断在线。
```

- ADB/scrcpy 协议由 Tango 开源包实现，ERP 与桥接服务都不解析视频或控制报文。
- ERP 只签发短时令牌，不转发视频流；视频从主机经 frp 到浏览器。
- 桥接服务只监听 `127.0.0.1:15038`，公网入口只有 `devices.daqiangplatform.com` 的 HTTPS/WSS。

## ERP 配置

在生产环境（或本地 `.env`）设置：

```bash
TTS_ERP_DEVICE_BRIDGE_URL=https://devices.daqiangplatform.com
TTS_ERP_DEVICE_BRIDGE_SECRET=<至少 32 位随机字符串>
```

- 非回环地址必须使用 `https://`；`http://localhost` 仅用于本机开发。
- `SECRET` 必须与每台主机桥接服务的 `DEVICE_BRIDGE_SECRET` 完全一致。
- 未配置时页面仍可正常使用，点击“远程操控”会提示未配置。
- 修改生产 `.env` 后按正常发布流程重启 API；不要把密钥写入 Git、聊天或截图。

## Windows 主机安装（推荐脚本）

脚本：`scripts/envsetup/install-device-bridge.ps1`。它不会操作手机、不会改数据库，只管理本机桥接服务。

### 前置条件

- Windows 10/11 或 Windows Server。
- **不需要 Node.js**。桥接是单个 Go 可执行文件 `bridge.exe`（windowsgui 子系统），运行时不弹终端。
- 构建需要 Go 1.24+；发行包自带 `bridge.exe` 与 `platform-tools/`，目标机不需要 Go/Node。
- 手机已开启 USB 调试并授权；`adb devices` 能看到目标手机为 `device`（不是 `unauthorized`）。发行包会用自带的 adb 启动 server。
- 已启用 USB 调试；同一台机器不要同时让两个桥接进程抢 `15038`。
- 使用公网子域名时，本机还要有可用的 `frpc`。

### 发行包（新机器推荐）

在构建机执行：

```powershell
pwsh -NoProfile -File scripts/envsetup/build-device-bridge-package.ps1 `
  -OutputDirectory dist -Version 20261207
```

产出 `dist/tts-device-bridge-<version>.zip`，包含 exe、scrcpy-server、固定版本 platform-tools、
安装脚本、`.env.example` 和 `setup.ps1`。目标机解压后运行 `setup.ps1`（Windows 自带 PowerShell 5.1 即可：
`powershell -ExecutionPolicy Bypass -File .\setup.ps1`），按提示输入
`DEVICE_BRIDGE_SECRET` 和可选的 `TTS_ERP_API_KEY` 即可：脚本会启动随包 ADB Server、
写 `.env`、注册登录任务并检查 `/healthz`。

也可以手动把 `.env` 加密后再启动（Windows DPAPI，绑定当前用户/机器）：

```powershell
.ridge.exe -seal     # 生成 .env.enc；验证能启动后可删除明文 .env
```

`.env.enc` 存在时优先于 `.env`；解密失败会直接退出，不会静默回退。已密封后重新运行 `Apply` 会提示
`SEALED_CONFIG_PRESENT`，需要先删除 `.env.enc` 再改配置和重新密封。

### 首次安装

```powershell
cd <repo>
$env:TTS_ERP_DEVICE_BRIDGE_SECRET = '<与 ERP 相同的至少 32 位随机字符串>'

pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Check
pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode DryRun
pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Apply `
  -AllowedOrigins 'https://chen.daqiangplatform.com'
```

- `Check` 只读，检查 `bridge.exe`、scrcpy-server、`.env` 密钥；不满足时退出码 2，并在 JSON 的 `reasonCode` 给出原因。
- `DryRun` 只输出计划，不构建、不写文件、不注册任务；`buildNeeded` 表示是否需要构建。
- `Apply` 在缺少 `bridge.exe` 时用 Go 构建（`-H=windowsgui`），执行 `bridge.exe -fetch-server`（校验 scrcpy-server 3.3.3 SHA-256），写入 `tools/device_bridge/.env`，注册登录任务并启动，最后检查 `/healthz`。
- 不传 `-BridgeSecret` 时依次使用 `$env:TTS_ERP_DEVICE_BRIDGE_SECRET`、已有 `.env`、交互式安全提示。命令行传密钥会进入 shell 历史，优先用环境变量或提示。

`Apply` 创建的 `.env` 权限仅当前用户、`SYSTEM`、`Administrators`。该文件已在 `tools/device_bridge/.gitignore` 中忽略。

### 计划任务

- 任务名：`\TtsErp\TtsErpDeviceBridge`。
- 触发：当前用户登录时；操作：直接启动 `bridge.exe`（工作目录 `tools/device_bridge`，读取同目录 `.env`）。
- 可执行文件以 windowsgui 子系统构建，登录时不会弹出终端窗口，也不需要额外的启动器。
- 以当前用户运行，因此能看到该用户 `%USERPROFILE%\.android\adbkey` 下已授权的 ADB 密钥。
- 设置：开机/登录可用即启动、失败每分钟重试、无执行时限、忽略重复实例。
- 机器重启后**必须有人登录该用户**，任务才会启动。若需要无人登录也运行，需要改用 Windows 服务（WinSW/NSSM）并以能访问 ADB 密钥的账户运行；不要直接用 LocalSystem 而不验证 `adb devices`。
- 停止任务会直接结束 `bridge.exe`，不会残留子进程。
- 查看状态：

```powershell
Get-ScheduledTask -TaskName TtsErpDeviceBridge -TaskPath '\TtsErp\' | Select TaskName,State
Get-ScheduledTaskInfo -TaskName TtsErpDeviceBridge -TaskPath '\TtsErp\'
Invoke-RestMethod http://127.0.0.1:15038/healthz
Get-NetTCPConnection -LocalPort 15038 -State Listen
```

### 重装与卸载

```powershell
# 改了密钥、端口或允许来源后，重新 Apply 即可
pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Apply

# 只停止任务并删除任务定义；保留 .env、bridge.exe 和 scrcpy-server
pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Uninstall
```

`Apply` 会先停止同名任务并结束本目录下的 `bridge.exe`，避免端口冲突。`Uninstall` 只删除任务和该进程，不删除文件。

### 手动运行（排障）

```powershell
cd tools/device_bridge
go build -trimpath -ldflags "-s -w -H=windowsgui" -o bridge.exe .
.\bridge.exe -console
```

`-console` 会把日志同时写到 stderr；不加时只写 `bridge.log`。手动运行会占用同一端口；使用计划任务前先停止手动进程，或先 `-Mode Uninstall`。

## 公网入口：Nginx + frp TCP（选定方案）

WebCodecs 只在安全上下文可用（`https://` 或 `localhost`），所以公网入口必须是带可信证书的 HTTPS/WSS。链路：

```
浏览器
  │ HTTPS/WSS 443
  ▼
生产机 Nginx（TLS、WebSocket）
  │ http://127.0.0.1:6010
  ▼
frps:6010（TCP proxy）→ frpc → Windows 桥接 127.0.0.1:15038
```

Nginx 自己处理 HTTP/WebSocket，frp 只转发原始 TCP。不要用 frp 的 HTTP vhost 承载 WebSocket；实测它在较大响应/关闭时序上会截断连接。

### 1. DNS 与证书

- 把 `devices.daqiangplatform.com` 的 A/AAAA 记录指向生产机。
- 用现有 ACME/证书流程签发该域名证书；不要把私钥提交到仓库。
- 本文验证时使用 `certbot certonly --webroot -w /var/www/certbot -d devices.daqiangplatform.com`。

### 2. frps

生产配置在 `/opt/frp/frps.toml`。`allowPorts` 必须包含桥接用的远端端口；生产使用 **6010**（6000–6009 已被现有 frps/Nginx 占用，不要用 8080）：

```toml
allowPorts = [
  { start = 6000, end = 6010 }
]
```

- 不需要 `vhostHTTPPort`。
- 修改后 `systemctl restart frps`。
- 防火墙保留 `6001:6100` 仅本机可用的规则；Nginx 通过 `127.0.0.1:6010` 访问，公网不能直连该端口。

### 3. Windows 主机 frpc

把 `tools/device_bridge/deploy/frpc.toml.example` 的 proxy 合并到本机 frpc 配置：

```toml
[[proxies]]
name = "device-bridge"
type = "tcp"
localIP = "127.0.0.1"
localPort = 15038
remotePort = 6010
```

- `remotePort` 必须在 frps `allowPorts` 内。
- 多台 Windows 主机时，每台用不同的 `remotePort`（如 6011、6012），并各自使用独立子域名。
- 重启 frpc；在生产机确认 `ss -ltnp | grep 6010` 有 frps 监听。

Windows 主机尚未安装 frpc 时：

1. 下载与 frps 相同版本（0.52.3）的 Windows amd64 包，解压 `frpc.exe` 到例如 `C:\Users\<user>\frp`。
2. 以 `deploy/frpc.toml.example` 为模板创建 `frpc.toml`，填 `serverAddr`、`serverPort`、`auth.token`、`remotePort`。
3. 用 `icacls` 把 `frpc.toml` 限制为当前用户/SYSTEM/Administrators。
4. 注册登录计划任务（示例）。把 `tools/device_bridge/scripts/hidden-launch.vbs` 复制到 frp 目录，经它启动可避免登录时弹出终端窗口：

```powershell
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\wscript.exe" `
  -Argument '//B "C:\Users\<user>\frp\hidden-launch.vbs" "C:\Users\<user>\frp\frpc.exe" "-c" "C:\Users\<user>\frp\frpc.toml"' `
  -WorkingDirectory 'C:\Users\<user>\frp'
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName TtsErpFrpc -TaskPath '\TtsErp\' -Action $action `
  -Trigger $trigger -Principal $principal -Settings $settings -Force
Start-ScheduledTask -TaskName TtsErpFrpc -TaskPath '\TtsErp\'
```

### 4. Nginx

把 `tools/device_bridge/deploy/nginx-device-bridge.conf.example` 放到生产机 `/etc/nginx/sites-available/` 并启用，至少修改：

- `server_name`
- 证书路径
- `proxy_pass http://127.0.0.1:6010;`

关键点：

```nginx
proxy_http_version 1.1;
proxy_set_header Host $host;
proxy_set_header Upgrade $http_upgrade;
proxy_set_header Connection $connection_upgrade;
proxy_read_timeout 1h;
proxy_send_timeout 1h;
proxy_buffering off;
```

`$connection_upgrade` 来自 `conf.d/00-websocket-map.conf`。过渡期内旧客户端仍可能携带 `?token=`，因此继续 `access_log off;`。

```bash
nginx -t
systemctl reload nginx
```

### 5. 访问控制

公网入口不绑定访问者 IP（出口 IP 会变化）：

1. **ERP 令牌**：`/bridge` 和 `/scrcpy-server` 都要求 ERP 签发的 120 秒 HMAC 令牌；`/healthz` 是唯一无令牌探针。新客户端在 WebSocket 首帧认证，scrcpy 下载使用 `Authorization: Bearer`，不再把令牌放进 URL。
2. **Origin 校验**：桥接要求 WebSocket `Origin` 精确匹配 `DEVICE_BRIDGE_ALLOWED_ORIGINS`；缺失或不匹配返回 `403`。
3. **日志**：过渡期旧客户端仍可能使用 `?token=`，Nginx 继续 `access_log off`，避免旧 URL 进入日志。
4. 如需额外网络门禁，可选 VPN 或身份感知代理；不要依赖会变化的访问者 IP 白名单。

### 5.1 认证迁移发布顺序

1. 先更新 Windows 桥接。新版桥接同时接受旧 query/Bearer 协议和新首帧协议。
2. 再发布 ERP 前端。新版前端只使用首帧认证和 Bearer 下载，不再生成带令牌的 URL。
3. 首帧最多 4 KiB、等待 5 秒；认证失败 close code `4003`，认证成功前不会拨号 ADB。旧 query 协议只保留一个发布过渡期，后续版本删除。

### 6. 配置桥接允许来源

在 Windows 主机 `.env` 中设置：

```dotenv
DEVICE_BRIDGE_ALLOWED_ORIGINS=https://chen.daqiangplatform.com
```

本地联调可追加 `http://localhost:5173,http://127.0.0.1:5173`。改完重启任务/进程。

### 备选：Tailscale

如果后续不想维护公网子域名，可用 `tailscale serve --bg 15038`，把 tailnet 内的 `https://<host>.<tailnet>.ts.net` 填到 `TTS_ERP_DEVICE_BRIDGE_URL`。它与 frp 方案不冲突，二选一即可。

## 多台 Windows 主机部署

**当前版本一个 ERP 只配置一个 `TTS_ERP_DEVICE_BRIDGE_URL`**，一台 Windows 主机可以接多台手机。要让多台 Windows 主机同时被 ERP 使用，需要：

1. 每台主机一个独立公网子域名，例如 `devices-2.daqiangplatform.com`。
2. 每台主机 frpc 使用不同的 `remotePort`（6011、6012…），并加入 frps `allowPorts`。
3. 每台主机各自的 Nginx server block 和证书。
4. ERP 侧按设备序列号选择对应桥接地址。当前代码尚未实现这个映射，扩展点是在 `device_control.issue_session` 里按 `deviceSerial` 读取 `serial → bridge URL` 配置后再签发令牌；在此之前，ERP 只会连默认 `TTS_ERP_DEVICE_BRIDGE_URL` 对应的那台主机。

因此当前可用的部署形态是：

- **单台 Windows 主机 + 多台手机**（本次已配置）。
- 多台主机时，先把手机集中到一台主机；或等 `serial → bridge URL` 映射扩展到 ERP 后再拆分。

单台主机上的多台手机只需在“设备绑定”页登记各自序列号，不需要额外配置。

### 新机器接入步骤（桥接部分）

1. 首选发行包：构建机运行 `build-device-bridge-package.ps1`，把 ZIP 发到目标机解压并运行 `setup.ps1`；包内已含 `bridge.exe` 与 platform-tools。
2. 也可以复制仓库 `tools/device_bridge` + 安装脚本，用 `Apply -BundleAdb` 下载并校验 platform-tools；目标机不需要 Node.js。
3. 用与 ERP 相同的 `TTS_ERP_DEVICE_BRIDGE_SECRET` 运行安装；手机 USB 调试授权后 `adb devices` 为 `device`。
4. 按该机器的子域名/端口配置 frpc 与 Nginx，并更新 frps `allowPorts`。
5. 在 ERP 设备绑定页登记该机器的手机序列号。

每台桥接都必须只绑定 `127.0.0.1`，公网入口由 HMAC 令牌 + Origin 校验保护；令牌持有者在有效期内可以访问所连 ADB Server 上的设备。

## 并发控制与强抢

ERP 在签发令牌前先获取一把按设备维度的人工控制租约（TTL 90 秒，前端每 20 秒心跳续期），并与自动发布共用同一个设备槽 advisory lock：

- 设备已在“设备绑定”中登记且启用；
- 另一个**人工会话**正在操控 → `DEVICE_CONTROL_OCCUPIED`；页面提示后可选择“强行抢占”；
- 设备正在执行**每日视频发布任务** → `DEVICE_BUSY`；页面同样允许“强行抢占”，但会提示可能与当前任务冲突，可能造成失败或结果未知；
- 存在该设备的 captcha 人工待办 → 允许直接进入，不需要抢占；
- 强抢会生成新的 `sessionId/generation`，旧人工会话的心跳返回 `DEVICE_CONTROL_PREEMPTED`；如果桥接支持，还会立即通过 `/sessions/close` 关闭旧 WebSocket（close code 4001），旧页面显示“设备已被其他会话接管”。

自动发布任务不是通过远程 WebSocket 运行的，所以强抢不会“关闭”自动任务进程；它只会取得人工控制租约，后续自动领取会看到 `MANUAL_DEVICE_BUSY`。已经在跑的自动任务可能继续操作手机，人工操作会与其冲突。

令牌有效期 120 秒，只用于建立连接；已建立的 WebSocket 不因令牌过期而断开。人工控制租约到期后，新会话可以获取；旧连接由心跳或桥接关闭。

### 断线与自动重连

浏览器与桥接之间的 WebSocket 意外断开（网络抖动、frpc 重连、桥接重启）时，页面会自动重连，不需要操作者关闭窗口：

- 退避间隔 1s / 2s / 4s / 8s / 10s，最多 5 次；期间显示“连接中断，正在重连…”，画面与控制按钮禁用。
- 心跳（20 秒）不受 WebSocket 断开影响，继续续期 90 秒人工控制租约；流稳定 5 秒后重试预算清零。
- 令牌只有 120 秒；重连前若令牌已过期，前端调用 `POST /device-control/session/{sessionId}/token` 续签同一 `sessionId/generation`。续签要求仍是当前租约持有者；返回 `409 DEVICE_CONTROL_PREEMPTED` 说明已被接管，页面停止重连并提示。
- 终止重连的情况：被其他会话强抢（close code `4001` 或心跳/续签 409）、浏览器不支持 WebCodecs、5 次重试仍失败、续签无法完成。
- 重连成功会替换掉旧的 scrcpy 会话（同一 `sid`），不会产生第二条人工租约，也不会触发“强抢”审计。

## 设备在线状态

桥接每 30 秒查询一次 ADB `host:devices` 并上报到 ERP，设备列表页据此显示在线状态：

- 上报：`POST /v2/daily-video/device-presence`，`Authorization: Bearer <readwrite API Key>`，
  body `{"devices":[{"deviceSerial":"...","adbState":"device|offline|unauthorized|unknown"}]}`，单次最多 200 台；
- 判定：ERP 每个设备保留最近一次观察，**`adbState=device` 且最近 90 秒内上报**才算在线；超过窗口自动离线；
- 页面：设备列表每 30 秒自动刷新一次，显示“在线 / 离线 / 未授权 / 未知”；
- 失败降级：ADB 查询失败或没有设备时桥接不上报空列表，保留上次状态；桥接停止或断网后最多 90 秒转为离线。

启用步骤：

1. 在 API 服务器创建专用 readwrite key（明文只显示一次）：

   ```bash
   cd /opt/tts-erp && .venv/bin/python api_keys.py create --role readwrite --name device-bridge-presence
   ```

2. 在 Windows 主机 `tools/device_bridge/.env` 增加：

   ```
   TTS_ERP_API_URL=https://chen.daqiangplatform.com/tts
   TTS_ERP_API_KEY=<上一步的 key>
   DEVICE_PRESENCE_INTERVAL_SECONDS=30
   ```

3. 重启计划任务，或用安装器 `Apply -ErpApiUrl ... -ErpApiKey ...` 写入；桥接日志出现
   `presence: reported N devices` 即成功。
4. 打开设备绑定页，30 秒内应看到对应设备“在线”；拔掉手机后约 1–2 分钟变为“离线”。

注意：该 key 具备 readwrite 权限，只放在宿主 `.env`（安装器会收紧 ACL）；泄露时用
`api_keys.py rotate --prefix ...` 轮换并更新 `.env`。

## 安全边界

- 令牌是 HMAC 签名，不写入数据库；ERP 访问日志不应记录请求体。
- 新前端不再生成 `?token=`；过渡期旧 URL 仍可能存在，示例继续关闭该 server 的访问日志。
- 桥接服务转发的是原始 ADB Server 会话，令牌持有者理论上可以操作该 ADB Server 上的其他设备。只向 admin/readwrite 操作者发放令牌，并保持桥接仅监听 `127.0.0.1`；公网入口由 HMAC 令牌 + Origin 校验保护。
- 不把 ADB 密钥、令牌、`.env` 或设备账号写入仓库、聊天记录或截图。
- 不在公网直接暴露 `15038`；只暴露 Nginx 的 443。frps 的 TCP 远端端口 6010 由防火墙保持仅本机可用。

## 验证

1. 本机：`curl http://127.0.0.1:15038/healthz` 返回 `status: ok`。
2. 生产机：`curl -sS http://127.0.0.1:6010/healthz` 返回 `ok`。
3. 公网：`curl https://devices.daqiangplatform.com/healthz` 返回 `ok`；未带令牌访问 `/scrcpy-server` 返回 401。
4. 用令牌通过 `wss://devices.daqiangplatform.com/bridge` 发送 `host:devices`，应返回两台手机（验证 TLS、Nginx、frp、桥接、ADB 全链路）。
5. ERP 每日发布页对待办点“远程操控”，确认画面、触控、返回/主页/回车、文字发送可用。此步要求生产 API/前端已经部署本功能代码；生产仍是旧 SHA 时先走正常发布流程。画面聚焦后，物理键盘的可打印字符直接注入手机；退格、回车、删除、方向键、Home/End、翻页和 Insert 使用白名单按键映射。中文等输入法在候选上屏时发送，Ctrl/Meta/Alt 快捷键不转发；粘贴及手工发送按 Unicode 码点每 300 字分片，保持顺序。
6. 关闭窗口后确认 `adb shell pidof com.genymobile.scrcpy.Server` 没有残留进程。
7. 设备正在执行自动动作时点击“远程操控”，应看到“设备正在执行自动任务”，并提供“强行抢占”；抢占后确认自动任务仍在运行、页面有冲突提示。
8. 用两个浏览器/两个账号连接同一台手机：第二个应看到“设备已被另一个会话操控”；强行抢占后第一个画面立即断开或在一个心跳周期内提示“设备已被其他会话接管”。
9. 断线重连：在远程操控中临时断开本机网络（或重启 frpc），页面应显示“连接中断，正在重连…”并在网络恢复后自动恢复画面；超过 2 分钟的长会话会先续签令牌再重连。
10. 在线状态：配置上报后打开设备绑定页，设备应显示“在线”；拔掉 USB 后 1–2 分钟内变为“离线”，重新插回后 30 秒内恢复。

## 常见故障

| 现象 | 检查 |
| --- | --- |
| “未配置设备桥接服务” | ERP 的 `TTS_ERP_DEVICE_BRIDGE_URL` / `SECRET` |
| 401 / 令牌无效 | 两端 `DEVICE_BRIDGE_SECRET` 是否一致；令牌是否超过 120 秒（长会话断线会自动续签，续签失败才报错） |
| 403 / 连接被拒 | `DEVICE_BRIDGE_ALLOWED_ORIGINS` 是否精确包含 ERP 来源；访问者 IP 不再受白名单限制 |
| 502 / 504 | frpc 是否在线、`remotePort` 是否在 frps `allowPorts`、Nginx `proxy_pass` 是否指向 6010、WebSocket Upgrade 头是否设置 |
| “连接主机桥接服务失败” | 本机 `/healthz`、frpc 日志、Nginx 错误日志、任务是否 Running |
| 设备列表为空 / `unauthorized` | 任务账户的 ADB 授权、USB 连接、`adb devices`；换用户会换密钥 |
| 设备一直显示“离线” | 桥接日志的 `presence:` 行、ERP API Key 是否 401、`TTS_ERP_API_URL` 是否正确、`adb devices` 是否有该设备 |
| 画面突然中断、显示“连接中断，正在重连…” | 正常自动重连中；若 5 次后仍失败，检查 frpc/网络/桥接任务。被强抢时会显示“设备已被其他会话接管”并停止重连 |
| 黑屏但已连接 | Chrome/Edge、HTTPS、scrcpy-server 是否已下载、`bridge.exe -fetch-server` 是否成功 |
| 视频已连接但触控/按键无效 | 核对设备档案是否要求 root 输入；新助手须使用包含 root 控制修复的版本，并确认 Magisk 已授权 Shell |
| 触控位置偏移 | 页面按视频宽高保持比例居中；刷新后重试，确认设备旋转已生效 |
| `EADDRINUSE` / 端口占用 | 先 `Uninstall` 或结束监听 `15038` 的旧 `bridge.exe`；`Apply` 会尝试清理匹配进程 |
| 任务不启动 | 用户未登录、`bridge.exe` 被移动或删除、任务历史；`Get-ScheduledTaskInfo` 查看 `LastTaskResult`，并查看 `bridge.log` |
| 关闭后手机仍被占用 | 检查 scrcpy 进程；必要时 `adb shell pkill -f com.genymobile.scrcpy.Server` |
| `DEVICE_CONTROL_OCCUPIED` | 另一个会话持有 90 秒人工租约；等待其过期，或点“强行抢占” |
| `DEVICE_CONTROL_PREEMPTED` | 当前会话已被其他会话抢占；关闭后重新进入 |
| 强抢后旧画面未立即断开 | 桥接需为新版本且 `/sessions/close` 可达；旧页面会在下一次心跳（≤20 秒）关闭，检查桥接日志/Nginx |
| 自动任务与人工操作互相干扰 | 强抢只取得人工租约，不会停止已运行的 uiautomator2 任务；需要先停自动任务或接受冲突 |

## 升级与回退

- 升级仓库后重新 `Apply`：会重建 `bridge.exe`（Go 可用时）、重新校验 scrcpy-server、覆盖任务并重启。
- 回退：切回旧 checkout 后重新 `Apply`；`Uninstall` 只删除任务，不删除 `.env` 和 `bridge.exe`。
- scrcpy-server 与前端 `@yume-chan/adb-scrcpy` 版本必须匹配；当前固定 3.3.3。升级 Tango 包时同步更新 `tools/device_bridge/fetch_server.go` 的版本与 SHA-256。

## 安卓助手试点

见[运行基线、监控、测试与回退](device-agent-pilot.md)和[接口索引](../../api/device-agents.md)。未迁移设备保留旧桥接，已迁移设备断线时拒绝申请，恢复旧路由必须显式审批。

新链路在采集前先通过机队已授权的 `su` 通道发送 `KEYCODE_WAKEUP` 并退出 keyguard，会话绑定后再发送 scrcpy `SET_DISPLAY_POWER(true)` 恢复物理显示。系统唤醒与显示电源分开处理，避免 MIUI 拦截 shell 按键注入后持续回传黑帧。scrcpy 服务端仍以普通 shell（uid 2000）启动：Android 9 `ClipboardService` 会校验调用方 uid 是否拥有 `com.android.shell` 包，以 root（uid 0）启动时剪贴板读写会抛出 `SecurityException` 并导致控制线程退出。非 ASCII 或含英文字母的多字符文本通过 scrcpy `SET_CLIPBOARD` + 回读校验 + `KEYCODE_PASTE` 注入，逐键输入的 ASCII 和纯数字仍走 `INJECT_TEXT`。若仍显示黑帧，检查客户机版本、Magisk 的 Shell 授权和手机实际电源状态；旧桥接继续使用 scrcpy 默认的启动唤醒。

发送整段文字时，手机键盘可能记录剪贴板历史。即使助手尝试恢复原剪贴板，仍应避免发送密码等敏感值。单个英文按键由手机输入法解释，必要时切换到英文模式。旧版本助手仍会将纯英文整段作为按键发送，须按[发布规范](../../guides/device-agent-release.md)升级助手才能获得此修复。

## 设备助手诊断

设备管理页的「手机连接」显示 ADB 扫描，「ERP 上报」显示最近已确认的完整快照，「远控通道」显示助手到网关的连接。三项正常后，还需检查每行的远控状态。已分配给本机的手机仍可能处于占用或维护中。普通窗口可以查看日志和断开会话。修改设置、导出诊断和恢复暂停需在管理窗口进行。

1. 扫描失败时查看「诊断日志 → 手机连接」。扫描不完整与扫描成功但没有手机是两种情况。遇到设备移除，核对手机 USB 调试授权、数据线和系统设备事件。
2. 手机接入已注册助手、完成 USB 调试授权且本机和策略允许后，即可在 ERP 设备绑定页发起远程操控。只有发视频需要绑定店铺。长时间未分配时，在客户机详情核对主机在线状态、设备占用和重复来源。
3. 反复连接时核对同一时段的「远控会话」和独立网关日志。网关以进程内 attempt 区别尝试，记录阶段、耗时和固定原因，每种事件每分钟最多 60 条。助手的会话号仅在本机当前服务进程内有效。两类编号不能直接对应，请按时间和阶段交叉核对。
4. 设备变化、归属回执、连接操作与失败阶段采用限定类型和数字记录。按 UTC 日分文件，每天最多 64 KiB，按本机设置保留 1 至 30 天。达到当日上限后，新事件仅保留在有界内存中。诊断页和导出合并显示最近 100 条。不要附带 Token、票据、手机画面或输入内容。
