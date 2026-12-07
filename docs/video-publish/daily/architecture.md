# 每日发布控制系统

本模块位于 `tts_erp_v2/publishing/daily/`。素材留在发布机磁盘上，系统**不保存计划**：PostgreSQL 记录设备租约、发送占位（`(日期, 店铺, 视频 hash)`）、发送事实、动作、资源占用、执行会话、人工阻塞和通知。Windows 上的 runner 通过 API 领取设备租约并本地扫描目录；agent harness 负责定时唤醒。系统不需要一直保留原模型会话。

## 领域与复用

| 范围 | 实现 |
|---|---|
| 原有手动单条发布 | `publishing/` 原有 Artemis 工作流，人工确认、手动重试语义保留 |
| 每日控制 | 独立 `publishing.daily_*` 表和 `/v2/daily-video` 路由 |
| 身份、角色、CSRF | 复用 `access`、`accounts`、`api.deps` |
| 设备互斥 | 两个发布域共同持有原有设备事务 advisory lock，检查每日租约/hold 与手动 running/清理占用 |
| 页面 | 复用 AppShell、HeroUI、读请求生命周期；写请求结果不确定时先查询原对象 |
| 配置、秘密 | 复用运行配置发布版本和 `secret://` 引用；只有通知消费者经 token_service 解密 |
| 手机、挂链 | 固定动作适配器与已有单视频操作，执行前输入校验和步骤许可；不开放任意 shell/JS API |

## 真相源与协议

同一 `workflowKey + businessDate` 只有一个根批次：runner 启动时宣告当天（`selfReported=true`），重复宣告不会创建第二个；只有带该标记的批次才会派生发布运行，历史冻结批次不受影响。批次不携带计划：视频在发送前才登记，登记身份是 `(日期, 店铺, 视频 hash)`；同一 hash 的第二次登记不会产生第二次发布。截止或跨日不创建新的“待发副本”。历史冻结计划不再有独立表（`daily_store_plans` 已在 0096 删除），不参与新流程。

发布提交和平台核实分开；挂链创建和读回核实分开；音乐质量和收尾分开。异常/未完成项保持在分母。三轮补发预算写入原批次/设备的恢复记录，仅针对有明确未提交证据的缺项。租约到期不是手机空闲证明；未知提交只进入核验。

挂链与发布彻底解耦：本模块只做发布、核验与收尾，不包含任何挂链阶段或动作；挂链由独立链路处理。各机发送与核验落定后派 `closeout_device`。

首版仅接受 `policyVersion=v1`，不把任意版本名称解释成新规则。新素材生成逐视频稳定 `publicationMarker` 并追加到冻结文案；只读作品池用精确标识、提交窗口和唯一候选建立作品归属（标识是逐视频随机标记，账号不作为身份维度）。旧批次缺少该标识时保留未知，不能按商品或日期猜配并自动补发。清单预览会展示最终文案。

批次只做发布、核验与设备收尾；有失败/未知项时保持 `publishing` 并在截止后收口，全部落定才进入 `complete`。结果未知、仍在途或有 hold 时不能用“完成”跳过恢复。

注册执行会话前，管理员必须授予 principal 的资源、店铺和操作范围。`GET /me` 返回该 principal 的稳定 actor 标识。客户端注册声明必须全部属于持久授权的子集；任一资源、店铺或操作越界都会被拒绝，不会静默取交集。会话 token 存 hash；executor 请求必须同时带执行会话身份、token 与当前 generation。服务端冻结输入 hash、controlVersion、步骤许可。客户端在不可逆动作前持久化 journal；重启后先同步事实。

资源租约有效期只由服务器决定。模型失联、旧 owner 回报、网络超时均不能无证据产生新的发布动作。API 的“已受理”不等于平台已发布；手机界面可提交 published_verified 观察，但缺少平台作品 ID 时服务端仍保留身份未确认，等待精确标记扫描，不能直接挂链或计为全部完成。

## 领取并发模型

领取不使用全局锁。三层各自独立：

| 层 | 保护 | 机制 |
|---|---|---|
| 动作 | 一条动作只属于一个会话 | 条件 `UPDATE ... WHERE status='queued'` + `uq_daily_session_active_slot` 唯一索引；冲突方换下一个候选 |
| 资源 | 一台设备同一时刻一个动作 | 逐 key 条件 `UPDATE ... WHERE state='idle'`，按 key 排序避免交叉加锁；设备槽用 `pg_try_advisory_xact_lock` |
| 批次 | 阶段推进 | 批次级 advisory lock（`daily:batch:<id>`），`_expire` 与 `_advance` 都在其内 |

