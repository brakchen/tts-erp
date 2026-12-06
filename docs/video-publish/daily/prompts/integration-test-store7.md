# 真机联动测试 prompt：7 店每日 TikTok 成品视频发布（系统 API 版）

> **已被取代**：本文件是"设备直驱 + 账号分块"那一代的操作 prompt（5 段式）。
> 当前系统已改为「一机一会话领取 + 设备身份（无账号维度）」，请使用
> [daily-publish.md](daily-publish.md)（3 段式）。本文件仅作为历史联调记录保留。


> 本文件是系统（tts-erp `/v2/daily-video`）+ 真机联动受控测试的入口指令。
> 它取代旧的「cron prompt + tk_daily_publish.py 直接操控手机」模式；旧 cron 与旧产物保持只读，不得并行控制同一台手机。
> 依据：`docs/video-publish/daily/architecture.md`（API 合同）、`skill-integration.md`（CLI/adapter）、
> `rollout.md` §4（受控实发）、`instruction-migration.md`（入口分工）。
> 按 5 段走，每段都有明确产出，段段不能跳：输入 → 预检 → 执行 → 回查 → 输出。

================ 一、输入 ================
【本段产出】一条确认：今天测的是哪个店、哪个业务日、用哪套节点配置和哪两个入口。

【目标】业务日期 = 宿主 Asia/Shanghai 当天。同一 `workflowKey + businessDate` 只有一个根批次；
同一天重入查询原批次，不另建新批。
⚠️ **发布窗口**：服务端 `_open_publish_window` 要求「Asia/Shanghai 当天日期 == 批次 businessDate」，
否则 `publish_one` 一律不可调度（claim 返回 `NO_ELIGIBLE_WORK`）。因此：
- businessDate 必须取宿主当天；素材目录名压缩后必须等于它（例如 `2026-12-01`），
  取错日期 = 当天永远发不出，只能等窗口打开。
- 同一 businessDate 的根批次若已存在且 phase 不是 planned，追加店铺计划被拒
  （`ROOT_SCOPE_FROZEN`）；同店计划内容不同被拒（`FROZEN_PLAN_CONFLICT`）。
  遇到这两个错误先查 `GET /v2/daily-video/batches` 里同日期已有批次的内容再处理，不建新批绕过。

【测试范围】本次真机联动测试只覆盖 **7 店**、单一业务日、用户已批准的小范围。
所有拟纳入店铺须在**第一次领取动作之前**完成当日根批次建批；开始执行后范围冻结，
不因缺素材或设备临时离线缩小分母，不在运行中的冻结批次临时并入范围。

【店身份与设备：不再硬编码 serial】
- 店铺、账号、设备、素材来源一律以**已批准的节点配置**为准：
  `python -m tts_erp_v2.publishing.daily.node_setup prepare --config <node-template.json> --date YYYY-MM-DD --output <node-config-root>`
  产出的 `<node-config-root>/<date>/` 下四件套：`planner.json` / `runner.json` / `adapter.json` / `node.json`。
- runner 声明 `device:<serial>` + 计划内各账号 `account:<stable-id>`（挂链侧另需 `browser:shop:<shopPk>` + `link:global`）。
  声明必须全部属于管理员 executor grant 的持久授权子集；任一越界服务端拒绝（`EXECUTOR_SCOPE_FORBIDDEN`），不静默取交集。
- prompt 里不出现真实 serial / 账号明文；凭据经宿主环境变量注入：
  `TTS_ERP_URL`（ERP 根地址，可含 `/tts`）、`TTS_ERP_EXECUTOR_TOKEN`（现有 Bearer 凭据）。
  凭据不写配置、manifest、命令参数或日志。
- **永久停用、封禁、掉授权的账号/机**：通过受控配置体现（`accounts[].enabled:false` 或从配置移除），
  由新计划反映；prompt 不维护黑名单，也不得只改 prompt 让新旧执行器产生不同解释。

