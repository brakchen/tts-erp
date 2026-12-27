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

新版网关在 scan 为 ok 时返回可选的 `deviceRoutes`，键只包含本次快照中的设备序列号，空快照返回空对象。扫描失败或旧网关可省略此字段，此时助手不沿用旧归属。值为 active（已归属本机）、pending（等待归属或绑定版本更新）、legacy（登记为旧桥接）、conflict（归属冲突）、disabled（绑定或归属已停用）、other_host（已归属其他主机）或 unconfirmed（未确认绑定或店铺授权）。未授权、已删除、未绑定均返回 unconfirmed，不返回其他主机或店铺信息。归属按本次提交时的记录判断，提交后的自动分配结果在后续心跳确认。active 只表示归属，发起远控仍须实时校验策略、设备状态、权限和占用。

## 自动归属与移机

心跳提交后自动建立首个远控归属。要求唯一在线来源、有效店铺绑定及授权范围、已生效的远控策略、本机和手机均允许、设备空闲且无在线旧桥接。已有归属不能由另一台主机自动接管。管理员在设备绑定页面权限下 GET /v2/device-agents（limit 1–100，默认 50，offset 从 0 开始）及 /{agentId}。仅返回本节点范围内已绑定设备的观测，按硬件串号匹配。PUT /{agentId}/routes/{serial} 携带 requestId、expectedBindingVersion、expectedGeneration、reason。首次代次为 0，成功后递增。移机先停止旧机纳管并释放占用，重新读取版本再审批。

管理员查看单台客户机详情时，`shopGrantCandidates` 单独列出该机缺少店铺授权的在线手机。仅返回串号、店铺主键和绑定版本。要求该机最近 90 秒内成功扫描、手机出现在当前完整快照且 ADB 已授权、绑定已启用、店铺具备有效的平台授权。候选不计入已授权设备数。

确认店铺和客户机后，管理员通过带 CSRF 请求头的 ERP 会话调用 `PUT /v2/device-agents/{agentId}/shop-grants/{serial}`，提交 `requestId`、`expectedShopPk` 和 `expectedBindingVersion`。该操作只增加一家店铺的授权，覆盖这台客户机上的该店其他手机。提交时再次核对在线状态和绑定，状态已变须刷新。实际新增时记录 `shop_granted` 审计事件，返回 `added: true`。同一请求重试返回原结果，新请求遇到已有授权返回 `added: false`。绑定和已有归属保持不变，下一次心跳按常规条件判断能否建立归属。

已有旧机迁入前由受控运维登记 blocked 状态。冲突不按最近心跳选择归属，保留原代次并禁控，仅原主机继续上报且满足接入条件时自动恢复。回退先禁新会话，停止流与租约，核实旧桥接、店铺、绑定和权限，再经独立审批登记 legacy、操作者、代次和审计事件。不得删除路由或将失败当作回退授权。

## 配置源和分发版本

服务器内置已发布的 device.agent.v1.auto_control。原 device.agent.v1.auto_default 仅用于上报。Token 注册与配对注册均自动指派此模板。升级时补齐未指派的有效主机，心跳和拉取也会补齐遗漏的主机。旧版初始默认指派迁移到自动远控模板，已修改的模板与自定义指派保持不变。默认 30 秒上报、60 秒拉取、开启远控。内置模板不能归档。升级只更新未修改的内置初始模板。若需自定义，使用 POST /v2/config/runtime/items 创建 device-agent-draft.json 中的草稿。按配置中心现有流程预览和发布。模板键仅可在 device.agent.v1 后追加点和 1–32 个小写字母、数字或下划线，Schema 固定。管理员 PUT /v2/device-agents/{agentId}/policy，提交 requestId、sourceKey、expectedAssignmentVersion，使用客户机详情返回的 assignmentVersion，自动指派后通常为 1。返回 assignmentVersion 和 targetVersion。发布、归档时即时暂停远控资格，心跳或拉取时按当前发布源生成不可变分发记录。还原历史内容也会增加分发版本。

## 节点配置

GET /v2/device-agents/me/config 仅返回 items 下的 device.agent.v1，包含 version 和 payload。鉴权与源校验通过后，匹配本节点 ETag 的 If-None-Match 返回空 304，未发布或归档返回 404。POST /v2/device-agents/me/config-acks 提交 requestId、targetVersion、appliedVersion、result。applied 要求版本相等，rejected 附 reasonCode 并保留旧版本。仅在实际运行参数切换完成后发送成功。200 表示收到回执。管理数据 lastAppliedAt 记录当前已应用版本的首次成功时间。

### 2.0.12 首次连接
客户端一次调用 POST /v2/device-agents/register，使用有效的 ERP API Token（Bearer，最低权限为 `readwrite`，`admin` 也可使用）。只读 Token 和登录会话不能注册。注册请求发送 requestId、installationId、displayName、os、agentVersion、tokenHash。服务端取当前 Token 的 seller 授权与 ERP 可用店铺的交集，保存为该主机的授权范围。没有可用店铺时返回 403。手机与店铺绑定只在 ERP 后台管理。首次授权以注册时为准，后续不保存 ERP API Token，也不会在重试时自动扩大授权。旧客户端仍可使用 GET /v2/device-agents/register/shops（同样要求读写或管理员 API Token），并在 POST 中传入非空 shopPks 子集。201 返回 agentId、displayName、credentialExpiresAt。同账号同请求相同内容可重试，冲突或已撤销返回 409。节点独立令牌由客户端生成，只上传摘要。新路径不发注册码，旧 /enroll 与 /enrollments 保留兼容。反向代理将 register 及子路径交给 ERP 管理服务。
