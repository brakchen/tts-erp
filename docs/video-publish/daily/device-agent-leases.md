# 设备助手的 ERP 远控租约

旧桥接沿用 TTS_ERP_DEVICE_BRIDGE_URL 和 TTS_ERP_DEVICE_BRIDGE_SECRET。新路径使用独立的 TTS_ERP_DEVICE_AGENT_GATEWAY_URL，值为完整 WSS 查看器地址，例如 wss://erp.example.invalid/tts/v2/device-agents/viewer。不得附带用户信息、查询或片段。网关未就绪时不要启用路由。

原有 daily-video 页面权限、读写角色和 Cookie CSRF 校验继续生效。设备序列号、事件和资源入口统一经过设备锁。新路径再检查绑定、店铺授权、节点凭证、观测、策略及通道。force 仅可替换占用。没有新表或权限项，使用 0123_device_routes 的可空租约字段，旧行维持空值。

新路径返回 transport=agent-stream-v1、gatewayUrl、ticket、ticketExpiresAt、expiresAt、deviceSerial、sessionId、generation、mode 和 automationBusy。一次性票据最多 30 秒，不超过租约。仅在查看器第一帧发送，不进 URL、日志或持久存储。数据库只保存带用途前缀的摘要。刷新票不延长租约。心跳每 20 秒，租约 90 秒，到期须重新申请。释放携带同一序列号和代次，迟到释放返回 released=false。抢占和释放事件随事务提交后可见，旧桥接的批量关闭接口不用于新路由。

### 2.0.8 会话兼容
节点按硬件序列号独立保留会话。status.sessions 返回 sid、serial、actor，旧 activeSession 字段表示其中一条。新网关在 ready 附加数据库 serverTime，节点以发出 hello 的单调时刻为保守基准换算 leaseUntil。旧网关没有该字段时沿用本地时钟。节点开流失败可沿信令返回带 streamId、sid 的 close，网关校验节点及当前通道后关闭该流。应先更新网关再更新客户端。

启动阶段异常断网 1001、1006 可保留 15 秒重连，主动关闭仍释放。已经建立的会话复核和续租允许同一指派、已确认和当前有效发布均允许远控且仅涉及周期的变更，拒绝回执、来源失效、禁控仍阻断。新授权和换票仍校验完整目标版本及回执。

### 键盘与文字输入

查看器输入沿用递增 seq、单写者和当前租约。除触控外，key 仅接受返回、主页、最近任务以及明确的编辑/导航白名单；text 正文为 1–300 个 Unicode 码点且不含 NUL 或孤立代理码点。agent 将 text 编为 scrcpy 3.3.3 的 inject-text 报文，键名映射为固定 Android keycode 的 down/up 对。前端对更长文本按 300 码点顺序分片，输入法组合期间不发送，候选上屏后才提交。