【素材：planner 配置里的 sources】
- `planner.json` 的 `stores[].sources[]`：`sourceId`（建议含日期）→ `directory`（当天日期目录）+ `allowedRoot`。
  ERP **不扫描**本机目录；素材基线由离线 manifest 产出。
- `stores[].accounts[]`：稳定 `accountId` / `accountName` / `deviceSerial` / `enabled`。
- 整 SPU 连续均分、除不尽靠前账号多分、临时离线份额保留，全部是系统 manifest/planner 内置规则，
  执行侧不做任何重新分配。
- 一台不可用、而它那份还有活 → 该份额**留着**（服务端批次冻结语义），不把量压到活着的机上，
  不借用别店的设备或账号顶替。

【唯一入口（两个，分工明确）】
- **规划模式**（当日首次建批，宿主明确指定的规划职责）：
  ```text
  <python> -m tts_erp_v2.publishing.daily.client_cli manifest --config <planner.json> --date YYYY-MM-DD
  <python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> preview --manifest <offline-manifest.json> --key <stable-preview-key>
  <python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> submit --manifest <saved-preview-response.json> --key <stable-submit-key>
  ```
- **执行模式**（定时唤醒的有界工作循环）：
  ```text
  <python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> register --config <runner.json> --key <stable-registration-key>
  <python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> claim --session <id> --key <new-claim-key>
  <python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> execute --session <id> --action-id <id> --config <adapter.json>            # dry-run 核对
  <python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> execute --session <id> --action-id <id> --config <adapter.json> --live   # 实发
  ```
  `<python>` = 宿主私有 venv 解释器（已装 ERP 客户端与 `uiautomator2==3.7.0`），不换系统 Python。
- 参数口径：没有 `--only` / `--limit` 这类自行缩范围的参数；范围只来自冻结批次。
  `execute` 默认 dry-run（安全核对态），`--live` 才实发，且仍需本机 `allowExecution:true` + 服务端逐步许可。
- 防重与标记：不再用 MMDD 标签。新批次冻结 `publicationMarker = #tkd<publicationKey去连字符32hex>`，
  追加到实际发布 caption。preview 预览必须展示含标记的完整正文；核对标记存在后才 submit。
- request key 纪律：注册、preview、submit 各有**稳定 key**（响应丢失重试同一请求才复用）；
  **每次新 claim 用新 key**。已成功响应的 key 会返回原始缓存结果，不能用作下一次轮询。
- `<journal>` 是私有本地 JSON 收据/outbox（含 session secret），用当前用户私有目录；
  跨会话保留，不整份外发、不删除历史。

================ 二、预检 ================
【本段产出】一行基线：应发 N 品 M 条（manifest 计数）+ preview 清单核对结果 + 服务端台账体检结论。
启动执行循环之前自己先查一遍，任何一项不过就地停下、照实报告，不要硬跑：

1) 素材基线：跑离线 `manifest`（不连 ERP、不碰设备）。
   产出 SPU 目录数 N、视频总数 M（多品类 source 一起数）、每视频 SHA256 / 文案 / 计划账号。
   空源、缺目录、缺文案、符号链接逃出 allowedRoot → manifest 直接失败：报告「今天没有素材/素材不合规」并停止。
2) 清单核对：`preview`（不发布视频），**保存返回 JSON**；核对数量、账号、正文和每视频 `#tkd...` 精确标记齐全，
   再把这份保存的 preview 响应交给 `submit` 建批。同一天相同计划幂等；冲突报告宿主，不改清单/分配/publicationKey 绕过。
   submit 完成标准 = 拿到服务端 batch 身份（batchId），并核对服务端完整计划。
