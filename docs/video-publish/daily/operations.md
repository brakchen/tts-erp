# 每日视频任务：页面与人工操作

本页说明每日批次的查看、暂停及验证码处理。每日任务台账独立于原手工单条视频发布合同：该手工子系统已下线，每日任务不继承其人工确认成功、手动重试或提交后不可取消的语义。

## 入口与日常查看

每日页面为 `/v2/pages/daily-video`，数据接口统一在 `/v2/daily-video`。页面接线和授权以服务端页面目录为准；前端实现位于 `frontend/src/pages/daily-video/`。

进入页面后依次可见：

1. **需要人工处理**：持续展示手机验证码待办、接手/检查进度和通知投递状态。
2. **每日批次**：按状态筛选并分页查看业务日期、店铺、发布进度及设备收尾。
3. **设备状态**：展示当前任务、占用/暂停原因、执行者最近在线和收尾结果。

打开批次详情可查看发送明细。视频明细分页不会改变批次总数；已登记、发送中、提交、平台确认、失败/受阻/未知、音乐异常和音乐待确认均使用服务器统计。页面不会用已加载行数推算完成情况。

自动刷新默认为开，每次响应结束5秒后读取；页面隐藏时暂停。也可关闭自动刷新后点“立即刷新”。读取失败会显示错误，不能把错误当成“没有任务”。记录缺失或没有权限时不会展示旧记录为当前事实。

## 状态如何理解

| 显示项 | 含义 |
|---|---|
| 已提交 | 已发生提交尝试，不代表平台确认存在 |
| 提交待确认 | 保留原提交身份继续核验，不是自动重发的许可 |
| 平台已确认 | 服务端已收录发布核验事实 |
| 音乐异常 / 待确认 | 与平台发布状态分别记录；不因原声异常重新投稿 |
| 设备收尾 | 单独记录恢复设置、退出应用及熄屏等规定动作；批次结束不能代替收尾证据 |
| 部分完成 / 待人工 / 等待执行者 | 均不能解释为全部完成 |

完成结论由服务端规则决定。页面保留服务端状态文字，不用“已提交=计划数”推导完成。设备收尾尚未排队时也不能显示已完成。

## 暂停和继续

只有服务端 `allowedActions` 提供暂停/继续且当前用户有写入能力时，按钮才可操作。服务端会再次校验权限、版本和当前状态。

“暂停此批次”只作用于该每日批次。请求受理与实际暂停是不同状态；已经在途的操作仍需完成取证。它不会强制停止设备上已在执行的任务，也不能解除验证码等待。设备卡显示实际占用和暂停原因。

“继续此批次”只是控制请求，不承诺立刻执行。仍有验证码、用户暂停以外的阻断或没有执行者在线时，服务端仍会保持相应等待状态。

## 验证码必须人工处理

发现图形验证码后，设备保留现场，ERP持续显示待办。系统在等待期间不能自动破解、重启 TikTok、切换账号或通过收尾熄屏移走现场。执行skill退出或用户关闭页面不会解除持久等待。

两个操作含义不同：

- **我来处理**：记录有人接手，设备仍等待，不触发自动操作。
- **已处理，请检查**：先在手机完成验证，确认已停止手动操作并交还控制权，再提交检查请求。该按钮不直接解除等待，也不直接开始发布。弹窗确认后才发送 `controlReturned: true`，缺少明确交还时服务端拒绝请求。

检查请求由具备权限的执行者领取。没有执行者在线时，界面保持“等待检查/等待执行者”；不能因点击按钮就显示设备恢复。检查确认验证码消失、账号和在途提交状态有效后，系统再检查其他暂停、截止窗口及原提交事实，决定后续动作。

通知链接可使用 `?incidentId=<待办ID>` 打开人工待办详情。打开链接只是GET读取，不会接手、请求检查或解除等待。

## 通知与运行配置

页面“通知与运行配置”进入既有“基础设置 → 运行配置”。通知配置使用 `publishing.daily_notifications.v1`，沿用草稿、检查并发布、不可变版本及 `secret://` 引用；不要在普通配置、截图或会话里粘贴webhook明文。

人工状态与投递状态分别显示。通知“接收端已接受”不表示用户已读；通知失败、未配置或已停用也不会取消人工待办或放行设备。页面显示最近发送尝试、下一次尝试和最近接收时间。保存配置不自动发测试消息；测试发送必须由相应明确操作触发。

