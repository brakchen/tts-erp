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

网关收到首个有效回执后限制在途视频量，最多 8 帧或 96 KiB。超过字节预算的单帧可以独占窗口。出现积压时，只在新关键帧到达后替换尚未发出的依赖帧，并同步解码配置。等待发送的视频连续 8 秒等不到必要的回执时进入短断恢复流程。静止且无待发送画面时不因缺少回执断开。旧浏览器不回执时继续使用兼容模式，新浏览器遇到旧网关也不发回执。

### 排查延迟

1. 助手在会话结束时汇总视频写入量、关键帧和最长写入耗时。写入成功只表示本地网络栈接受了数据。
2. 网关按同一次连接的 `attempt` 关联 `device_relay` 与 `device_flow`。对照 `upload_peak_ms`（采集到网关的相对延迟峰值）、`ack_peak_ms`（网关发帧至收到浏览器回执的峰值）、`dropped` 与 `inflight_peak`。旧版无回执时，不能将回执耗时 0 解释为零延迟。
3. 浏览器连接详情显示最近绘制帧相对本段最低延迟的增量。该值包含传输与解码变化，不等于绝对端到端耗时。画面静止时应结合上次画面更新时间判断。