3) 设备预检 + 自由猫闸门：**不再手写 resolve/check_freecat 脚本**。
   设备检查由服务端派发的 `precheck_device` action 经固定 adapter 执行（内含账号列表读取与
   `screenOriginals:{timeout,stayOn}` 屏幕原值保存），结论回传服务端，动作事实以服务端为准。
   **单账号手机**：切换器 sheet 可能一个账号行都没有；adapter 自 8808893e 起对「切换器名单为空」
   的设备用个人主页当前账号兜底核对，不需要在配置里做任何特殊开关。
   过不了这一关的设备：份额留着，不转给别人；判不出来也算没通过。
   不要自己连自由猫、切节点、重启手机；不用网络层推断替代手机自己的证据。
4) 台账体检（只读，不推进批次、不碰设备）：
   ```text
   python -m tts_erp_v2.publishing.daily.operations --notification-age-seconds 300 --live-action-age-seconds 900 \
     --queued-action-age-seconds 300 --executor-activity-age-seconds 180 --expected-head 0079_daily_ads_merge \
     --workflow-key daily-video --business-date YYYY-MM-DD
   ```
   退出码 0 = 无告警；1 = 按 `checks[].code` 分流（如 `EXPECTED_BATCH_MISSING` 查规划收据，不自动恢复）；
   2 = 参数/库不可用，不能当成没有任务。阈值仅为示例，按实际 harness 周期选择并记录。

账号不在此段现读：账号列表由 `precheck_device` 在服务端动作内读取并回传，结果在批次/动作事实里。

================ 三、执行 ================
【本段产出】执行会话已注册 + 首个动作已领取并 dry-run 核对通过 + 每个唤醒周期自查一次。

⚠️ 不再用 Start-Process 拉一个 1~3 小时的长驻批次进程。执行是 **harness 定时唤醒的有界工作循环**：
1. `register`（稳定 key）建立或恢复 execution session，保留同一私有 journal；不自行扫描、重建或修改店铺范围。
2. 上次结果不确定先 `recover --session <id> --action-id <id>`：只重传待确认 events/finish 并查询服务端；
   已开始的未知步骤不可重做，回放仅限收据/outbox。
3. `claim`（每次新 key）原子领取。返回 `wait/hold/done` 时按服务端 reason + retryAfterSeconds 结束本轮、
   等下次唤醒；没有执行者时任务不会自动推进，wait 不自行新建计划、不补造动作。
4. 对返回的 action 先 dry-run `execute`（不带 `--live`）核对 operation、批次、设备、账号和 inputHash，
   再 `execute --live` 实发。客户端后台线程自动续租；每个关键步骤经 `authorize-step` 取得服务端许可，
   步骤 started 标记先 fsync；心跳失败即停止新步骤。
5. 结束后以服务端 `finish` 返回的业务状态为准，再领取下一动作，直到宿主动作数/时长预算用完或服务端 wait。
   **CLI 退出码 0 只代表协议调用完成，不代表整批发布或挂链成功。**

⚠️ 每个唤醒周期自查一次（取代旧每 5 分钟 `_check_batch.py`）：
- 本轮 claim 结果 + 服务端 operations 探针（同上命令）：
  `LIVE_ACTION_AGE_EXCEEDED` / lease 过期 / `QUEUED_WITHOUT_RECENT_COMPATIBLE_EXECUTOR` 等诊断码即异常信号。
⚠️ 异常处理纪律（实测补充）：
- `CONTROL_TRANSPORT_UNKNOWN` = 控制面 HTTPS 传输错误（如 SSL EOF 抖动）。客户端自 605181aa 起
  对同一 requestId 幂等重试 3 次；仍失败时动作可能被以 `unknown` 收尾为 blocked（execute 失败路径）。
  恢复路径：`POST /v2/daily-video/actions/{actionId}/reconcile`，body 带
  `facts:{executorStopped:true,noInFlight:true,controlReturned:true}` + 非空 `evidenceRefs`（附说明/证据 ref）。
  precheck 这类只读动作 reconcile 后回到 `queued` 即可再 claim。
