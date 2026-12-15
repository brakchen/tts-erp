# 安卓设备助手专用入口

独立 ASGI 应用为 tts_erp_v2.device_agents.app:app。默认关闭，只有 TTS_ERP_DEVICE_AGENTS_ENABLED=1 启用。单 worker，专属可信 TLS 反代，仅允许已登记精确路径。必须在代理侧禁记查询字符串、请求体和认证头，并从可信代理获取真实客户地址。禁止将 /v2/device-agents 整段转发到该应用。

POST /v2/device-agents/enroll 仅接受一次性码。JSON 为 requestId、installationId（规范 UUID）、code、os（windows 或 linux）、agentVersion、tokenHash（节点本地生成令牌的带用途 SHA256 小写摘要）。成功 201 返回 agentId、displayName、credentialExpiresAt。原始请求在授权有效期内可重试，其他安装或凭证不匹配返回 401。ERP 会话及 API Key 不可用于兑换。节点令牌 90 天到期。

单请求最大 256 KiB。单进程滑动窗口每分钟配对 IP 30 次、注册码摘要 10 次，认证后节点 180 次。超过返回 429 与 Retry-After。错误只返回 detail.code，通过 x-request-id 关联。回退关闭独立入口并保留身份记录。

## 启动和换证

节点接口均使用 Authorization Bearer，不接受 ERP 会话或 API Key。POST /v2/device-agents/me/boots 提交 requestId 和 installationId，返回 epoch、serverTime。新进程新建请求号，网络重试沿用原号，过期进程不得抢回代次。

POST /v2/device-agents/me/credentials/rotate 提交 requestId 和 newTokenHash，返回 credentialExpiresAt。先安全暂存新令牌。响应丢失时用新令牌核对身份，确认未切换后才用旧令牌重试。旧凭证一经换出不可复用。

管理员在 ERP 入口 POST /v2/device-agents/{agentId}/revoke，提交 requestId 和 reason 原因码。保留主机和审计，关闭凭证和通道，写入一次 revoked 事件。实际网关断流由网关接入后验证。

## 全量心跳

POST /v2/device-agents/me/heartbeat 需要有效节点 Bearer。提交 requestId、epoch、seq、os、agentVersion、localRemoteAllowed、appliedVersion 与 scan。成功时 scan 为 ok，devices 为 0 至 200 个唯一硬件序列号的完整列表，每项包含 deviceSerial、adbState、remoteAllowed。无线连接地址不作为设备标识。缺席只影响该节点。失败时 scan 为 error，只附 reasonCode，不附 devices，不延长设备观测时间。旧 device-presence 的空数组规则不变。

响应包含 epoch、acceptedSeq、serverTime、targetVersion、syncRequired。重试保留原正文，完全相同的最后一笔返回原响应。STALE_EPOCH 需停止旧实例，STALE_SEQ 和 SEQ_CONFLICT 不得覆盖既有状态。心跳的 appliedVersion 仅作同步提示依据，不能充当配置回执。
