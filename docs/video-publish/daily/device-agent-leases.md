# 设备助手的 ERP 远控租约

旧桥接沿用 TTS_ERP_DEVICE_BRIDGE_URL 和 TTS_ERP_DEVICE_BRIDGE_SECRET。新路径使用独立的 TTS_ERP_DEVICE_AGENT_GATEWAY_URL，值为完整 WSS 查看器地址，例如 wss://erp.example.invalid/tts/v2/device-agents/viewer。不得附带用户信息、查询或片段。网关未就绪时不要启用路由。

原有 daily-video 页面权限、读写角色和 Cookie CSRF 校验继续生效。设备序列号、事件和资源入口统一经过设备锁。新路径再检查绑定、店铺授权、节点凭证、观测、策略及通道。force 仅可替换占用。没有新表或权限项，使用 0123_device_routes 的可空租约字段，旧行维持空值。

新路径返回 transport=agent-stream-v1、gatewayUrl、ticket、ticketExpiresAt、expiresAt、deviceSerial、sessionId、generation、mode 和 automationBusy。一次性票据最多 30 秒，不超过租约。仅在查看器第一帧发送，不进 URL、日志或持久存储。数据库只保存带用途前缀的摘要。刷新票不延长租约。心跳每 20 秒，租约 90 秒，到期须重新申请。释放携带同一序列号和代次，迟到释放返回 released=false。抢占和释放事件随事务提交后可见，旧桥接的批量关闭接口不用于新路由。