验证码渠道已选择飞书自定义机器人，代码提供 `format=feishu`；真实 webhook、签名安全设置、群接收与生产配置仍需受控验收。把群机器人 webhook 存入现有 secret，用 `urlRef` 引用；allowedHosts 固定为 `["open.feishu.cn"]`。开启飞书“签名校验”时，另建签名密钥 secret 并填 `signingSecretRef`；未开启时省略该字段。飞书渠道不使用 `authRef`。示例见 [notification-config.example.json](notification-config.example.json)，默认草稿仍 disabled，不包含真实地址或密钥。

示例 schema 使用现有运行配置验证器支持的子集，禁止未声明渠道字段和明文签名密钥，并始终要求 publicBaseUrl（disabled 草稿也一样）。正式保存前把示例 ERP 地址替换为真实 HTTPS 根地址与部署前缀；不要把文件外层的 channelExample/genericChannelExample 当作配置 payload，选择一个示例渠道放入 draftPayload.channels 后走原有检查与发布流程。

正文固定含“每日视频通知”、事件/待办编号、脱敏设备和带 `/tts` 前缀的 ERP 只读详情链接。若机器人启用关键词校验，可选择“每日视频通知”；若启用 IP 白名单，核对实际消费者出口公网 IP；签名校验需宿主时钟正确，签名使用秒级时间且每次实际重试重新生成。三种安全设置以飞书群配置为准，不通过代码自动关闭。

飞书必须同时满足 HTTP 2xx 和 JSON 整数 `code=0` 才显示已接受，旧 `StatusCode` 不作为替代。`FEISHU_SIGNATURE_REJECTED` 核对签名 secret/时钟，`FEISHU_IP_REJECTED` 核对出口白名单，`FEISHU_KEYWORD_REJECTED` 核对正文关键词；`FEISHU_RATE_LIMITED` 等非零业务码按原预算退避，不能把 HTTP 200 当成成功。缺少 code、畸形或超大 JSON 报 `FEISHU_RESPONSE_INVALID`/`WEBHOOK_RESPONSE_TOO_LARGE`，原始响应和 webhook 不进入日志。每次发送正文不超过 20 KiB，响应最多读取 16 KiB；正文不包含截图、素材路径、会话凭据或签名密钥。

消费者通过数据库共享目的地指纹节流：相同 webhook（即使使用不同 secret 引用/渠道）发送准入间隔至少 650 ms，等待不扣重试次数。官方上限为单机器人 5 次/秒、100 次/分钟；此限制不包含别的程序直接发消息。飞书没有承诺识别 `X-Event-Id` 去重，响应丢失或消费者崩溃后的重试可能重复；按正文事件编号识别同一通知，不再次处理已完成待办。只有服务端复查成功能解除匹配 hold。[官方协议](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot)

目标迁移需保留冻结语义：先停用旧 channel 并等待在途发送结束、待发送记录被抑制，再退役旧 URL/签名 secret；用新 secret 名称和新 channel ID 发布新目标。仅给同一 channel ID 换 urlRef 不会让旧 outbox 改投新群；直接改旧 secret 会使原 fingerprint 不匹配并失败。保留历史通知与失败，不重置预算或自动重放失败事件。通用接收端继续使用 `format=generic`（省略时也是 generic），要求它自行持久去重并以 2xx 接受；它不会自动变成飞书格式。

## 操作超时后的核对

页面所有写操作均只发送一次，并携带新的 `requestId` 与原对象 `rowVersion` 作为 `expectedVersion`。快速重复点击被拦截。服务器409冲突、网络中断、等待超时、5xx或成功响应格式不合法时，页面阻止继续写入并显示“查询当前事实”。

点击查询只读取原批次或原待办；取得有效且身份一致的响应后展示当前状态，再由用户决定下一步，不会自动重放原写请求。查询失败保持阻断；读取或刷新不能缩短服务端 `Retry-After` 冷却。

本地等待结束不等于服务端取消原操作。页面重开后先查看持久状态；不得为了消除提示而重新建立另一批次或绕行旧补发脚本。

## 开发与验收

合同和最小示例分别为 `frontend/src/pages/daily-video/contracts.ts`、`contract.example.json`；投影中的状态标签、计数、允许动作、掩码设备标识都由服务端提供。页面不接收执行租约、设备控制token或通知凭据。

交互测试覆盖：独立统计维度、分页游标、服务端允许动作/只读访问、接手与交还控制权、通知与人工状态分离、请求超时后只查询、重复点击、错误脱敏以及只读通知链接。验证只通过仓库[隔离测试入口](../../guides/agent-testing.md)，不能直接执行底层测试框架。