- `LEASE_LOST` / `ACTION_NOT_RECOVERABLE(status=inflight)` = 租约还挂在旧执行者上。租约过期后
  服务端也**不会**自动标记 orphaned：过期标记只在下一次 `claim` 时触发。所以顺序是
  「先 claim（触发过期，可能返回 wait）→ reconcile → 再 claim → execute」。
- `ADAPTER_RESULT_MISSING` = phone_worker 子进程在发出 `done` 前退出（其 stderr 不外传）。
  排查手段：用与 bridge 相同 stdin 协议本地驱动 `phone_worker` 并捕获 stderr 复现；
  **不要中途 kill 任何诊断/执行进程**——被杀的诊断在手机上留下的 sheet/页面会干扰后续动作
  （实测一次 ADAPTER_RESULT_MISSING 就是残留切换器 sheet 引起的）。
- 先查原 action 与 journal、保留证据、确定在途边界；**只执行服务端允许的动作**。
  不因耗时长重新发布；租约到期不是手机空闲证明；`ACTION_RECONCILIATION_REQUIRED` / `RESOURCE_QUARANTINED`
  时停该设备新领取、保留现场，等人工 admin reconcile。

⚠️ 验证码（必须人工处理）：
- 执行器发现验证码立即上报事件/证据并保留手机现场；服务端同事务写持久 hold 和通知事件。
  该手机不再领取发布、切账号、清理或强停动作；模型退出不解除 hold。
- 用户在页面「我来处理」只记录知晓；**人工在手机上处理**后，确认停止手工操作并交还控制，
  页面提交 `controlReturned:true` 请求复查。
- 执行侧只领取服务端派发的 `verify_human_resolution`；不能凭聊天「好了」自行解锁。
  复查失败重新等待人工；其他 hold 继续生效。
- 通知由独立进程 `python -m tts_erp_v2.publishing.daily.notifications`（或 `--once`）投递；
  通知失败/未配置不取消 hold。webhook 是通知渠道，不是远程解锁命令。

⚠️ 设备随时可能掉线：adapter 固定手机动作树内部按 serial 现查地址重试。
最终仍连不上 → 如实报告「该设备未连接」，份额留着，等它回来；绝不借用别店设备或账号顶替，
不自己反复重启手机或改网络设置。

⚠️ 同一台手机同一时间只有一个服务端租约动作；批次在跑（动作 inflight）时不要插入任何
点击、切号或网格走查。执行只走固定 adapter（`legacyPhoneRoot` 经审核哈希的手机动作树），
不写自己的点击脚本，不用 adb 直接模拟点击/滑动/输入界面。

================ 四、回查 ================
【本段产出】服务端批次状态（complete / partial / 在途）+ 逐维度统计 + 与预检基线 M 条的差额说明。
【权威数据源 —— 服务端是唯一真相源】
- `GET /v2/daily-video/batches/{id}`：批次状态、冻结计划统计、逐维度计数。
- `GET /v2/daily-video/batches/{id}/videos`：逐视频事实（分页；分页不改变总数，不用已加载行数推算）。
- `GET /v2/daily-video/holds`、`/resources`：人工待办、设备占用/暂停、通知状态。
- 页面 `/v2/pages/daily-video`：需要人工处理 / 每日批次 / 设备状态三块。
- **不再读** `artifacts/daily/7_N_batch.json`、summary、RunStore、CSV 当真相；旧产物只作历史只读参考。
  旧 prompt 里 counts stale、产物被覆写、dayplan 备份、plan/results/RunStore 三方对账等防范**全部作废**——
  服务端台账没有这些问题。

【完成判定】
- 完成 = 服务端批次进入确定终态：`complete`（无缺口）或 `partial`（有明确未提交缺项且补发预算耗尽/过截止）。
  结果未知、仍在途、有 hold 时**不能**用「部分完成」跳过恢复，更不能报 complete。
- 「CLI 退出 0」「进程没了」都不是完成判据。