一次领取最多扫描 32 个候选，全部输给并发时返回 `CLAIM_CONTENTION` 与 `retryAfterSeconds=1`，客户端立即重领。

所有命令按同一总序加锁，避免死锁：**批次 advisory 锁 → 动作行 → 资源行（按 key 排序）**。凡是同时需要批次锁和动作/资源的命令（`finish`、`append_events`、`_expire`、`pause/resume/void`）都先取批次锁；`claim` 只取动作行与资源行，且设备槽用 try-lock 不等待，因此不会与批次锁持有者形成环。API 层的 `40P01` 重放只是兜底，不是机制。竞态用提交前补偿堵住：`authorize_step('submit')` 会重新校验店铺预检、发布窗口和 hold，这是真正的不可逆点。

审计事件先写 `publishing.daily_event_outbox`（业务事务不拿事件锁），提交后由 `drain_events` 在全局事件锁内分配顺序 id 写入 `daily_events`；因此 `GET /events?cursor=` 的契约不变。客户端事件与通知事件仍同步写入。`_expire` 与截止取消使用条件更新，避免覆盖并发完成的结果。

## 验证码交互

1. 执行器上报验证码及证据，服务端在同一事务写持久 hold 和通知事件。
2. 该手机不再领取发布、切账号、清理或强停动作。退出模型不解除 hold。
3. 页面“已接手”只记录知晓；人工在手机处理。
4. 页面确认已停止手工操作，提交 `controlReturned:true` 请求复查。
5. harness 下次唤醒的新/旧模型均可领取 `verify_human_resolution`。
6. 复查成功只解除匹配 incident；其他人工/批次/资源阻塞继续生效。复查失败重新等待人工。

Webhook 是通知渠道，不是远程解锁命令。页面链接的 GET 请求没有写副作用。

## API

所有 cookie 写请求需 `X-Requested-With: tts-erp`。读操作 readonly，普通命令 readwrite；executor grant 和孤儿动作人工协调同样 readwrite。页面另受 `page:daily-video` 控制，初始仅授予 admin；`/device-bindings*` 管理 API 与其管理页受 `page:daily-video-devices` 控制，同样初始仅授予 admin。

用户明确将规划/执行凭据的独立权限隔离延期，本轮不实现这一项。当前 `executor grant` 约束执行会话声明、资源、店铺及动作范围；现有 Bearer/API key 仍按通用角色授权，有 readwrite 的同一 principal 可能同时调用 preview/建批等普通命令。规划与执行分入口、分配置是操作职责约定，不能宣称“执行凭据无法建批”。`sessionToken` 不是独立的 HTTP 身份；持有客户端的 API 凭据仍应按它的实际角色保护。

| 路由（前缀 `/v2/daily-video`） | 用途 |
|---|---|
| POST `/executor/actions/<runId>/publication` | 发送前占位；返回已租约的 `publish_one` 或 `posted`/`pending`/`failed_limit` |
| POST `/plans/preview`、`/batches` | 历史兼容：校验清单并幂等创建冻结批次；新流程不使用 |
| GET `/batches`、`/batches/{id}`、`/batches/{id}/videos` | 分页查询批次与逐视频事实 |
| POST `/batches/{id}/pause`、`/resume` | 带 expectedVersion 的范围控制 |
| POST `/batches/{id}/void` | 作废零提交批次（软删除）：队列动作取消、过期租约先转 orphaned 保留证据；已作废批次退出列表、领取与当日根批次唯一性，同日可重建 |
| GET `/holds`、`/holds/{id}`、`/resources` | 人工待办、占用与通知状态 |
| POST `/holds/{id}/ack`、`/request-recheck` | 知晓和交还后复查两个不同动作 |
| POST `/executor/sessions`、`/executor/claim` | 注册、按授权范围领取下一动作；无可领动作时 `claim` 仍返回 `wait`，并用 `reason` 与 `blocked[]` 说明原因（资源隔离、店级预检未过、人工暂停、窗口关闭、设备被占用）；确实没有工作时 `reason` 为 `NO_ELIGIBLE_WORK` |
| POST `/executor/actions/{id}/heartbeat`、`/authorize-step`、`/events`、`/finish` | 续租、步骤许可、证据与结果 |
| GET `/executor/actions/{id}` | 查询原动作；token 放 `X-Daily-Session-Token` header，不能放 URL |
| GET `/events` | 游标读取事件，不能以 memory 代替 |
| GET/POST `/executor-grants` | 管理员维护执行授权和版本；`device:<serial>` 资源必须绑定到 shopPks 内的店铺 |
| GET `/device-bindings`、PUT `/device-bindings/{serial}`、POST `/device-bindings/batch-delete` | 店铺↔店机权威绑定（readonly 读 / readwrite 写）；批量删除为软删除 |
| POST `/actions/{id}/reconcile` | 人工确认旧执行者停止、无在途动作且交还设备后协调隔离；提交结果仍只核验 |
| GET `/controls`、POST `/controls/pause`、`/controls/resume` | 管理员按 global/shop/device 暂停；解除指定暂停不解除验证码或其他阻塞 |

