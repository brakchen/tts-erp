# 每日视频控制系统部署、切换与回退

本手册描述待执行的上线步骤，不是已上线证明。生产迁移/重启、实际通知渠道、线上 skill/harness、旧 cron 停用和真机实发均需人工完成并记录。隔离测试通过、配置预览成功或 CLI 退出 0 不替代这些事实。用户明确将独立权限隔离延期；当前按现有角色和 executor grant 工作，不宣称规划凭据与执行凭据已被技术隔离。

## 1. 发布前准备

1. 固定仓库提交和 frontend build；在唯一[隔离入口](../../guides/agent-testing.md)验证所选版本，保留结果。确认目标单 head 是 `0079_daily_ads_merge`，覆盖既有 `0078_ad_campaign_status` 与每日发布链。
2. 备份生产数据库并记录回退应用版本。迁移为 additive，不能通过 downgrade 删除每日台账；生产迁移由部署流水线在正向部署且 `alembic/versions` 有变化时自动执行（重启服务前 `alembic upgrade head`），服务重启同链路完成，见[部署手册](../../ops/tts-erp.md)。
3. 准备 Windows 私有 venv、完整 skill 包、node 配置、固定版本手机树及工具路径，步骤见 [skill-integration.md](skill-integration.md#windows-节点准备)。记录素材 sourceId→目录映射、审核哈希、账号 identity、设备与浏览器资源，不在记录里保存 token。
4. 先进行本地配置检查、manifest 和系统原生进程树诊断。`scripts/probe_daily_video_process_tree.py` 只验证所属测试子进程的管理，不调用 ERP/ADB/店铺。通过本地诊断不代表手机 UI、平台读取或真实投稿已经验证。
5. 人工部署后运行[只读预检](operations.md#只读健康检查与预检)，明确阈值与迁移目标。按本轮需要决定是否 `--require-notifications`；没有选定真实渠道时记录“待配置”，不要伪造投递成功。

## 2. 通知消费者与人工链路

发布 `publishing.daily_notifications.v1` 的有效不可变版本；本次选择飞书自定义机器人，配置 `format=feishu`、`allowedHosts=["open.feishu.cn"]`，URL 和可选 signingSecretRef 使用现有 secret 引用，不填 authRef。未提供真实 webhook 前保持 disabled。核对机器人关键词“每日视频通知”、出口 IP 和签名开关/宿主时钟；绝对 `publicBaseUrl` 带实际 `/tts` 前缀。独立消费者由宿主管理器托管，运行入口 `python -m tts_erp_v2.publishing.daily.notifications`；timer 可用 `--once`。只保留一套计划托管关系，避免被 API 多 worker 重复启动。

消费者设置私有 `--health-file`，配合进程管理器检查最近心跳、最近成功周期及连续失败。安装脚本的 Check/DryRun 或生成 unit 不等于服务已启用；启用、启动、权限和开机行为由部署者核实。配置发布不自动触发测试 webhook。

交付的 unit 是 `scripts/systemd/tts-erp-daily-notifications.service`。在目标 Linux 主机使用以下安装器；服务用户必须已存在，环境文件要求私有权限，检查不会读取或打印其内容：

```text
python scripts/envsetup/install-daily-notifications.py --repo /opt/tts-erp --env-file /opt/tts-erp/.env --service-user <已有服务账号> --check
python scripts/envsetup/install-daily-notifications.py --repo /opt/tts-erp --env-file /opt/tts-erp/.env --service-user <已有服务账号> --dry-run
```

需要时显式传 `--python <服务venv完整路径>`。管理员审核后使用 `--install` 仅写 unit；它不 daemon-reload、不 enable、不 start。后续人工核验 `systemd-analyze verify`、daemon-reload、启用与启动结果。RuntimeDirectory 负责建立 `/run/tts-erp-daily-notifications`，worker 原子写入私有 `0600` 的 `health.json`；直接运行 worker 时须预先准备 health-file 的父目录。`--check` 不核验数据库 schema、已发布渠道或真实网络通路。

真实渠道需在明确授权的受控验收中核实：ERP 产生真实 incident → 飞书群收到文本通知 → 打开绝对链接只读查看 → 人工接手 → 手机上处理 → 交还控制并请求复查 → executor 复查。记录每一环节的实际结果。飞书 HTTP 2xx 加 JSON 整数 code=0 只证明接口接受，不证明用户已读；通知失败仍保留 hold。正文含稳定事件编号；重试可能重复，不能假设飞书按 X-Event-Id 去重。配置/隔离测试不替代真实群到达、链接权限、签名/白名单兼容性验收。

generic 接收端兼容合同保持不变：自行按稳定 X-Event-Id 持久去重并返回 2xx。切换群或渠道前按 [通知运维说明](operations.md#通知与运行配置) 先停用并排空旧 channel、退役旧 secret，再发布新 ID/引用；不把旧消息静默改发新群。消费者的跨 worker 节流和有界重试已实现，其他调用同一机器人的程序仍须纳入实际限频核验。

## 3. 旧调度退役与单一入口

先盘点旧每日发布 cron、挂链 cron、自动补发/守护脚本和仍存活的旧会话，记录 job 标识、执行设备/店铺、最后启动时间与未完成 run。历史台账和 session 保持只读；不能将旧未知提交转换为新待发视频。

停止旧入口产生新动作，等待已在途操作取证；验证码设备保留现场。按原视频/账号核对已提交、已确认、未知和挂链结果。未知事项未闭环的设备保持隔离，不因日期改变或模型退出清空占用。完成盘点后禁用旧直接操作手机/浏览器的 cron，保存禁用时间与配置副本；不删除 cron 历史或 session 文件。

新调度只有两个由用户 harness 托管的入口，使用已交付 CLI 原语组合：

| 入口 | 输入与完成条件 |
|---|---|
| 每日规划 | 按明确业务日读取批准配置，manifest → preview → 保存规范响应 → submit；拿到原 batchId 并核对服务端完整计划后结束。ERP 不扫描本机目录 |
| 有界执行 | 注册/恢复同一私有 journal，必要时 recover 原 action，再用新请求 key claim，执行冻结动作并回传；到达宿主动作数/时长预算或服务端 wait 时结束，后续唤醒遵循 retryAfterSeconds |

同一 HTTP 请求响应丢失才复用原 key；下一次正常轮询使用新 key。通知消费者独立运行，不依赖长模型会话。harness 的时区、启用状态、重入策略和预算由用户配置并实测，仓库交付不会自动安装这些定时任务。执行入口遇到 wait 不自行新建计划。

## 4. 受控实发与按天扩大范围

首次只使用用户批准的少量新计划，在一个完整业务日内验证发布证据、精确作品归属、挂链读回、音乐事实与设备收尾。所有拟纳入店铺须在第一次领取前完成当日根批次清单；开始执行后范围冻结。`submitted` 不等于平台确认，原声回落不重发，partial 不能报告 complete。

只有当日验收记录能解释每个计划项的结果、未知项已按协议保留、人工通知链路可用、收尾有证据且不存在旧入口并行控制，才在下一个业务日的新计划扩大店铺/账号范围。每天记录新增范围及配置版本，不在运行中的冻结批次临时并入范围，不因缺素材或设备临时离线缩小分母。永久停用与规则变更进入受控配置/新计划。

对手机验证码可在实际出现时验收人工流程；未出现或未完成时记录“尚未现场验证”，不能以 mock 测试冒充。没有实际发布/挂链授权或渠道选择时保持相应外部步骤未完成。

## 5. 故障与回退

诊断码按 [operations.md](operations.md#只读健康检查与预检) 分流。恢复顺序是查询原事实、保留 journal/证据、确定在途边界，再执行服务端允许的动作；监控进程不自动解锁、重发或恢复通知预算。

需要回退时，先暂停新规划和执行领取，保持必要的只读监控及人工通知；记录活跃 action、owner generation、持久 hold 和未确认写入。等待在途结果，或在证明旧执行者停止、无在途且控制已交还后使用既有人工 reconcile；平台提交结果仍只核验。应用回退到明确兼容已有台账 schema 的版本，由人工重启。保留数据库、通知 outbox、补发预算和 journal，不删表、不重建当天批次。

旧 cron 不能作为“一键回退”重新从头发布。只有逐项对账并排除重发风险、所有相关资源已安全交还后，人工才能决定后续控制方式；无法证明的设备继续隔离。回退完成还需检查只读页面、告警和持久人工事项可查询。

## 6. 上线事实记录

以下项目初始均为待人工确认；填写实际时间、操作者、版本和证据位置后才改为完成。

| 项目 | 初始状态 | 必须记录的事实 |
|---|---|---|
| 生产迁移/API/UI | 待人工 | 应用 SHA、frontend build、数据库 head、变更与回退记录 |
| Windows 节点及完整 skill | 待人工 | venv、配置目录、工具版本/哈希、安装校验与证据保留位置 |
| 真实通知渠道和消费者 | 待人工 | 配置版本、接收合同、unit/timer 状态、受控投递与链接核验，不记录秘密 |
| 旧调度退役 | 待人工 | 禁用的 job 标识、时间、最后 run、未完成/未知项处置 |
| 两个 harness 入口 | 待人工 | 已批准范围、时区、唤醒周期/预算、首次规划与执行收据 |
| 真机发布/平台核验/挂链/收尾 | 待人工 | batchId、独立统计、逐视频证据、未闭环项 |
| 验证码人工接管与恢复 | 待现场验证 | incidentId、接手、交还、复查与其他 hold 保留证据 |
| 独立权限隔离 | 用户延期 | 后续专项；本轮不宣称已实现 |

每次汇报列出已完成与仍待人工项目。只有外部事项已实际验收，才能称“上线”；只有服务端批次满足全部规则，才能称“全部完成”。