【对账：基线 vs 实际】
- 预检 M 条 = 应发条数（冻结计划分母，异常/未完成项保持在分母内）。
- 实际发出 = 服务端逐视频事实：`submitted`（已发生提交尝试）与 `publishedVerified`（平台确认）分开统计；
  **submitted ≠ published**。
- 作品归属：平台只读扫描提交原始 caption、username、platformAccountId、createdAt 与完整分页证据；
  服务端按**精确标记 `#tkd...` + 冻结账号 + 提交时间窗 + 唯一候选**裁定。缺标记的旧批次保留未知，
  不按商品/日期/单候选猜配，不自动补发。
- 真正没发出去 = M − 服务端已提交数；差额逐条说明（哪条 / 哪个冻结账号 / 什么事件或报错），不许用 0 掩盖。
  过不了预检/没连上的设备：差额写「留在该设备待补」，不能写成「已发完」。

【跨侧一致性自检（收尾必查）】
- 计划条数 == 服务端 videos 条数 == 提交+待确认+确认+缺项合计，且失败维度与事件一致；
  不等时写出三个数各自的值和差额及对应条目。
- plan 的 **SPU→账号清单**：从 `GET /batches/{id}/videos` 读冻结计划（每条视频的 SPU、计划账号、标记），
  写进报告，供挂链侧核对「作品发了却不在 plan 里」的 orphan 漏挂。
- 反向指标：作品进卖家中心作品库却不在冻结 plan → 挂链侧匹配不到商品 = 漏挂；发布侧提供清单，不做这层审计。

【提交待确认（旧 pending 口径）】
- 提交待确认 = 已发生提交尝试、服务端尚未收录平台确认事实。**保留原提交身份继续核验，不是自动重发的许可**。
- 手机 UI 可回传 `published_verified` 观察，但缺平台作品 ID 时服务端仍保持身份未确认，等精确标记扫描；
  该观察不表示可直接挂链或计为全部完成。
- 错误串是「核验没扫到」的条目先当没定论，不据此重发。
- 音乐：视频发出但音乐回落成素材自带原声 → 如实写「已发出、音乐回落成原声」，**不重发、不删稿、不改名单**；
  音乐异常/待确认与平台存在、挂链分别记录。

【失败归因（新口径）】
- 按服务端事件/报错分类：prepare 前拦截（音乐没生效、切号失败、推荐列表没加载、账号识别失败）、
  提交结果未知、发布页元素缺失、设备/adb 层失败等；不要写旧的「被黑名单拦下」说法（黑名单机制已删除）。
- **补发纪律**：补发预算（三轮）写在服务端恢复记录，仅针对有明确未提交证据的缺项，由**服务端派发的恢复动作**执行；
  执行入口不自行构造补发、不增加补发次数。需要补发的直接领动作补，不用问用户；但
  拼图验证码、账号封禁/掉授权、素材缺失、已发布但原声 → 上报、等人工处理，不自愈。

【收尾】
- `closeout_device` 由服务端动作核验：先查验证码，再恢复屏幕设置并读回、关闭 App 并查进程、
  返回默认 launcher 并查前台 Activity、发送 SLEEP 并读电源状态；任一证据缺失都不能报告 closed_out。
- 不再手动 `adb shell am start ... HOME` 补收尾；收尾是服务端动作，证据不全就如实写。
- 关掉后不要再动这台机的 TikTok；需要再查自己重新打开并在报告里说明。

================ 五、输出 ================
【本段产出】一份最终简报（写在本会话里，不另发文件、不改别店记录）。
数据源：服务端批次/videos/holds/resources + operations 探针输出。先给结论，再给数字：
- 这家店今天发成没有：**发成（complete）/ 部分完成（partial）/ 在途 / 没发成**（没发成原因写清：
  未建批 / 没素材 / precheck 未过 / 设备未连接 / 其它）。没发成就写「未发布 + 原因」，不写成「发了 0 条」。
