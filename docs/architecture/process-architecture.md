# tts-erp 进程托管 / 目录地图

> 本文档包含 tts-erp 项目的进程托管和目录结构信息。
> 通用约束和边界规则见 `AGENTS.md`。

## 1. 进程托管

- **生产 API `tts-erp.service`** 在生产机（`85.189.59.112`）使用系统级 systemd，从 `/opt/tts-erp` 运行。
- **生产 Sync Worker `tts-erp-sync.service`** 在生产机使用独立系统级单元，从
  `/opt/tts-erp-sync/releases/<sha>` 运行 APScheduler。它与 API 共享数据存储，分别发布和回退。
- **HP desk** 运行生产 PostgreSQL、MinIO、frpc 和备份定时器。旧 API 与视频发布 Worker（`tts-erp-publish.service`）已停止（手工视频发布子系统已于 2026-12-08 下线）。
  旧 Sync Worker 保留代码、配置和单元，供回退时手动启动。
- **RunningHub Worker** 由 `tts_erp_v2.runninghub.worker` 提供，按实际部署独立安装。
  它复用 PostgreSQL 和 MinIO，按凭据限制在途任务，优先恢复已受理的任务。见 [RunningHub](../api/runninghub.md)。
- **每日发布通知消费者** 由 `tts_erp_v2.publishing.daily.notifications` 提供，交付独立
  `tts-erp-daily-notifications.service` 模板和人工安装器。它处理持久通知队列，不执行手机任务，
  不在 API lifespan 内启动。安装、健康检查和切换见[每日发布运维手册](../video-publish/daily/rollout.md)；
  模板存在不表示生产服务已启用。

