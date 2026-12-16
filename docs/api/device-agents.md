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