命令携带稳定 `requestId`；重试同一个 HTTP 请求保留该 ID。设备动作不因 HTTP 重试而再次发生。429 按 Retry-After；断线、5xx 或响应丢失查询原对象。令牌、文件内容和 webhook 地址不写入错误响应。

## 批次作废（软删除）

`POST /batches/{id}/void`（readwrite，`expectedVersion` 乐观锁 + 幂等 `requestId`）把 `deleted_at` 写到批次上：行与事件保留审计，但批次退出列表、领取、范围控制和 operations 探针，当日的 `(workflowKey, businessDate)` 根批次唯一性也随之释放（部分唯一索引 `WHERE deleted_at IS NULL`），同日可以重新建批。作废旧动作时先把过期租约按 `_expire` 语义转 orphaned，再取消全部 queued 动作；存在已提交视频（`submitted_at` 非空，`BATCH_HAS_SUBMISSIONS`）或未过期在途动作（`BATCH_HAS_ACTIVE_ACTIONS`）的批次拒绝作废——有提交证据的台账不能离开活跃视图。

## 设备绑定

`publishing.daily_device_bindings` 是店铺↔店机绑定的服务端权威表：`device_serial` 只接受硬件序列号（`ro.serialno`），不接受设备恰好应答的网络地址；一店多机（`shop_pk + machine_index` 唯一），一台设备同一时刻只绑定一个店铺。换绑、停用（`enabled=false`）与批量删除都走版本化写入，不物理删除：删除写 `deleted_at` 并同时置 `enabled=false`，行与审计保留，但立即退出列表、准入与机号占用（唯一性改为 `WHERE deleted_at IS NULL` 的部分唯一索引），每行写 `device.binding_deleted` 事件；同一序列号之后再次 PUT 会复活该行（`expectedVersion: 0` 视为新建，`version` 继续递增）。换绑与删除都不影响已冻结批次的 snapshot。

准入是 fail-closed：领取时只为本会话声明、且已绑定启用的 `device:<serial>` 建当天工作；发布前占位要求视频的 `deviceSerial` 与租约设备一致（`DEVICE_IDENTITY_MISMATCH`）。`POST /executor-grants` 校验 `device:<serial>` 资源的绑定店铺属于 `shopPks`（`GRANT_SCOPE_INCONSISTENT`）。绑定表为空即全部拒绝，上线顺序必须是先建表、录入绑定，再依赖该校验。节点侧不再自维护绑定真相源；`node_setup` 与旧执行器的本地素材目录标记校验保留，绑定数据以后端为准。绑定行附带店铺别名 `shopAlias`（`commerce.shops.shop_alias`），节点侧的素材目录标记校验据此解析店号，不再维护本地序列号↔店铺表；别名解析不出店号时该校验拒绝执行。日常维护走"设备绑定"管理页（`/v2/pages/daily-video-devices`，权限点 `page:daily-video-devices`）：列表、新增、改绑、停用/启用与批量软删除都调用同一组 `/device-bindings` API，停用即解绑。

## 通知进程

运行入口：`python -m tts_erp_v2.publishing.daily.notifications`；`--once` 执行一次有界扫描，适合服务计时器。它独立于模型启动，使用现有服务数据库/加密配置。该进程应由部署环境托管，而不是在 API 多进程 lifespan 中重复启动。

运行配置键 `publishing.daily_notifications.v1`，结构示例见 [notification-config.example.json](notification-config.example.json)。在现有“运行配置”页面创建、校验并发布。Webhook URL、通用渠道的 Authorization、飞书可选签名密钥分别建 secret，只填引用。默认不建立实际渠道。

每个事件/渠道生成唯一 outbox。失败采用有界退避，超过 maxAttempts 显示 failed；进程崩溃可重领发送记录。采用至少一次投递：generic 接收端按 `X-Event-Id` 去重；飞书没有此去重承诺，超时或崩溃后重试可能重复，正文保留事件/待办 ID。渠道停用会停止排队通知，已送出的网络请求不能召回。未配置事件保留并每分钟重试展开；接手后停止 reminder，已解除后抑制过时 required。

目标限定 HTTPS/443、精确 allowedHosts 和公网 IP。实际连接使用已检查的 IP，TLS 仍校验原 hostname，禁止跳转。秘密不出现在 outbox 或日志；排队后的 secret fingerprint 改变会失败，避免静默改投目标。更新渠道配置不会改变已排队通知的目标快照。

