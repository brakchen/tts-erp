# TikTok 视频发布运维手册

> HP desk 的视频发布 Worker 已下线。现行生产进程清单见 [部署手册](tts-erp.md#部署拓扑)。
> 以下保留视频发布功能的安装和故障处理说明。

## 边界

浏览器只访问 ttsERP；视频通过短期预签名 PUT 直传私有 MinIO。Worker 是唯一可访问 ADB/Artemis 的进程，数据库保留 bucket/key/ETag 和每个 Artemis session。禁止用真实任务做健康检查。

## 部署顺序

1. 使用测试形数据库验证 video-publish migrations `0053`–`0066`，以及本 lane 新增的 head `0069`，再由运维执行生产迁移。规范命令为 `bash scripts/test_isolated.sh --refresh-template fast tests/publishing`；禁止直接运行 pytest、禁止将测试指向生产形数据库，也不得把“因 schema 缺失而全部 skipped”当作迁移证据。PostgreSQL 18 服务端必须使用不早于服务端主版本的 `pg_dump`；仓库测试工具默认以 `PG_DOCKER=postgres` 直接使用服务端容器内客户端，因此规范命令无需临时 PATH shim。只有显式设置 `PG_DOCKER=` 时才使用宿主机客户端。
   `0058` 会在加约束前把旧的 pending/queued、pending/waiting_device 清理状态
   回填为显式 cleanup intent；含对象残留的歧义任务转为
   `needs_review/done + preserve_state` 并取消对象删除；取消后无任何待清理资源的终态行会归一为 `cleanup_intent=none`，以便人工核验。`0059` 回填当前阶段起始时间。
   `0060` 对齐基础索引/唯一约束，并约束 publish/verify 的 `related_attempt_id`
   形状及三个 cleanup status 枚举。`0061` 回填追加式 `attempt_count` 与独立
   `publish_budget_used`，加入同 task/publish related-attempt trigger、DESC attempt
   索引和 Worker 设备实际探测字段。`0062` 将对象 key 的安全文件名与浏览器原 basename 分开，并通过 trigger 固化 attempt 的核心关系身份。`0063` 撤销历史自动 operator 授权并确保 admin 授权存在；operator 只能在最终人工验证后手工授权。`0064` 持久化下载前 spool ownership；`0065` 加入每次上传 generation、PUT ticket expiry、attempt app-package 快照；`0066` 加入 execution generation 与 attempt profile/verification 快照。`0069`（head）新建 `publishing.video_publish_confirmations` 人工确认审计表，加入任务列 `prompt_override`/`params_locked_at`/`confirmed_at`/`confirmed_by_user_id`/`confirmed_by_key_hash`/`last_verify_verdict`/`cancel_requested`，并把全局单 running 唯一索引改为按设备的 `uq_video_publish_one_running_per_device`（多设备并行靠多开 Worker 进程，不靠单进程切设备）。`0069` downgrade 在存在任何确认审计行、或同时有多个 running 任务时拒绝执行。升级会明确拒绝任何 running task、`created|submitting|queued|running|unknown` active attempt、非空 legacy `spool_path/device_path`，以及无法安全重开的非终态 deleted generation；这些状态没有可证明的 execution/Artemis 历史身份，禁止猜测或默认回填。终态 legacy attempt 的 profile/verification 保持诚实 `NULL`，不能恢复为 active 或重提；所有新/active attempt 必须带两个非空精确快照。
   生产执行前停止 API 新票据签发和 Worker 任务领取、确认 Worker 心跳停止，并在 0065 schema 上完成 drain：所有 running task 必须到终态，所有 active attempt 必须取得终态，所有 legacy spool/device 精确路径必须由旧版 owner 清理并置空。然后才可执行迁移。`0066` 按 MinIO/SigV4 的 7 天最大票据 TTL 隔离所有 expiry 未知 generation，包括先前标记 deleted 的行；deleted terminal generation 会清除旧 deletion 结论并重开 generation-bound idempotent object cleanup。selector 再追加 15 分钟 completion grace，以删除可能延迟完成的 PUT。迁移后不得手工提前 `object_cleanup_next_attempt_at`、清空 expiry 或绕过 selector；未知旧票据必须完整保持至少 7 天 + 15 分钟 hold，期间 replacement 继续受 cleanup gate 阻止。随后按迁移顺序协调 API/Worker 重启。
2. 创建私有 `tiktok-video` bucket，并限制 `video-publish/*` 的 Get/Put/Delete/Head 权限；配置来源站点 PUT/HEAD CORS。
3. 创建 `TTS_ERP_PUBLISH_SPOOL_DIR`（0700），设置 `ARTEMIS_BASE_URL`、`ARTEMIS_DEVICE_SERIAL`、`ARTEMIS_APP_PACKAGE`、`TIKTOK_PUBLISH_MINIO_BUCKET=tiktok-video` 和 MinIO 凭据。**一个 Worker 进程只服务一台设备**：`ARTEMIS_DEVICE_SERIAL` 在启动时读一次，领取、清理、心跳全部按该 serial 限定；多设备并行靠多开进程，不得靠进程内切设备。缺少该变量时进程仍会启动，但只打一条错误日志并空转——不领取任何任务，cleanup selector 直接拒绝；此时 `/config` 的 `canWrite=false`（原因为“发布设备未配置”），`POST /tasks` 在未显式传 `deviceSerial` 时返回 422 `DEVICE_NOT_CONFIGURED`。`MINIO_BUCKET` 必须与专用 bucket 相同，不匹配时 API 返回 `PUBLISH_BUCKET_MISMATCH`。按需覆盖 `ARTEMIS_PROFILE=pro`、`ARTEMIS_VERIFICATION_LEVEL=strict`、`PUBLISH_POLL_INTERVAL_SECONDS=2`、`PUBLISH_TASK_LEASE_SECONDS=30`、`PUBLISH_WORKER_HEARTBEAT_SECONDS=5`、`PUBLISH_BACKGROUND_CLEANUP_BATCH_SIZE=1`、`PUBLISH_BACKGROUND_CLEANUP_INTERVAL_SECONDS=1`、`TIKTOK_PUBLISH_MAX_CAPTION_CHARS=4000`、`TIKTOK_PUBLISH_MAX_PROMPT_CHARS=4000`（提交前可编辑 Prompt 正文的长度上限，服务端强制安全段不计入）；API config 返回生效的非敏感 Artemis/轮询配置供运维核对。`TIKTOK_PUBLISH_FAILED_RETENTION_DAYS`（默认 30）**已降为遗留项**：它只参与 `schedule_retention_cleanup()` 写 `object_cleanup_*` 标记，而 MinIO 对象已永不删除、cleanup selector 只处理 `device`/`spool`，该值不影响任何实际删除行为。
4. 由运维安装 user unit：`install -m 0644 scripts/systemd/tts-erp-publish.service ~/.config/systemd/user/tts-erp-publish.service`，核对 unit 环境后执行 `systemctl --user daemon-reload` 和 `systemctl --user enable --now tts-erp-publish.service`。这些生产命令不得由开发/测试 agent 执行。生产环境如需调度或执行删除，须由运维在 API 与 publish worker 的服务环境显式设置 `ALLOW_PROD_DESTRUCTIVE=1`：API 用它授权取消/清理重试的删除调度，worker 用它授权 cleanup selector 领取后的设备、spool、MinIO 实际删除。启动 orphan 扫描只调和数据库清理计划，不直接删除文件。缺少 API 授权时 mutation 返回 403；缺少 worker 授权时对象保留并标记 cleanup failed，不会静默删除。启动后确认 `publishing.worker_heartbeats` 在 15 秒内为 ready，并检查综合 readiness 已探测 serial、ADB 解锁、TikTok package、Artemis 与 MinIO；设备 offline/locked/busy 仍允许创建排队任务。
5. 仅用模拟器/fake adapter 做 staging dry-run；真机先只做 MediaStore dry-run。
6. migration 与 `sync-permissions` 只自动给 admin 授权 `page:video-publish`。完成模拟器、staging-only 与首次人工确认验证后，再由 admin 在“用户管理 → 角色”中手工把 `page:video-publish` 加给 operator；后续幂等 `sync-permissions` 不会自动增加或删除这项手工授权。`/v2/video-publish/*` 与其他路由一致，readwrite tier 的 API key 即可调用（原 admin-first API-key 收紧与 `TTS_ERP_VIDEO_PUBLISH_ALLOW_READWRITE_API_KEYS` feature gate 已随权限降级移除）。首次真实发布必须由用户显式确认。

## 故障处理

- Artemis 请求超时：Worker 查询并复用原 `artemis_session_id`，不要手工新建 session。
- confirm 后对象 ETag 已冻结；Worker 使用 `If-Match` 条件下载。`CONFIRMED_OBJECT_REPLACED` / `CONFIRMED_OBJECT_MISSING` 会在 ADB staging 和 attempt 创建前安全失败，禁止绕过后直接发布。
- ADB push 前同时扫描专用相册文件系统与 MediaStore；任意受管 `tts_erp_*.mp4` 残留都会令任务进入 `waiting_device` 且不创建 Artemis attempt。cleanup selector 只删除数据库登记的精确 `device_path`，删除/重扫对应 MediaStore entry 并轮询至该路径不可见；未确认消失时保持 `device_cleanup_status=failed`。禁止通配删除或手工删除未知路径。
- 唯一成功路径是人工确认：Artemis 报告成功或核验通过都只进 `needs_review/done`，必须由人在详情里点「确认已发布」（`POST /tasks/{id}/confirm-published`）。操作人与时间由服务端写入（认证主体 + 数据库 `now()`），重复点击或并发两人同时点会重放第一笔审计而不是覆盖；确认错了只能新建任务，原单保留，没有撤销入口。恢复时不要手工改写 `status` 或补写 `confirmed_*`。
- 设备文件、spool、MinIO 是独立清理状态。每次 claim 新执行先持久化唯一 `execution_generation`；下载前登记 `<spool>/<task>/<generation>/video.mp4`（ownership 同时覆盖 exact `.part`），staging 登记 `tts_erp_<generation>.mp4`。cleanup work 快照退休 generation 的精确路径，不用 wildcard；失去 lease 的旧 cleaner 即使外部调用稍后返回也不可能命中新 execution generation。文件尚不存在时 cleanup 也幂等成功。MinIO 对象不参与清理（任何状态都不删除），成功任务的清理失败只执行“重试清理”，不能改写业务成功。
- 每次初始上传使用全新 `object_generation/object_key`。既有任务 PUT ticket 签发以 `rowVersion` 条件 UPDATE 乐观认领本次编辑（并发编辑者收到 409），随后校验、签名并持久化单调最大 expiry 后才返回，不持有 task row lock。work 绑定退休 generation/key/确认 ETag；stale cleaner 不能影响后续任务。对应的 `replace-upload` 入口在“对象永不删除”前提下**事实不可达**（准入要求 `object_deleted_at` 非空，而该列永不再被写入），对象外部失效时操作员新建任务即可。
- 设备清理失败时，主循环会阻止**同一台设备**的后续任务进入 staging 并按退避重试（其他设备不受影响）。spool 使用独立有界后台 coroutine、短 DB session 和 cleanup lease，按设备限定，即使发布队列持续有任务也继续推进；慢清理不回到 publish-critical path。任务详情的“重试清理”仅用于在无活动清理租约时立即提前触发 device/spool 重试；取消任务的对象不被删除。
- 页面刷新是固定 5 秒节奏（上一响应结束后计时），开关只有「开/关」加「立即刷新」；无智能模式与自定义间隔。页面隐藏时暂停计时，恢复可见且开关为开时立即刷新。awaiting-upload 草稿不计入排队。
- 上传中的“取消上传”只 abort 当前 XHR，不确认任务；草稿保留原 clientRequestId，可通过“继续上传”恢复。
- 视频任务按页面权限隔离，不按创建人隔离：`page:video-publish` + 路由角色档位即可读写全部任务与指标；`createdBy` 仅作审计展示。仅幂等重放仍绑定创建者（他人重放同一 `clientRequestId` 返回 `404 TASK_NOT_FOUND`，不泄露元数据）。`GET /tasks/{id}` 的 `includeDiagnostics=true` 对任意页面持有者开放，没有 admin 诊断门。
- Worker 重启会从 running task 继续读取原 session；不要删除数据库行或对象。
- `awaiting_upload` 超过 24 小时会自动转为 `cancelled/done`（对象仍保留，不删除）。`schedule_retention_cleanup()` 仍按 `TIKTOK_PUBLISH_FAILED_RETENTION_DAYS` 给超期 `failed` 行写 `object_cleanup_status='pending'`，但 MinIO 对象已永不删除、cleanup selector 只领取 `device`/`spool`，因此该标记没有执行方、也不会导致任何文件被删。`needs_review` 必须先完成人工判定。
- Worker 启动时只扫描 spool 根目录下一层 UUID 目录；数据库证明对应任务已终态且完成超过 24 小时时，扫描器只原子调度/重开 `spool` 清理，随后由 cleanup selector 领取租约并执行删除。扫描器本身从不删除。未知目录、活跃任务目录、有效清理租约目录和无法读取数据库的目录全部保留；禁止手工 `rm -rf` spool 根目录。
- Artemis output/error 在持久化前递归限深、限项、限长并清除 token、Authorization、cookie、secret、凭据和签名 URL 查询参数。日志只记录 task/attempt/stage/session 标识、稳定结果枚举、始终缺至少一个字符的设备掩码和计数，不记录文案、原始文件名、完整本地路径、Prompt、token 或原始 Artemis output。具备页面权限的只读调用方可用 `GET /v2/video-publish/metrics` 查看页面级全局的 tasks-by-status、attempts-by-kind/status、queue/running/needs-review/cleanup、`currentStageAgeSeconds` 与 Worker heartbeat age 当前 gauge（无 owner 过滤、无 admin 专属聚合）。已完成 stage 时长只由 `publish_transition.duration_ms` 供外部 histogram 聚合；终态当前年龄不得称为 duration。指标响应不含文案、Prompt、output、完整设备 serial 或凭据。
- 回滚时先移除页面权限、停止领取新任务；保留 running/needs_review 的对象和审计历史。`0054`–`0059` 的 state-bearing downgrade 在 `publishing.video_publish_tasks` 非空时拒绝执行；只有清空三张 publishing 表并经人工确认才允许回退。不得绕过保护直接删除 cleanup scheduling、owner、intent、lease 或 stage timing 列。`0060` 只移除约束/索引元数据；`0061` 含审计/设备状态字段、`0062` 含文件名语义与 attempt identity trigger，publishing 状态非空时拒绝 downgrade。`0063` downgrade 不会自动扩大 operator 权限；`0064` 在任一 `spool_path` 已登记时拒绝丢弃 side-effect ownership；`0065` 在存在 task/attempt 时拒绝丢弃 upload generation；`0066` 在存在 task/attempt 时拒绝丢弃 execution generation、历史 ticket hold 或扩展 attempt identity。它们仍须先在测试形数据库完成 roundtrip。

## 浏览器与无障碍验收

自动化覆盖键盘可操作按钮、焦点回归、独立 AbortController、页面销毁请求取消、reduced-motion 样式、390/768/1440 对应 CSS 布局断点、结构化安全确认和完整 Artemis ID。发布前仍需人工在 390px、768px、1440px 三档浏览器宽度检查无水平页面溢出、drawer 可关闭、表格卡片标签可读、确认内容不被截断；该人工视觉检查不执行真实设备发布。

## 只读检查

```bash
systemctl --user status tts-erp-publish.service
journalctl --user -u tts-erp-publish.service -n 100
```

不要执行真实 TikTok publish 或任意 ADB shell。发布健康检查只能调用 Artemis readiness/devices 只读接口。