联调/浏览器验收还需确认：390/768/1440px无整页横向溢出，表格可独立滚动；真实长店名/文件名可读；键盘可进入/关闭弹窗且焦点返回；页面隐藏停止轮询；验证码待办在刷新和跨会话后仍保留；全部完成和部分完成由真实服务端投影驱动。前端源码、测试通过、部署完成与真实设备流程验证是不同交付阶段。

## 只读健康检查与预检

在已有 ERP 服务环境使用 `python -m tts_erp_v2.publishing.daily.operations`。它复用 `TTS_ERP_DB_URL` 和现有 Session 工厂，以 PostgreSQL 只读事务查询；不连接手机、紫鸟或 webhook，不推进批次，不解 hold，不回收租约、不重置通知预算。

下面的秒数仅为调用格式示例，部署者应按实际 harness 周期、单动作耗时和通知目标延迟选择并记录。阈值不从业务日期、memory 或历史日志自动推断。

```text
python -m tts_erp_v2.publishing.daily.operations --notification-age-seconds 300 --live-action-age-seconds 900 --queued-action-age-seconds 300 --executor-activity-age-seconds 180 --expected-head 0079_daily_ads_merge --require-notifications
```

首次规划应完成的时间之后，增加 `--workflow-key daily-video --business-date YYYY-MM-DD`，检查这个明确业务日的根批次。两个选项必须同时给；不提供时检查全部台账但不猜今天是否应该建批。通知和资源始终是全局观察，JSON 的 check.scope 明确标识。`--query-timeout-seconds` 默认 10，只限制每条数据库语句，数据库故障不回退到假“空结果”。

| 退出码 | 含义 | 监控动作 |
|---|---|---|
| 0 | 配置的观察项无告警 | 继续看业务页面；不代表发布完成、平台可达或全部设备可领取 |
| 1 | 台账或预检项需要关注 | 按 `checks[].code` 分流给下表，不自动调用恢复写操作 |
| 2 | 参数无效或检查不可用 | 检查调用参数、数据库连接/迁移/查询超时；不可当成没有任务 |

输出仅包含计数、时间、固定诊断码、所选范围和版本。缺少账号、正文、原序列号、端点和原始异常；凭据继续留在服务环境，不能放命令行、截图或告警消息。

| 诊断码 / 观察 | 解释与下一步 |
|---|---|
| `EXPECTED_BATCH_MISSING` | 指定 workflow/date 未建批。检查 runner 是否启动、设备绑定是否启用；新流程由第一台设备的领取动作建批，不能用旧 manifest 重建 |
| `QUEUED_WITHOUT_RECENT_COMPATIBLE_EXECUTOR` | 积压超过设定年龄，且没有近期接触、授权仍有效并覆盖完整资源/店铺/动作的会话。检查执行 harness、API 可达性、grant 与本地日志；不是进程死亡证明，也不代表队列项一定可执行 |
| `LIVE_ACTION_AGE_EXCEEDED` | leased 动作运行时间超过显式阈值；先查原 action/journal 及实际在途状态，不因耗时长重新发布 |
| `ACTION_LEASE_EXPIRED` / `RESOURCE_LEASE_EXPIRED` | 已记录租约过期或缺期限。期限到达不代表手机空闲；旧进程/平台请求未排除前继续保留证据和隔离 |
| `ACTION_RECONCILIATION_REQUIRED` / `RESOURCE_QUARANTINED` | 原动作或资源需要协调。先停该设备新领取、保留现场，人工确认旧执行者已停、无在途操作并交还控制后，使用既有 readwrite reconcile 合同；未知提交仍只核验 |
| `NOTIFICATION_FAILED` | 当前仍待人工、未接手且尚无后续有效投递覆盖的通知失败。看 ERP 的脱敏状态，核对接收端、secret 版本与配置；failed 不自动重放，不解除验证码待办。已解决、已接手或已被后续通知覆盖的历史失败保留在 counts.failed，不持续触发此告警 |
| `NOTIFICATION_DUE_AGE_EXCEEDED` | 到期可处理的通知积压超阈值；未来退避中的旧通知不会仅因创建时间早就误报。检查独立 worker 与接收端，不把下一次尝试时间提前 |
| `NOTIFICATION_SEND_LEASE_EXPIRED` | 通知消费者发送占用异常；按 worker 故障流程检查。已有消费者的恢复逻辑负责重领，探针不改状态 |
| `NOTIFICATION_UNCONFIGURED_AGE_EXCEEDED` / `NOTIFICATION_CHANNEL_UNAVAILABLE` | 事件长期未能配置渠道，或显式要求通知但配置缺失/无启用渠道。通过运行配置发布有效渠道；未选真实渠道时保持待配置 |
| `SCHEMA_HEAD_MISMATCH` | 实际迁移 head 与明确传入值不同；核对部署版本。迁移由部署流水线在正向部署时自动执行，探针不升级数据库 |
| `observations.openHolds` | 仍需人工或暂停的持久事实；不把接手当解决，也不因通知成功而解除 |