`format=generic`（省略 format 时默认）保持通用合同：`Content-Type: application/json`，稳定 `X-Event-Id=<event.id>:<channel.id>`，可选 Authorization 来自 secret。接收端持久去重并接受后返回 2xx，不解释供应商业务码。

`format=feishu` 使用自定义机器人的 `msg_type=text/content.text`。目标必须是 `https://open.feishu.cn/open-apis/bot/v2/hook/<key>`，allowedHosts 只能是 `open.feishu.cn`；不允许附加 query、其他 API 路径或 Authorization。可选 `signingSecretRef` 加入冻结 fingerprint；每次实际发送按秒生成 timestamp，使用 `timestamp + 换行 + secret` 作 HMAC-SHA256 key、空消息作输入，再 Base64 编码到 sign。HTTP 2xx 且 JSON code 为整数 0 才确认接受；StatusCode 不参与判断，缺字段、畸形/过大回执、非零业务码和重定向都失败，错误不带原始响应。

飞书正文限制 20 KiB、读取回执限制 16 KiB。复用 PostgreSQL 事务 advisory lock 按冻结 URL 指纹串行准入，距同指纹最近 last_attempt_at 至少 650 ms；同 URL 的不同 secret 引用/渠道共享间隔。等待只更新 next_attempt_at，不消耗 attempt；提交发送租约后才连接网络，不持锁跨网络。该准入控制覆盖本模块消费者，不能限制其他程序直接调用同一机器人；飞书限频业务码仍进入既有有界重试。

`publicBaseUrl` 必须是 HTTPS，可含 `/tts`；最终绝对只读待办链接随 outbox 冻结。两种渠道的投递成功都不表示用户已读/已处理，不能解除 hold。更换群目标不会重写旧 outbox；安全迁移流程见 [operations.md](operations.md#通知与运行配置)。

协议依据为[飞书自定义机器人官方指南](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot)。已检索仓库、[官方 Python SDK](https://github.com/larksuite/oapi-sdk-python)及 [lark-oapi PyPI](https://pypi.org/project/lark-oapi/)；本功能只有小型 JSON/HMAC 协议，复用现有 pinned HTTPS 与 Python 标准库（PSF），不增加 SDK/第三方依赖或第二套凭据体系。

## 只读运维观察

`operations.operations_status(session, thresholds, ...)` 只聚合台账、资源和当前授权会话，并复用 `notifications.notification_status(session)`。模块 CLI 在 PostgreSQL `REPEATABLE READ, READ ONLY` 事务内运行，不持有发布锁、不调用 `_advance`、`claim`、reconcile 或通知发送。它与业务推进服务分开；监控故障不会成为发布动作。

通知和资源观察为全局；动作、批次及其 hold 可按显式 workflow/date 限定。未建批检查只在调用者同时提供 workflow/date 时启用。执行者活性要求最近接触的会话覆盖该动作的全部资源、店铺和操作，并且 grant 仍有效；新 claim 请求及心跳更新接触时间，缓存 requestId 重放不能充当新的轮询。缺少近期接触不等于进程死亡，近期接触也不等于设备可用或该动作已具备执行条件。

四类年龄阈值由调用者明确配置；lease 是否过期仍使用数据库原始期限。进程健康另外依靠通知 worker 的原子 health file 和宿主管理器。检查输出不含账号、设备原序列号、正文、token、endpoint 或原始错误。命令、退出码及故障处置见 [operations.md](operations.md#只读健康检查与预检)。

## 验收与切换

代码、隔离验证、Windows 只读检查、受控真机发布、生产上线是不同状态。开发测试不发送实际 webhook、不操作真实手机，不迁移生产数据库。

目标迁移 head 为 `0079_daily_ads_merge`，合并既有广告链与每日发布链；生产迁移及重启由部署流水线自动执行（正向部署时重启服务前 `alembic upgrade head`）。切换顺序、按天扩大范围、记录项与回退操作见 [rollout.md](rollout.md)。切流前的查询或 dry-run 不得携带 live 执行参数。旧 cron 禁用保留历史，不能与新 skill 同时直接操作手机。

回退先停止新领取、核对在途与 hold，保留数据库证据和补发预算。禁止通过删表、重建当天批次或重开旧 cron 从头发布来回退。新迁移 downgrade 故意拒绝自动删除控制台账。

每日入口 prompt 和 memory 迁移见 [instruction-migration.md](instruction-migration.md)；执行 skill 的安装与适配要求见 [skill-integration.md](skill-integration.md)。