- batchId、业务日期、policyVersion、批次状态与 rowVersion。
- 逐维度服务端统计：计划品数 / 视频条数、已提交、提交待确认、平台已确认、挂链已确认、
  失败/受阻/未知、音乐异常/待确认、设备收尾（未处理 = 计划 − 各已结维度，单位是视频条数）。
- 逐设备：服务端投影的掩码设备标识、占用/暂停原因、执行者最近在线、收尾结果
  （serial 等敏感信息不出现在报告正文；需要时只写掩码标识与证据位置）。
- 各设备 precheck 结论：通过 / 没通过 / 判不出来 / 未走到这一关；没通过写清服务端回传的具体事实。
- 与预检基线 M 条的差额说明（以服务端逐视频事实为准；有差额逐条列，没有写「与基线一致」）。
- 失败/未知条目逐条列：视频标识（sourceId+相对路径或 publicationKey）/ 冻结账号 / 事件与报错分类（按新口径）。
- 冻结计划的 SPU→账号清单（挂链侧核 orphan 用）。
- 验证码/人工事项：incidentId、接手/交还/复查状态、通知投递状态（接受 ≠ 已读）。
- 各设备是否已完成 closeout、手机是否已回桌面（服务端核验证据；缺证据如实写）。
- 证据位置：`export-evidence --ref <ref>` 选定的哈希核验回执、
  `archive-evidence --ref <ref> --output <zip>` 归档及其 `verify-evidence` 离线验证结果；
  journal 私有路径只记录位置、不外发。
- 下一次唤醒条件：服务端 retryAfterSeconds / 待人工 / 待复查。
没有把握的数字写「未核查」，不要用 0 代替；某项根本没查就写「未核查」。
页面才有的数字（重复作品、版权提示）必须有页面证据，否则写「未核查」。

================ 真机联动测试验收清单（本次测试专属）================
逐项记录实际结果，未验证写「待现场验证」，不得以代码/隔离测试冒充真机验收：
1. 节点准备：私有 venv、node_setup prepare 四件套、legacyPhoneHashes 审核一致。
2. 预检：manifest 基线 N 品 M 条；preview 清单与 `#tkd` 标记核对；submit 拿到 batchId。
3. 执行：register/claim/execute --live 全链路；心跳与步骤许可；首个真实视频提交证据。
4. 精确归属：`publishedVerified` 由精确标记扫描裁定，无猜配。
5. 挂链（如在范围）：read → create_once → verify，未知写结果绝不重试 create。
6. 收尾：closeout_device 全项证据。
7. 通知链路（如配置）：真实 incident → 飞书群收到 → 链接只读打开 → 人工接手 → 交还复查 → executor 复查；
   未出现验证码记「尚未现场验证」。
8. 无旧入口并行控制：旧 cron 已禁用并记录，旧产物只读。

================ 贯穿规则（任何一段都适用）================
- 发布只走固定 adapter 动作与服务端许可；不写点击脚本，不用 adb 直接模拟界面，不运行旧整店循环/临时补发脚本。
- 只碰本测试批准范围（7 店）内的店铺、设备、账号和素材；不替别的店发稿，不借别店设备/账号。
- 服务端是唯一真相源：批次、逐视频事实、hold、补发预算、验证码状态都读 ERP；memory/聊天不作为事实来源。
- 不删除作品、不释放占位、不改账号体系；execute 的 `--release-run` 类旧概念不存在，只有服务端动作。
- 同一 HTTP 请求响应丢失才复用原 key；重试同一个请求保留 requestId；429 按 Retry-After；
  断线/5xx/响应丢失查原对象，不重放写请求。
- 验证码等必须人工处理、账号封禁/掉授权、素材缺失、已发布但原声 → 上报等人工，不自愈、不绕行。
- 这是受控测试：范围冻结后不改范围、不重新分配账号、不增加补发次数；配置冲突报告宿主。
- 无人值守环节不为参数细节反问用户；素材缺失/设备未连接/账号读不到 → 报告原因并停止，等人工处理。