`notifications.notification_status(session)` 提供 outbox 各状态计数、到期/未配置的最早时间、过期发送租约及配置状态。通知 worker 的 `--health-file <私有路径>` 另原子记录 `heartbeatAt`、`lastSuccessAt`、`consecutiveFailures`、固定 `lastErrorCode` 及计数；PID 仅是诊断信息，旧文件不证明存活。持续 worker 要结合宿主管理器与心跳年龄；`--once`/timer 则结合最近触发与退出结果。台账探针刻意不把本机文件或 PID 当作跨机健康真相。

## 远程操控

验证码待办和设备状态卡片提供“远程操控”，在浏览器内直接触控手机。它只用于人工处理，不改变批次、租约或提交事实；设备有在途自动动作且没有人工待办时会被拒绝。安装、入口、安全边界和故障排查见 [device-control.md](device-control.md)。

## 日常值守与故障交接

每日先看明确业务日是否建批，再看已登记/已发/待确认/未知项、验证码待办、通知状态和设备收尾。执行唤醒、通知 worker 是两个独立运行点；批次由第一台设备的领取动作创建。任何一个进程退出都不能生成“全部完成”的结论。

异常期间保留 batchId、actionId、incidentId、核对时间及私有 journal 位置。需要跨机审阅时按 [证据归档合同](skill-integration.md#协议和恢复) 导出选定回执与批准附件，验证归档后交接；不复制含 session secret 的整份 journal。旧提交未知优先走核验，验证码优先走人工，恢复写操作仍由明确的服务端允许动作决定。

部署、旧 cron 退役、按天扩容与回退采用 [rollout.md](rollout.md)。本轮用户延期独立权限隔离，日常入口分工不是凭据不能越权建批的技术保证。

### 每日清单模式隔离

DAILY_INVENTORY_ENABLED 和 DAILY_INVENTORY_SUBMIT 默认关闭，仅值 1 表示开启，后者依赖前者。本阶段没有 v2 提交入口。旧建批接口不接受 executionMode。服务端依据已存 policy.executionMode 隔离新模式，旧命令冲突返回 409 EXECUTION_MODE_CONFLICT，旧执行器跳过新任务。关停时保留历史批次，禁止当日作废重建。

### 协调授权和业务日

仅管理员可另行授予 coordinate_daily 或 daily-shop:<shopPk>，禁止自授予。协调端用 Bearer 调用 GET /v2/daily-video/executor/day-context 和 POST /v2/daily-video/executor/days/begin，后者提交 requestId、businessDate、protocolVersion 数字 2 和 hostId。会话注册仍只上送一条具体 device:<serial>，并限定一个店。协调权限不可作为动作领取。

DAILY_INVENTORY_ENABLED 默认关闭。启用前明确设置 DAILY_INVENTORY_SHOPS（逗号分隔店主键）、DAILY_INVENTORY_TZ（IANA 时区）、DAILY_INVENTORY_START（当地 HH:MM），可选 DAILY_INVENTORY_STOP 提前截止，否则次日零点截止。上线前核对 day-context 店集合与配置全集，缺店先检查 grant。首次建批后冻结店范围和时段。同日已作废的旧批次若有任务或执行痕迹，拒绝切换。

### 清单写入

在 /v2/daily-video/executor/days/{batch_id}/shops/{shop_pk}/ 下依次 POST scan-start（expectedVersion）、inventory（attempt、schemaVersion=1、manifestHash、items），失败时 POST scan-failed（attempt、code）。每次均携带 requestId，重放保持请求体一致。服务端按规范 JSON 重算摘要，已冻结内容不可替换。DAILY_INVENTORY_MAX_BYTES 为解析后 JSON 大小上限，离线默认 1048576 字节，部署前与网关限制核对。超限 413，客户端需登记失败。重试间隔 30、120、300 秒，之后维持 300 秒直至截止。

### 手机 v2 适配

每机独立进程。仅通过 phone_api 协商 roster、switch_by_username、expected_identity、click_receipt、verify_by_run_id 版本 1。预检先 observe 再 roster，核对 ro.serialno 并记录屏幕设置，退出时验证设置、首页和熄屏。发布准备前须 ensure_account 复读。未通过独立指针评审前，当前子模块缺能力会拒绝新流程。

POST 同店路径 probes 携带 requestId、manifestHash。兼容主线使用 90 秒内 ADB 在线报告作为线索，预检等待 120 秒，无候选 30 秒后复查。运行主机需具备 precheck_device 与 publish_one 的设备授权。已领取动作到期不强制释放设备。

POST 同店路径 commit-plan 提交 requestId、manifestHash、probeRound。仍在预检或等待设备时不得在客户端生成分配。assigned 后只读取已冻结的 planHash 与设备快照。

v2 会话沿用 claim 与 heartbeat。每会话固定一个具体设备，领取时竞争设备资源，10 秒心跳，租约期限以服务端响应为准。控制被撤销或心跳失败后停止执行，禁止从其他会话重放点击。

v2 提交需同时开启两道开关，默认均关闭。按顺序记录 ensure_account、prepare 和 submit 的 observation。许可最长 5 秒，执行端预留 250 毫秒并在点击前复核心跳。进程重启或许可不确定时不重用。submitted_at 采用服务端收到可信点击回执的时间，不能作为作品确认凭证。

失联动作按原 actionId 对账。协调主体提交 executorStopped、noInFlight、controlReturned、原机序列号和 evidenceRefs，禁止仅按超时释放。核验必须有匹配运行、账号、标记、平台作品 ID 和证据引用；未能确认时保留待核，按 15、60、180 秒有界复查。

停用、改绑或删除后，已分配的设备当日阻断，即使重新绑定也不解除。ack 只记接手。交还后提交 request-recheck 时带 expectedVersion、controlReturned=true，观察当前账号并独立检查在途状态。远控不强占 v2 租约。

沿用 sweep_active_batches 推进 v2。到 stopAt 不再领新发布，已授权未澄清的任务保留待核。只给实际执行的设备创建独立收尾，缺少原始设置或恢复失败单独记录，不回退作品状态。

GET /v2/daily-video/days 可传 businessDate、shopPk、exceptions、incomplete。详情 /days/{batch_id}/shops/{shop_pk}，文件列表追加 /items，支持 deviceSerial、accountSlot、productId、bucket、cursor、limit（1–200）。沿用页面门，按用户或密钥对应的启用 grant.shop_pks 限定店范围，无授权返回空列表。ETag 按可见结果计算。旧模式无清单时分母为空。

### Windows 协调端

python -m tts_erp_v2.publishing.daily.client_cli inventory-run --config local.json --date 2026-12-15 只做离线扫描。local.json 含 hostId、sources 数组，每个来源配置 sourceId、allowedRoot、datePattern、directoryTemplate、shopFolders，不配置手机。默认 concurrency 为 8。常驻模式必须额外指定全局 --journal 私有持久路径和子命令 --live，配置 allowCoordinator=true 及 adapter，沿用 TTS_ERP_URL 和受保护的 TTS_ERP_EXECUTOR_TOKEN。每环境统一日志目录以使单实例锁生效。由 Windows 独立任务托管，退出聊天不影响常驻进程；本次未安装或启动常驻任务。每台设备的授权应覆盖预检、发布、核验、人工复查及收尾。关闭协调与提交开关直至指针、实机和审核通过。

当日详情和绑定页按 serial 使用同一远控租约。未上报主机时显示未知，桥接可达仍须通过发布预检。历史详情不提供当前远控入口。

### 停发与恢复演练

默认 DAILY_INVENTORY_ENABLED=0、DAILY_INVENTORY_SUBMIT=0。紧急停发先关闭 SUBMIT，确认所有 API 进程生效并暂停批次，停止新增协调进程。已签发许可仍有不确定窗口，保留原机和日志，检查在途动作，不能直接重试。补证阶段保留 v2 服务，按 batchId、actionId、runId 查 publishing.daily_event_outbox、daily_events、daily_actions.result.evidenceRefs 和原主机受保护的 journal。核实旧执行器停止、无在途、控制已交还后再在原机 reconcile。重启沿用同一业务日和 journal，核对 planHash。回退前清空在途并保留数据库和证据，关闭 ENABLED，禁止旧程序接管和手工补发。

在独立观察事务调用 notifications.inventory_summary，按未知分母、待核、原机等待、未发原因和收尾失败排查，结合 operations_status 查看失联和积压。inventory_alerts 仅注入假接收器，未配置直接跳过。提醒时限、渠道、对象待定。

离线验收见 tests/publishing_daily/test_inventory_flow.py，覆盖三店并行清点、7 号店两机顺序、原机恢复和隔日补证。test_inventory_plan.py 用独立事务竞争提交和远控。协调进程通过 scanConcurrency 和 concurrency 分开限制扫描与设备执行。重启仅重放未确认事件和结束回执，不据此证明原机已空闲。真实作品证据、设备助手及 Windows 无人值守仍需单独验收。

### 作品 ID 与迟到凭据

T22 依赖独立手机仓库提交 b1c04b6d4f524b4cc591d1c0be8a046af000284e。ERP 子模块仍由原指针管理，另行评审。新适配器须识别 display_proof 版本 1。实际执行机须使用受信任的手机项目目录和原有受保护日志。只读核验使用 TikTok Display API 的 user.info.profile 和 video.list，按手机项目 DAILY_PHONE_API.md 在执行主机配置 TK_DISPLAY_TOKENS_FILE。缺授权、私密或未公开、缺标记、翻页不完整或结果不唯一均保持待核，绝不使用本地媒体 ID。确保执行主机和 ERP 时钟准确。

核验核对本地原运行、设备、授权用户名和精确发布标记，分页读取提交后公开作品。ID 始终按字符串传递。最小回执不含完整文案和令牌。SHA-256 保证本地内容与引用一致，不是 TikTok 签名。服务端信任获授权的执行器，复核时间、原运行、字段绑定和数据库唯一约束。未经授权的客户端不得持有执行凭据。无法通过该链证明非公开作品。

以下子命令均使用 python -m tts_erp_v2.publishing.daily.client_cli --journal <原日志文件>，后接下列参数。只读补查使用原发布 actionId，不使用核验动作 ID。

1. lookup-proof --config <适配器配置> --action-id <原动作> 默认仅检查本地记录。另加 --live 才向 Display API 只读查询，不启动手机、不连接 ERP，成功后返回本地 ref。配置中的 legacyPhoneRoot 必须指向已审核的原执行项目。
2. export-evidence --ref <ref> 离线核对摘要。原机运行目录的同摘要 JSON 可供比对。不要上传整个日志或令牌。
3. submit-proof --action-id <原动作> --ref <ref> 会向 ERP 提交已有凭据，仅在授权对账时运行。沿用原 reconcile 路由且 evidenceOnly 为真。必须有原店和设备范围、coordinate_daily 权限。此模式只补证，不释放租约、不清除暂停、不重发。平台 ID 冲突时核对原记录，保留待核，严禁手工改 ID。

离线契约样本 tests/publishing_daily/TEST_display_receipt.json 来自手机 test_publication_proof.ProofTests 的模拟传输，不可用于真实验收。

### 用已有 TikTok Shop 卖家授权查候选 ID

在每日视频店铺详情查看店铺视频分析授权状态。状态只读已绑定 App 版本和店铺的权限记录，空到期时间不代表令牌一定有效。具有 readwrite 及本店访问范围的用户可在待核文件旁显式点击“查店铺作品 ID”。刷新页面不会调用上游。GET /v2/daily-video/days/{batch_id}/shops/{shop_pk}/items/{publication_key}/shop-video 不接受外部用户名、密钥及标记参数。

后端复用现有店铺令牌、App 签名和 shop_cipher，要求 data.shop_analytics.public.read。查询 [Get Shop Video Performance List](https://partner.tiktokshop.com/docv2/page/get-shop-video-performance-list-202605)，按业务日及前一天过滤，最多 10 页，每页 100 条。只接受与原账号和标题中完整唯一标记相符的字符串 ID。平台分析数据可能滞后，不能保证覆盖未挂商品视频。候选不写入任务，不能改变待核计数、替代原运行核验、释放租约或触发重发。

缺少权限时在店铺对应 App 检查 TikTok Shop Analytics，按[逐店授权说明](../../api/tiktok-shop-oauth.md)重新授权，勿复制令牌。上游拒绝时先检查凭据、市场和应用权限。若需覆盖账号公开作品，另按手机 API 的 Display API 流程授权。严禁把卖家令牌传给 Display API。