日志、轮转、开机自启与服务检查见 [部署手册](../ops/tts-erp.md#运行状态与日志)。

## 2. 目录结构

```text
tts_erp_v2/
├── app.py               # FastAPI build_app() 工厂（中间件顺序见 §3.1）
├── api/v2/              # 路由：commerce / reporting / pages / spu_images / auth /
│                        #   llm_context / admin（rate-limit / purge-plugin-data / shops 注册：插件店铺人工登记进
│                        #   commerce.shops，data_source='plugin'（枚举 api|plugin），仅服务查询关联，readwrite 角色） /
│                        #   analytics（插件广告 dump ingest：/v2/analytics/sync/* → 落 plugin.* schema）
├── middleware/          # auth.py、session_auth.py、rate_limit.py、access_log.py
├── proxy/               # 出站层：tts_shop/（TikTok 签名+客户端）、miaoshou/、token_service.py
├── jobs/                # 同步 job 实现：tiktok/*、miaoshou/*、
│                        #   token_refresh（6h）、finance_fee_rate、raw_cold_archive、runner
├── sync_worker/         # scheduler 装配；registry.JOBS 单源；controls / shops / execution / child_process；
│                        #   operator controls use readwrite-gated /v2/pages/sync-jobs;
│                        #   manual trigger and enable/disable are readwrite+
├── db/models/           # 16 schema SQLAlchemy 模型 — publishing_daily.py 为每日发布模型；publishing_legacy.py 只保留手工视频发布四张历史表的 ORM 映射；
│                        #   runninghub.py 为换装批次/Attempt、工作流/素材快照、配额、上传缓存与成片；
│                        #   media.py 为全局媒体资产库、素材包和数字人模型；
│                        #   miaoshou.py 为妙手 source-owned 包裹/采购价域 8 张表；
│                        #   plugin.py 为插件 dump 的结构化表：订单/物流/结算 7 张
│                        #   （orders/order_lines/shipments/tracking_events/settlements/
│                        #   settlement_details/raw_log，原 chrome_sync.py）+ 广告 4 张（ad_daily/
│                        #   ad_raw_log/plugin_logs；today/monthly dump 仅写 raw log）
├── plugin/orders/       # 插件 dump 数据访问层：解析 TikTok 响应 + upsert 到 plugin.*
│                        #   （订单/物流/结算；原 tts_erp_v2/chrome_sync/）
├── plugin/ads/          # 插件广告 dump 数据访问层：coverage 查询 / upsert ad_* / plugin_logs
│                        #   （原 tts_erp_v2/analytics/{domain,repository}.py）
├── access/              # 部署路径与访问判定；角色矩阵在 access/_policy.py::required_role
├── accounts/            # 用户账号、服务端会话、页面权限点注册表 pages.py
├── commerce/            # 店铺元数据与授权规则 shop_access.py
├── fx/                  # 汇率缓存读服务（只读 fx.* 缓存表；上游只由 sync job 联系）
├── media/               # 全局媒体资产库、素材包与数字人
├── notify/              # 飞书通知渠道运行配置
├── runtime_config/      # 版本化运行配置与枚举映射
├── runninghub/          # RunningHub 批量生成（独立于 TikTok 发布）
├── analytics/ reporting/ storage/
│                        # analytics/ 只留读侧（spu_roi.py ROI 看板，读 plugin.ad_*）
├── publishing/daily/    # 每日发布的控制 API、拉取执行协议与通知 outbox（手工视频发布状态机/Worker 已下线）
└── static/

miaoshou/                # 妙手 SDK 包（独立包：client + miaoshou_signing.py；无 HTTP 路由，进程内用）
api_keys.py              # key 管理 CLI     docs/schema/schema_tts_erp.sql   restart.sh
tests/                   # v2 测试（api/jobs_*/middleware/proxy/reporting/storage/sync_worker）
docs/                       # 全部专题文档（目录说明见 docs/README.md；端点活契约 docs/api/external-api.md）
│   └── ops/                # 部署/运维文档（tts-erp.md / analytics-sync.md / pg-backup-design.md）

根目录：conftest.py（pytest 路径引导）· .env（0600，勿 commit）· docs/archive/handoff.md（旧交接记录）·
CHANGELOG.md · pyproject.toml（ruff/pytest 配置）
```

## 3. 关键文件说明

### 3.1 app.py

FastAPI `build_app()` 工厂，中间件顺序：

- RateLimit 最内
- Auth（角色策略在 `access/_policy.py`）
- DocsAuth
- CORS
- AccessLog 最外
- Auth 必须在 RateLimit 之前才能按 key 分桶

### 3.2 sync_worker/scheduler.py

`scheduler.py` 仅负责 APScheduler 装配、UTC 周期、启动补跑、错峰与并发策略。
唯一任务定义为 `sync_worker/registry.py` 的 `JOBS` / `JobSpec`，API、CLI 与 watchdog
直接读取该模块，勿另建注册表。

- `controls.py`：持久启停开关；只拦截定时触发，手动运行仍可执行禁用任务。
- `shops.py`：可同步店铺枚举，复用 `commerce.shop_access` 的授权资格判断并过滤测试前缀。
- `queue.py` 接收定时、API 和 CLI 提交。六项 TikTok 按授权店铺快照执行并复核资格。
  `fx.sync`、`analytics.shop_fee_rate`、`spu.image_mirror` 和 `buy_assistant.supplier_retention` 只提交一个 `system` 目标，拒绝指定店铺。
  每两秒按原任务线程池领取，子进程按批次 ID 执行。CLI 等待超时不会撤销批次。
  开关仅影响后续定时提交，已排队批次仍会执行。
- `ownership.py` 为每次领取生成 UUID，子进程须同时匹配批次、running、领取标识和未启动条件。
  子进程单独占用一条自动提交连接持有以负批次号为键的 PostgreSQL 会话咨询锁，
  另用短事务写心跳与进度。业务事务不共用锁连接。部署需保留会话绑定，不能使用事务级连接代理。
  管理操作使用同键事务锁，状态更新核对原状态和领取标识。旧数据允许空标识，只能人工核查。
- `execution.py` 为排队系统任务的每次尝试创建独立 Session，
  `jobs.runner.run_job` 按任务名把 `queue_run_id`、从 1 开始的 `queue_attempt`
  写入原业务审计的 extra，开始和结束均保留关联，业务 run_id 独立。
  未入队任务继续使用 `run_scheduled_job_once`。执行层负责逐店分发、
  原有重试、系统任务分发及系统任务瞬时故障重试（最多两次尝试），不包裹业务事务。
- `child_process.py`：定时子进程启动、等待退出及孤立 running 审计补偿。
- `job_runner.py`：继续适配 `jobs.runner` 的审计生命周期，不增加第二套 owner。

订单、商品、物流、售后、订单详情、财务（JobSpec.queued）由定时、手动和 CLI 共用 queue.submit，冻结授权店铺。
Worker 在原 TikTok 池内每两秒尝试领取，子进程 execute_run 按批次逐店复核授权，
以 sync_jobs.extra.run_id 和 attempt 关联明细。CLI 等待最多一小时，超时不取消。
迁移 0120 需先于新版 Worker 和 API。跨队列版本须一起发布 API 和 Worker。systemd 仅向主进程发送停止信号，调度器停止调度并等待子进程完成，最长 600 秒。超时强停后需核对未完成批次。
同任务已有活动批次时跳过重叠 tick，手动返回 409。无目标记 skipped。
子进程异常未收尾时记 needs_review，父进程意外终止可能留下 running。
两者都会阻止新执行。运维需以批次号核实子进程已退出、业务水位与逐店审计，
经确认后再按变更流程封存失败批次，禁止对不确定结果自动重放。

其余任务的定时路径为 `scheduler → child_process → CLI → execution → jobs`。三个独立线程池分别等待
一次性子进程，TK 为 3 并发、系统为 2 并发、妙手为 2 并发，合计最多 7 个。
`JobSpec.is_tiktok` 的任务进入 `tiktok` 池，`miaoshou.*` 进入 `miaoshou` 池，
其余任务进入系统池（APScheduler 的 `default`）。图片镜像虽在 `jobs/tiktok/` 下，
仍属于系统任务。每个任务保持 `max_instances=1`，不能改成调度进程内执行。
生产发布时为 Worker 及全部子进程合计设置 `MemoryHigh=1536M`、`MemoryMax=2G`，
适用于已扩容为 4 GiB 的生产机。独立 BI timer 和每日通知进程不消耗这三个池的槽位。
手动 API 保持原来的执行环境，不强制变为子进程。`scheduler` 对原公开导出保留显式
重导出兼容，内部消费者及测试应使用实际职责模块，不依赖 facade 私有执行函数。
任务事务、联网与失败边界见 [同步事务约束](sync-transaction-boundaries.md)。

#### 未结清利润预测与核对

`analytics.profit_forecast` 在系统池每小时运行一次。任务使用同一 UTC 观测时点，
先尝试生成越南昨日的日末批次，再核对历史订单。日内重复运行复用已有预测，
核对会跟进后续结算、更正及账单重新打开。查询见[经营驾驶舱接口](../api/external-api.md#经营驾驶舱未结清利润)。

预测需要在 Sync Worker 的私有环境同时配置 `TTS_ERP_FORECAST_MODEL_PATH`（模型包文件路径）
和 `TTS_ERP_FORECAST_MODEL_SHA256`（预期的 64 位十六进制 SHA-256）。缺少任一项时
任务继续核对已有订单，不生成预测。两项都已配置而文件缺失、内容不符或校验失败时，
预测阶段失败。模型文件不随 API 请求上传。

检查 `integration.sync_jobs` 中的 `extra.forecast_enabled`、`as_of_date`、`run_id`、
`inserted`、`order_count` 和 `outcomes_inserted` 判断产出。无历史订单且未启用预测时，
成功运行也会记一条零写入记录。watchdog 按任务成功时间监控，超过 3 小时无成功或连续失败三次会报警。
是否产出正式日末批次另查 `extra` 及经营驾驶舱的 `run.isOfficial`。

### 3.3 db/models/

16 schema SQLAlchemy 模型：

- `publishing_daily.py`：每日发布模型。手工视频发布的 `video_publish_tasks / video_publish_attempts / video_publish_confirmations / worker_heartbeats` 四张表是历史遗留：2026-12-08 下线时删除了 `/v2/video-publish*` API 与发布 Worker，`publishing.py` 改写为 `publishing_legacy.py`，只保留这四张表的 ORM 映射（每日链路据此判断设备占用，并防止 alembic autogenerate 提议 drop），不再有 API 读写；
- `media.py`：全局媒体资产库、素材包和数字人。素材包与档案通过关联表复用资产，浏览器凭预签名 URL 直传对象存储。见 [媒体资产方案](../design/media-asset-library.md)；
- `miaoshou.py`：妙手 source-owned 包裹/采购价域 8 张表（package raw/header/item/gift、purchase raw/candidate、cursor、issue）；
- `plugin.py`：插件 dump 的订单、物流、结算和广告表；
- 订单/物流/结算 7 张：orders、order_lines、shipments、tracking_events、settlements、settlement_details、raw_log
- 广告：ad_daily、ad_raw_log、plugin_logs；today/monthly dump 仅写 raw log

### 3.4 proxy/tts_shop/

TikTok 签名+客户端，内部处理 HMAC 签名 / `x-tts-access-token` / shop_cipher 位置 / 翻页 / 过期 token 续期。
