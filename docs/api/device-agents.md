# 设备网关接口索引

ERP 管理面使用现有会话与页面权限，见[生成的 ERP 契约](_generated/endpoints.md)中 device-agents 与 device-control。独立网关不挂载 ERP 应用，外部基址示例 https://gateway.example.invalid/tts/v2/device-agents 。反代只去掉 /tts，保留 Host、Origin 与认证头。禁止查询参数和记录请求内容。

|方法|相对路径|身份与用途|
|---|---|---|
|POST|/enroll|一次性注册码，绑定安装身份|
|POST|/me/boots、/me/credentials/rotate|节点 Bearer，启动换代与轮换|
|POST|/me/heartbeat|节点 Bearer，全量快照|
|GET|/me/config|节点 Bearer，条件拉取|
|POST|/me/config-acks|节点 Bearer，报告实际应用结果|
|WSS|/me/channel、/me/stream|节点 Bearer，信令与逐会话视频|
|WSS|/viewer|精确 HTTPS Origin 和首包单次票|
|GET|/health|仅内网回环直连，正常 200 返回 ready、channels、streams、gaps，数据库异常 503，关闭 404|

详细字段见[节点协议](../video-publish/daily/device-agent-api.md)、[配置闭环](../video-publish/daily/device-agent-policy-loop.md)、[租约](../video-publish/daily/device-agent-leases.md)与[试点手册](../video-publish/daily/device-agent-pilot.md)。

## 视频接收回执与流量控制

网关只在发给浏览器的 `meta` 中声明 `flowControl: "ack-v1"`。收到声明后，浏览器每收到一个视频帧（类型 2 或 3）即回 `{"type":"videoAck","count":1}`，以后依次递增。每条浏览器连接从 1 开始，旋转时延续计数，类型 1 的配置包不计数。回执由网关消费，独立于触控的序号和速率限制。它只确认浏览器收到了数据，不能证明已绘制或指令已执行。

网关收到首个有效回执后，初始允许 3 帧、共 24 KiB 在途。收到超过 200 毫秒的慢回执，或准备发送时最早的帧已等待超过 200 毫秒，就缩到 1 帧。连续 12 个新发帧的回执均在 120 毫秒内，才增加 1 帧，最多 4 帧、共 32 KiB。超过字节预算的单帧可以独占窗口。出现积压时，只在新关键帧到达后替换尚未发出的依赖帧，并同步解码配置。等待发送的视频连续 8 秒等不到必要的回执时进入短断恢复流程。静止且无待发送画面时不因缺少回执断开。旧浏览器不回执时继续使用兼容模式，新浏览器遇到旧网关也不发回执。

同时收到 `frameSync: "probe-v1"` 和 `flowControl: "ack-v1"` 时，画面延迟超过 3 秒会暂停输入，允许在原连接内追帧至多 4.5 秒。绘制追到最后一帧仍显示滞后时，浏览器可发送 `{"type":"videoProbe","id":1,"count":12,"displayVersion":1}`。仅当显示代匹配、发出的帧与回执数均为指定帧号、无排队或待写画面、最后一帧到达网关时的额外延迟小于 500 毫秒时，网关才返回同编号的 `videoCurrent`。浏览器再次核对显示代、已绘制帧及探测编号，并要求往返小于 500 毫秒。探测不续期，不将静默视作追帧成功。旧网关仍使用原有 1.5 秒恢复时限。

### 助手上传与弱网恢复

助手持续读出采集数据，写网阻塞时保留最新的可解码画面。收到新关键帧才替换旧的待发依赖帧，保留尚未发送的编码配置，旋转时清空旧画面。队列有 128 个包和 8 MiB 两个硬上限，无法保留完整依赖链时停止会话。正常采集长边至多 832 像素、16 fps、目标 560 kbps。同一会话短时间内恢复时使用长边至多 672 像素、12 fps、目标 320 kbps。新会话恢复正常配置。

已绑定的视频通道写入发生网络错误，且租约、设备与本机控制仍然有效时，助手可通过已认证主通道发送 `{"type":"close","sid":"…","streamId":"…","reason":"network"}`。仅在报告与视频通道实际断开相符、主通道凭据、设备路由、操作权限及租约复核均通过时，网关才按 1001 进入原有的 15 秒恢复期。浏览器必须重新取票。旧助手、设备读取失败、主动停止、权限失效或孤立的断开码不会触发这条恢复路径。本机主动断开后，助手在内存中保留 90 秒的停止记录，拒绝旧会话重新接入。

### 排查延迟

1. 助手在会话结束时汇总视频写入量、关键帧、跳过的过期包和最长成功写入耗时。写入成功只表示本地网络栈接受了数据。网关日志中 `node_upload_network` 表示写网中断后允许恢复，`upload_recovery_denied` 表示复核未通过。
2. 网关按同一次连接的 `attempt` 关联 `device_relay` 与 `device_flow`。对照 `upload_peak_ms`（采集到网关的相对延迟峰值）、`ack_peak_ms`（网关发帧至收到浏览器回执的峰值）、`slow_acks`（超过 200 毫秒的回执数）、`confirmed`（网关发出的末帧确认次数）、`dropped` 与 `inflight_peak`。旧版无回执时，不能将回执耗时 0 解释为零延迟。
3. 浏览器连接详情显示最近绘制帧相对本段最低延迟的增量。该值包含传输与解码变化，不等于绝对端到端耗时。画面静止时应结合上次画面更新时间判断。
