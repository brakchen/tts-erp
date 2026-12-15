# 安卓设备助手专用入口

独立 ASGI 应用为 tts_erp_v2.device_agents.app:app。默认关闭，只有 TTS_ERP_DEVICE_AGENTS_ENABLED=1 启用。单 worker，专属可信 TLS 反代，仅允许已登记精确路径。必须在代理侧禁记查询字符串、请求体和认证头，并从可信代理获取真实客户地址。禁止将 /v2/device-agents 整段转发到该应用。

POST /v2/device-agents/enroll 仅接受一次性码。JSON 为 requestId、installationId（规范 UUID）、code、os（windows 或 linux）、agentVersion、tokenHash（节点本地生成令牌的带用途 SHA256 小写摘要）。成功 201 返回 agentId、displayName、credentialExpiresAt。原始请求在授权有效期内可重试，其他安装或凭证不匹配返回 401。ERP 会话及 API Key 不可用于兑换。节点令牌 90 天到期。

单请求最大 256 KiB。单进程滑动窗口每分钟配对 IP 30 次、注册码摘要 10 次，认证后节点 180 次。超过返回 429 与 Retry-After。错误只返回 detail.code，通过 x-request-id 关联。回退关闭独立入口并保留身份记录。
