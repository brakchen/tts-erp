# tts-erp 部署与运维

## 部署拓扑

| 位置 | 生产职责 |
| --- | --- |
| 生产机（`85.189.59.112`，SSH 别名 `tts-erp-prod`；原 IP `207.57.126.199`，因供应商原因更换） | Nginx 接收 `https://chen.daqiangplatform.com/tts`，保留 `/tts` 前缀转给本机 `127.0.0.1:9878`。系统级 `tts-erp.service` 从 `/opt/tts-erp` 运行。系统级 `tts-erp-sync.service` 从 `/opt/tts-erp-sync/releases/<sha>` 运行。Nginx、frps、API、Sync Worker 均配置开机自启。 |
| 云 PostgreSQL（凭据见生产机 `/opt/tts-erp/.env`） | 生产数据库。文档不记录直连地址；直连访问数据库需登录 API 服务器（`chen.daqiangplatform.com`，SSH 别名 `tts-erp-prod`）后在服务器上操作。白名单放行生产机；备份保留期与恢复点须核对云实例配置。原本地容器备份方案已归档，不能据此推断云库可恢复范围。 |
| 云主机 MinIO（与云 PostgreSQL 同机） | 运行 MinIO 容器 `tts-erp-minio`（端口 9000），生产机的 `MINIO_ENDPOINT` 直连该服务；浏览器经 `https://chen.daqiangplatform.com/minio/` 由生产机 Nginx 代理访问。 |
| 开发机 | 目前无专用测试机。手动验证时启动绑定 `127.0.0.1` 的临时实例。自动化测试使用 [隔离测试入口](../guides/agent-testing.md)。 |

使用 `tts-erp-prod` 前核对 SSH 指向。主干、已部署版本和运行开关分别核实，见[运行状态与日志](#运行状态与日志)。

云 PostgreSQL 到 HP desk 的物理热备备份见 [PG 物理热备](pg-standby-hp-desk.md)。

外部视频 FashionSigLIP 向量的 pgvector 表、只读快照、显式确认回填与验收命令见[视频向量 pgvector 接入](../design/video-search-pgvector.md)。生产 `vector` 扩展预检和快照上传属于该流程的一部分。

换装视频的智算云扉生成 Worker、边缘 QC 和 Google Drive 交付 Worker 见[换装视频运维](outfit-video.md)。

### 上传检索 GPU Worker

上传图片/视频的现场编码在装有原始 FashionSigLIP 环境的 Windows 主机执行。Worker 仅监听本机 `127.0.0.1:9765`，SSH 反向隧道把它映射到生产机同一回环地址；生产 API 默认请求 `http://127.0.0.1:9765/encode`，可用 `TTS_ERP_VIDEO_ENCODER_URL` 覆盖。隧道使用已有 SSH 配置，不新增公开端口或长期凭据。

在 GPU 主机从已验收代码执行幂等安装脚本。脚本复制 Worker 到 `%LOCALAPPDATA%\TtsErpVideoEncoder`，在当前用户启动目录注册 `TtsErpVideoEncoder` 与 `TtsErpVideoEncoderTunnel` 启动项，并检查两端健康状态：

```powershell
pwsh scripts/envsetup/install-video-encoder.ps1 -Mode DryRun  # 也可 --dry-run
pwsh scripts/envsetup/install-video-encoder.ps1 -Mode Apply
pwsh scripts/envsetup/install-video-encoder.ps1 -Mode Check   # 也可 --check
```

两个启动项均在进程退出 5 秒后重启，覆盖 Worker 崩溃和 SSH 断线。`Check` 只证明 HTTP 与隧道存活，模型是否可用仍由真实图片/视频编码验收；模型首次编码时加载，单路推理。图片和视频字节仅用于当前请求，不写入媒体库。生产只读验收必须同时覆盖 Worker 健康、真实图片/视频单位向量、全库 Top-100 和 API 错误语义。Worker 离线时上传返回 503，作品号检索不受影响。

### Drive 缩略图与单文件分享链接

检索页复用生产机已有 `tts-drive-oauth` 离线授权和作者明细索引，不复制授权内容到 ERP 日志或响应。迁移 `0142_video_search_drive_file_id` 后，API 直接读取 `video_search.videos.drive_file_id` 定位单个文件，不再为每次预览或点击下载作者 CSV。授权数据库路径仍可用 `TTS_ERP_DRIVE_OAUTH_DB` 覆盖。

结果卡通过 `GET /v2/video-search/thumbnail?awemeId=<作品号>` 懒加载 Drive `thumbnailLink`。代理只接受 Google `googleusercontent.com` 域名的 HTTPS JPEG/PNG/WebP，最大 5 MiB，响应私有缓存 5 分钟。OAuth access token 在进程内按有效期复用，避免每张结果卡重新刷新授权。未回填映射或 Drive 尚未生成缩略图时返回 404；任何图片加载失败都显示中性占位“预览加载失败”，不推断 Drive 尚未生成。发布验收需分别核对真实图片响应和失败占位。

新作者索引生成后执行 dry-run，再显式确认回填。只写 NULL，已有相同映射幂等跳过，不同映射中止且不写部分结果：

```bash
cd /opt/tts-erp
.venv/bin/python -m tts_erp_v2.video_search backfill-drive --dataset-id sq_v1
.venv/bin/python -m tts_erp_v2.video_search backfill-drive --dataset-id sq_v1 --confirm
```

用户点击“创建公开链接”时，`readwrite` 用户才可为该文件创建 `anyone/reader` 权限。已有公开权限的请求幂等返回 `permissionCreated=false`。未建作者索引的作品返回 404，不能根据作品号或本地路径猜链接。发布验收应选用已有明细索引的真实作品，分别核对首次创建与重复请求，未建索引作者单独验证错误语义。

财务双写、读源切换与历史账单核实见[财务设计](../design/finance-direct.md)和[上线观察清单](rollout-followups.md)。不要从某个版本已合并推断旧财务链路已停写。

### GitHub 下载

沿用 API 服务与现有 `/tts/` 反代。部署流水线自动应用 `0137_github_download`。
检查代理保留 Authorization、Git-Protocol、Range，关闭响应缓冲。元数据走 api.github.com，
文件经 GitHub 和限定的 CDN 域名，服务端处理跳转。令牌及下载票据不得写入排障记录。
下载票据依赖现有 ERP Fernet 配置。每进程最多同时转发一个文件和两个 Git 请求。
大仓库可选浅克隆。浏览器退出不吊销 Git 令牌，设备遗失可从下载页吊销。

移植自 [prettyleaf/gh-proxy v0.6.12](https://github.com/prettyleaf/gh-proxy/tree/5d1d137e3c56ce834fc32a355110cda71abaf972)
（[MIT](../../tts_erp_v2/proxy/github/LICENSE)）。`internal/ghurl/ghurl.go` 的路径分类对应 `proxy/github/urls.py`，
`internal/proxy/redirect.go` 和 `proxy.go` 的跳转、请求改写、响应过滤对应 `transport.py`。
沿用现有 HTTPX 传输。仅开放公开文件和 Git 读取，移除匿名模式、上游凭据、写入与超限直跳。
ERP 页面、会话、令牌和 Release 清单由项目接入层提供。

### MCP 接入检查

ERP API 启动时加载只读 [MCP 服务](../guides/mcp-server.md)。发布前在 API 虚拟环境核对 `mcp>=2.3,<3`，默认发布不会同步依赖。确认反向代理保留原始 Host、Origin 和授权头。发布后用 readonly Key 在 `/tts/mcp` 验证 `initialize` 和 `tools/list`。只检查 `/healthz` 无法确认 MCP 是否可用。原独立进程的迁移见接入指南。

## 中断批次核查与恢复

1. 先暂停该任务未来的定时提交，协调停止手动触发。打开批次详情，记录任务名、批次号、worker_instance（主机、父进程号、实例 UUID）、claim_id、child_pid、最后心跳与进度。子进程约每 15 秒独立写心跳。无心跳、心跳变旧、父进程消失或进度停滞都不能单独证明执行已停止。
2. 在原主机对照服务、进程树、日志、提交记录，确认领取后未启动或子进程确实退出。旧批次没有标识时须用服务停机记录与现场证据人工核实。服务端检查数据库执行锁及同机子进程。跨主机、连接中断、PID 复用或无法确认时保留阻塞，不尝试用时间阈值恢复。
3. 管理员填写停机依据，将仍为 running 的批次转到 needs_review。然后分别核对所有目标的尝试审计、业务唯一键和外部请求结果。记录可追溯的编号，禁止提交密钥或原始载荷。不能核实则停止，仍保留同名互斥。
4. 独立确认成功或失败并填写失败目标数。该步骤解除互斥，未来的定时提交可能立即发生。确认不会自动补跑。历史业务审计不改动。只有已人工确认全部失败、可安全重复的批次才允许另行补跑，原目标须仍符合资格。核对新批次 replay_of 后再恢复周期调度。409 或请求中断时先刷新核对，不重复操作。操作人、时间和依据在 integration.sync_run_reviews 中按 run_id 查询。
5. 发布前先应用兼容迁移。现有 systemd KillMode=mixed、TimeoutStopSec=600s。收到停止信号后调度与领取入口停止接受新工作，等待已领取子进程。超过窗口后逐一核查残留 running 和 needs_review，禁止按同名批量关闭。回退前排空在途任务，保留所有新增字段和审计表，旧版本无法提供新领取保护。

## 取消排队批次

在定时任务页打开批次记录，按批次号核对目标并填写取消理由。取消与领取竞争同一条 queued 记录。
如果已经领取，刷新查看进度，不终止进程。若网络中断，先刷新核对原批次。
取消后 CLI 等待返回非零，同名任务可再次提交。取消不产生业务尝试，不改变业务状态灯或 watchdog 的最近成功时间。
操作人与首次理由保存在 integration.sync_run_cancellations。回退应用时保留该表和已取消记录。

## 系统批次核查

`fx.sync` 和 `analytics.shop_fee_rate` 每批只有一个目标。按
`integration.sync_runs.id` 与同名 `integration.sync_jobs.extra->>'queue_run_id'`
对应，按 `queue_attempt` 核对每次审计。观察排队时长、开始时间、终态和实际产物。

| 结果 | 批次状态与核查 |
| --- | --- |
| 汇率 fetched、upstream_unchanged | succeeded，成功 1。核对快照时间与缓存期限 |
| 汇率 skipped | skipped，计数均为零。查 extra.reason 区分缓存新鲜与上游冷却，进程内冷却不跨批次 |
| 费率无 status，三项非负整数计数平衡 | succeeded，成功 1。零写入检查 skipped_reasons 和 UTC 当日店铺快照 |
| 明确失败或瞬时错误重试耗尽 | failed，失败 1。最多尝试两次，普通等待 5 秒，限流 60 秒 |
| 非预期结果、损坏目标、提交不明或子进程未写终态 | needs_review，计数均为零，无完成时间，继续互斥 |

父子进程均丢失可能遗留 running。遇到长期 running 或 needs_review，先停定时提交，
保留互斥，检查进程、批次日志、每次业务审计与上述产物，确认提交情况前禁止补跑或清状态。
关闭开关不会取消排队或阻止手动触发。发布与回退均核对两端 registry 版本，
版本变化选择 both。回退前暂停新提交、等待在途批次结束并核清未决结果，
再将两端回退至同一已验证 SHA，保留历史，避免旧入口重复执行。

## 发布与回退

**主路径是 GitHub Actions**(`.github/workflows/deploy.yml`,2026-12-01 起):

- master 的 `ci` 工作流绿灯后 `deploy` 自动发布 API 与 Sync Worker(同一 SHA,串行),无审批门。
- 发布脚本自带健康校验;任一失败时流水线自动把两个服务回滚到发布前记录的版本。
- 手动发布或回滚:Actions 页面触发 `deploy` 工作流,填入目标 SHA(回滚填旧的已验证 SHA)
  并选择范围(api / sync / both);也可以 re-run 历史成功的部署 run。部署历史见
  GitHub Environment `production`。
- 需要的仓库 secrets:`PROD_SSH_KEY`(生产机专用部署私钥)、`PROD_KNOWN_HOSTS`;
  可选 vars:`PROD_HOST`。
- 数据库迁移由部署流水线自动执行:正向部署(目标 commit 为当前部署的后代)且 `alembic/versions` 有变化时,`prod_deploy.sh` 在重启服务前自动执行 `alembic upgrade head`(生产机 `.env` 提供 `TTS_ERP_DB_URL`,置 `ALLOW_PROD_DESTRUCTIVE=1`);迁移失败即中止且不重启服务,旧代码继续运行。回滚部署(旧 SHA)与无迁移变化时不跑迁移,也不做 downgrade。发布与回滚均传 `--sync-deps`,只有 `pyproject.toml` 等依赖清单变化时才在生产机执行 `pip install -e .`,确保迁移和进程启动前依赖完整。

人工应急路径(流水线不可用时)仍保留,执行前核对目标主机、当前运行版本、数据库 schema
及依赖兼容性。API 和 Worker 使用独立发布目录及 systemd 单元，共用生产机的
`/opt/tts-erp/.env` 和 Python 虚拟环境。

- 仅页面或 API 变化时，发布 API。仅同步实现变化时，发布 Sync Worker。
- 两者都受影响时，先确定一个已通过验收的完整 Git SHA，核对共享 schema 和依赖兼容性，
  再串行把该 SHA 传给两个入口。记录各服务切换前后的版本和健康检查结果。
- 只更新 Worker 时，确认共享 venv 已满足目标依赖。API 发布的 `--sync-deps`
  会改共享 venv，使用前应核对两份代码的兼容性。

```bash
git fetch origin master
target_sha="$(git rev-parse origin/master^{commit})"
# 核对 target_sha 是否为已验证的发布提交
bash scripts/prod_deploy.sh --dry-run "$target_sha"
bash scripts/prod_sync_deploy.sh --dry-run "$target_sha"

# 由运维执行受影响的服务发布
bash scripts/prod_deploy.sh "$target_sha"
bash scripts/prod_sync_deploy.sh "$target_sha"

# 只读查询两个运行版本
bash scripts/prod_deploy.sh --verify-only
bash scripts/prod_sync_deploy.sh --verify-only
```

- **API** 由 [prod_deploy.sh](../../scripts/prod_deploy.sh) 构建、打包并部署到
  `/opt/tts-erp`，重启 API 后核对本机和公网的健康、登录页及前端构建 ID。
  回退时传入已验证的旧 API SHA 重新发布。`tts_erp_v2.prev` 是每次发布自动重建的
  应急代码副本，不作为长期回退资产。
- **Sync Worker** 由 [prod_sync_deploy.sh](../../scripts/prod_sync_deploy.sh) 从已提交的
  Git 对象打包到 `/opt/tts-erp-sync/releases/<sha>`。它预检 job 导入和 PostgreSQL
  连接，使用 systemd drop-in 切换工作目录，只重启 Worker，并检查本次启动的调度器日志。
  发布启动失败时尝试恢复此前配置。该脚本需要生产机已有系统级 `tts-erp-sync.service`。
- 两个发布入口均保留生产确认，人工确认后才允许用 `--yes` 运行非交互发布。
  数据库迁移由 `prod_deploy.sh` 在正向部署且 `alembic/versions` 有变化时自动执行
  （重启服务前 `alembic upgrade head`，失败即中止不重启）；回滚部署不跑迁移。
  agent 手动执行生产迁移仍按 [生产安全规则](../guides/agent-safety.md) 禁止。

```bash
bash scripts/prod_deploy.sh "$previous_api_sha"
bash scripts/prod_sync_deploy.sh --rollback "$previous_worker_sha"
```

Worker 回退使用生产机上保留的完整 SHA 目录，任一时刻只运行生产机实例。

## 运行状态与日志

在生产机执行：

```bash
systemctl is-enabled tts-erp.service tts-erp-sync.service nginx.service frps.service
systemctl status tts-erp.service tts-erp-sync.service
cat /opt/tts-erp/.deployed-commit
worker_dir="$(systemctl show tts-erp-sync.service -p WorkingDirectory --value)"
cat "$worker_dir/.deployed-commit"
curl --fail --silent --show-error http://127.0.0.1:9878/healthz
curl --fail --silent --show-error https://chen.daqiangplatform.com/tts/healthz
journalctl -u tts-erp-sync.service -n 50 --no-pager
systemctl list-timers '*logrotate*'
```

| 日志 | 轮转 |
| --- | --- |
| ERP API `/opt/tts-erp/logs/{stdout,stderr}.log` | `tts-erp-logrotate.timer` 每六小时检查，单个文件达到 20 MiB 时用 `copytruncate` 轮转并保留 5 份，规则在 `/etc/tts-erp/logrotate.conf`。 |
| Nginx `/var/log/nginx/*.log` | Debian `logrotate.timer` 每日运行，Nginx 规则保留 14 份。 |
| Sync Worker、frps | 由 systemd journal 轮转，分别用 `journalctl -u tts-erp-sync.service` 和 `journalctl -u frps.service` 查询。 |

`/healthz` 返回 `service: "tts-erp-v2"` 表示 API 进程响应。Worker 发布后还应查看近期
任务结果；依赖故障分别核对 PostgreSQL 和 MinIO。

采购价同步任务已退役：`miaoshou.purchase_price_clean` 已从调度注册和任务实现移除，
认证调用触发或重新启用返回 404。采购价唯一来源是人工维护的
`procurement.manual_product_costs`，`miaoshou.purchase_prices` 只保留历史数据。
Worker 发布后确认 `python -m tts_erp_v2.sync_worker.main list` 的输出不再包含该任务。
退役本身不删除历史采购数据、不新增数据库迁移；历史数据不再参与定价。

### 妙手采购单关联

新任务 `miaoshou.purchase_order_links` 每小时在妙手池运行一次，抓取妙手代发采购记录的
1688 `purchaseOrderSn` 与 TikTok `platformOrderSn` 多对多关联，写入
`miaoshou.tiktok_purchase_order_links`（新迁移建立，带 `active` / `removed_at` 软失效列）。
它只维护关联与 ERP 映射，不参与定价或盈利计算，也不新增 API 或页面。

- 增量游标：`miaoshou.sync_cursors` 中 `resource='purchase_order_links'`（Asia/Shanghai 自然日，
  下次回退一个自然日重叠）；每日全量标记：`resource='purchase_order_links_full'`。
  当天无标记时默认运行先全量扫描并在完整成功后写标记；同一天后续运行走增量。
- 分页或解析失败时游标与全量标记都不推进。全量核对只在完整分页成功后，对本次返回采购单中
  已移除的关联写 `active=false` / `removed_at`；响应中未出现的采购单保持原状。
- 映射歧义或订单未同步时保留外部关联行，`shop_pk` / `order_pk` 为空，并在
  `miaoshou.sync_issues` 记录 `resource='purchase_order_links'` 的未解决 issue。

只读核对示例：

```sql
SELECT resource, count(*) FILTER (WHERE resolved_at IS NULL) AS open_issues
FROM miaoshou.sync_issues WHERE resource = 'purchase_order_links' GROUP BY resource;

SELECT credential_id, resource, cursor_value
FROM miaoshou.sync_cursors WHERE resource IN ('purchase_order_links', 'purchase_order_links_full');

SELECT count(*) AS total, count(*) FILTER (WHERE active) AS active,
       count(*) FILTER (WHERE shop_pk IS NULL OR order_pk IS NULL) AS unmapped
FROM miaoshou.tiktok_purchase_order_links;
```

历史 raw 补关联使用人工脚本 `scripts/oneoff_backfill_miaoshou_purchase_order_links.py`
（复用 `backfill_purchase_order_links`），需在同时能访问数据库与 raw 冷库 MinIO 桶
（`tts-erp-raw-archive`，由 `RAW_ARCHIVE_MINIO_BUCKET` 覆盖）的环境执行。脚本同时支持
热库 `payload` 与冷库归档对象（校验 `fields_sha256` 与 `payload_hash`，不一致跳过），
按批可重复执行，不新增 raw 行，不软失效已有关联。该脚本为人工入口，不注册定时任务。
上线检查应以实际任务审计、游标、issue 与关联行计数为准，不在文档中预设生产结果。

Worker 资源核验（2026-12-11）：生产机已扩容至 4 GiB，系统识别约 3.8 GiB，
并有 2 GiB swap。调度器使用三个独立线程池，避免长任务阻塞其他类别。

| 类别 | 并发上限 | 任务 |
| --- | --- | --- |
| TK（`tiktok`） | 3 | 订单、订单详情、商品、物流、售后、财务 |
| 系统（`default`） | 2 | Token 续期、汇率、图片镜像、店铺费率、利润预测、售后原因提醒、原文冷归档、供应商保留期清理 |
| 妙手（`miaoshou`） | 2 | 采集箱、搬家记录、包裹、采购单关联 |

合计最多 7 个一次性子进程，每个任务保持 `max_instances=1`、合并错过的触发和启动错峰。
店铺仍在单次任务内顺序同步，原有上游限流重试保持生效。
独立的 `tts-erp-bi-preagg.timer`、每日通知进程仍按各自托管方式执行。
发布脚本在 `90-release.conf` 中同时设置工作目录、`MemoryHigh=1536M` 和
`MemoryMax=2G`，限额覆盖调度器及所有子进程；发布失败时一并恢复此前配置。
新配置替代原 `320M/400M` 限额，给 API、Nginx、frps、BI 及系统保留内存空间。
发布后检查 `journalctl -u tts-erp-sync.service` 是否有 OOM，以及
`systemctl show tts-erp-sync.service -p MemoryCurrent -p MemoryPeak -p MemoryHigh -p MemoryMax`。

本次扩容开机时 cloud-init 重新生成了 SSH 主机密钥。控制台确认新指纹后，应同步
更新本机及运维机的 `known_hosts` 和仓库 Secret `PROD_KNOWN_HOSTS`，避免自动部署失败。

### 生产 MinIO 预签名

生产机的 `MINIO_ENDPOINT` 直连云主机 MinIO（端口 9000）。浏览器经
`MINIO_PUBLIC_HOST=https://chen.daqiangplatform.com/minio` 访问时，生产机
Nginx 的 `/minio/` 段（`/etc/nginx/snippets/proxy-to-aliyun-minio.conf`）转发到 MinIO；
`MINIO_PRESIGN_ENDPOINT=chen.daqiangplatform.com` 用于匹配浏览器请求的 Host。
改动后在资产管理中核对上传、播放和拖动进度。

## 每日视频控制系统的独立交付

每日控制的生产迁移、API/UI 发布、Windows 执行端接入、独立通知服务及旧 cron 切换，
按[专用切换手册](../video-publish/daily/rollout.md)串行执行。现有 API 发布脚本不会安装或启用
`tts-erp-daily-notifications.service`，也不会替换 Windows skill 或创建 harness 定时任务；
已安装的单元会随 API 发布一并重启（该进程同时承担提醒和 30 秒批次推进，不能停留在旧代码）。
通知服务由人工安装及启用，运行版本需与共享 schema 兼容；检查其健康文件和只读队列指标，
不能用 API `/healthz` 代替通知服务检查。

## 前端 release 资源（2026-12-12 起）

前端 release（`build-<hash>` 目录 + `release.json` 指针）存放在代码树之外的
`/var/www/tts-erp-frontend/`，生命周期与 `tts_erp_v2/` 目录替换无关：

- `prod_deploy.sh` 先把新 release 复制到该目录并原子翻转 `release.json`，再做
  代码替换、迁移、重启、校验；校验通过后按 mtime 保留最近 10 个 `build-*`
  目录加指针活动版本，其余裁剪。发布与回滚（旧 SHA 重新发布）都走同一条路径。
- 应用经 `.env` 的 `TTS_ERP_FRONTEND_DIR=/var/www/tts-erp-frontend` 读取
  manifest；未设置时回退到包内 `tts_erp_v2/static/frontend/`（本地开发与测试）。
- Nginx 用 `alias` 直发 `/tts/static/frontend/`：内容寻址资源带
  `Cache-Control: public, max-age=31536000, immutable`，`release.json` 为
  `no-store`。服务重启、代码目录替换均不影响资源可达性。
- 服务端渲染的加载占位符带 20 秒看门狗：入口脚本未接管时按标签页一次性自动
  刷新，再次失败显示明确提示；页面 chunk 加载失败由前端 `lazyLoader` 一次性
  自动刷新兜底。持有多老的文档都能在保留窗口内加载到对应资源。

## 旧路径开关退役（2026-12-10）

物流同步固定读取本店非终态运单，广告计划级覆盖固定读取
`plugin.ad_coverage_daily`；商品级覆盖仍读取 `plugin.ad_daily`。
鉴权与页面权限固定强制执行。没有新旧路径或 off/shadow 运行模式。
历史归档、业务表及配置 revision 审计字段保留，本次无数据库迁移。
BI 的 `TTS_ERP_BI_PREAGG_READ` 开关已于 2026-12-18 移除，预聚合读取固定开启；缺表、缺列、覆盖不全、版本不符或快照过期时仍自动回退现算。

2026-12-12 已完成随部署清理：生产 `.env` 中的 `TTS_ERP_AUTH_MODE`、
`TTS_ERP_AD_COVERAGE_READ_SOURCE` 与 Worker drop-in
`91-logistics-target-source.conf`（仅含两个退役变量）均已移除；
Nginx 的 v1 死路由（`/css/`、`/js/`、`/assets/`、`/pi-web` 及兜底
`location /`，上游 frp 已停）已删除，未匹配路径返回 404。尚未完成切换的
其他环境仍须先用既有受保护工具回填运单和广告覆盖数据并核对结果。回退到退役前
版本时，必须同时恢复旧版本依赖的配置（Worker 物流 `on`、API 广告
`ad_coverage_daily`、全局及页面鉴权 `enforce`），再按标准流程重启并核验。
不要通过恢复 off/shadow 来回退权限。

2026-12-12 生产库盘点：`public` schema 仅剩 `alembic_version`（head 0112），
`public.fn_touch_updated_at()` 在，全部业务表位于 v2 域 schema，无 v1 残表，
本次无删除动作。前端服务端渲染占位符的 20 秒看门狗正/负向路径均已在浏览器
验证：入口脚本正常时占位符被接管并清除重载标记；入口资源缺失时按标签页一次性
自动刷新，再次失败改显示明确提示且不循环刷新。

2026-12-12 用户确认删除生产机回退资产：`tts_erp_v2.prev` 应急代码副本、
`.env.bak*`（5 个历史备份）与 `/etc/nginx/backup/` 旧 Nginx 配置备份均已删除
（`tts_erp_v2.prev` 由 `prod_deploy.sh` 在下次发布时自动重建）。回退统一走
`deploy.yml` 重发已验证 SHA，不再依赖本机备份文件。

## 本地验证

使用 Python 3.13+。安装依赖和启动回环实例的步骤见
[测试指南](../guides/agent-testing.md#6-本地启动与手动验证)。`scripts/test_deploy.sh`
对应已退役的测试发布流程，不再用于当前环境。自动化测试、模板刷新和残留临时库处理按测试指南执行。

## 故障排查

| 症状 | 检查方式 |
| --- | --- |
| TikTok `106001 invalid sign` | 用虚构凭据对照[签名测试向量](../../tests/proxy/test_tts_signing.py)和[客户端请求测试](../../tests/proxy/test_tts_shop_client.py)。 |
| TikTok `105005 Access denied` | 在 Partner Center 检查 app scope 和店铺授权。 |
| TikTok `36009004 PageSize is required` | 核对 Request Body 字段和 [分页实测](../reference/tiktok-open-api-pagination.md)。 |
| `?shop_id=` 没有过滤 | 从 `GET /v2/commerce/channel-accounts` 查内部 `shop_pk`。 |
| 页面卡在"正在加载页面" | 占位符 20 秒看门狗会自动刷新一次；仍失败时按 F12 看资源请求状态。旧文档引用的 release 在 `/var/www/tts-erp-frontend/` 保留窗口内应可达，缺失说明被提前裁剪或 Nginx `alias` 未生效；对照"前端 release 资源"一节核对 `release.json` 指针与目录内容。 |
| PostgreSQL 连接失败 | 应用对新建连接有 3 次重试（间隔 0.5s/1.5s）和 5s 建连超时。若日志持续出现 `database connect attempt` 或 `server closed the connection unexpectedly`，检查云库安全组/白名单、生产机到云库的网络，以及 `/opt/tts-erp/.env` 的 `TTS_ERP_DB_URL`。本地测试容器只承载测试库，不承载生产数据。 |
| 同步数据未更新 | 查看生产机的 Worker journal 和 `integration.sync_jobs` 的近期结果。 |

当前端点见 [外部 API](../api/external-api.md)，数据库结构见 [schema 索引](../schema/README.md)。
历史切流材料见 [文档归档](../archive/README.md)。

### 商品主图镜像队列

`spu.image_mirror` 每 30 分钟提交一个 system 目标。上线前确认旧任务退出，上线后按 queue_run_id 和 queue_attempt 核对每次尝试的唯一审计。总行数包含未换图的商品，写入行数统计数据库回写。没有失败行即成功，部分失败记一个部分完成目标，全部失败记一个失败目标。

核对当前 URL 派生键与数据库键的匹配率、未关闭镜像问题及抽样对象可读性。回写中断后先检查对象，已有且大小合法时复用，查询异常时保留问题且不覆盖。结果不明先核查，避免重复执行。回滚前暂停该任务触发，排空批次并处理待核查记录，再一起回退调度、Worker、API 和页面。保留对象及历史审计。

若业务审计已完成而批次落库中断，管理员核对停止依据和对象后可选“核实部分完成”。仅接受最新关联审计已成功结束且行数表明部分失败的镜像任务。核查表 action=succeeded 表示确认该业务审计，evidence.outcome 和批次状态均为 partial，不开放失败批次补跑。

### 采购助手供应商过期清理

`buy_assistant.supplier_retention` 每小时提交一个 system 目标。手动触发保留 readwrite 及以上权限与 Cookie CSRF 校验，拒绝指定店铺，不接受自定义保留期或物理删除指令。只软删未删除且更新时间严格早于 7 天前的记录。恰好 7 天仍有效，重新上报可恢复。每次尝试沿用原业务审计，rows_total 和 rows_updated 都是本次软删量，零行成功。

上线前和上线后连续 7 个完整日，在批次结束后用同一口径记录以下只读统计。核对清理后残留，注意区分扫描后才跨过边界的记录。

```sql
SELECT count(*) FILTER (WHERE deleted_at IS NULL AND updated_at >= now() - interval '168 hours') AS valid,
       count(*) FILTER (WHERE deleted_at IS NULL AND updated_at < now() - interval '168 hours') AS expired,
       count(*) FILTER (WHERE deleted_at IS NOT NULL) AS deleted
FROM plugin.buy_assistant_suppliers;
```

同值复活不写字段变更日志。若仅本任务软删、仅上报恢复、无物理删除或导入，且区间内无跨界执行、审计完整，则复活次数等于期初 deleted 加期间成功审计 rows_updated 合计减期末 deleted。按实际次数统计，同一供应商可能重复复活。条件不满足时标注未知，核对异常批次及业务记录。

回滚前暂停触发，排空运行中和排队批次，处理待核查记录，再一起回退 Worker 和 API。保留已有软删状态与历史审计。

### 利润预测队列验收与回退

`analytics.profit_forecast` 每 5 分钟检查一次，由系统池处理一个 system 目标。观察越南时间 23 点、次日 00:04、00:05 和 01 点。核对 `integration.sync_runs.id` 与 `integration.sync_jobs.extra` 中的 queue_run_id、queue_attempt、expected_slot。批次详情的 forecast_run_ids 可查询日结、盘中和影子模型的 UUID。只在隔离环境模拟时钟，生产不修改历史数据或时间。

用下列只读查询对照近期审计和实际产物。缺失编号保留为空，按已启用的模型分支判断。

```sql
SELECT j.extra->>'queue_run_id' AS queue_id, j.extra->>'queue_attempt' AS attempt,
       j.extra->>'expected_slot' AS slot, j.status, x.kind, x.business_id,
       r.as_of_date, r.cutoff_at AT TIME ZONE 'Asia/Ho_Chi_Minh' AS cutoff_vn,
       r.model_version, r.strategy, r.valuation_basis, r.manifest->'data_flags' AS flags
FROM integration.sync_jobs j
CROSS JOIN LATERAL (VALUES ('daily', j.extra->>'run_id'),
                           ('intraday', j.extra#>>'{intraday,run_id}'),
                           ('shadow', j.extra->>'shadow_run_id')) AS x(kind,business_id)
LEFT JOIN reporting.profit_forecast_runs r ON r.run_id = x.business_id::uuid
WHERE j.job_name = 'analytics.profit_forecast' AND j.started_at >= now() - interval '26 hours'
ORDER BY j.started_at, x.kind;
```

检查 V15 的 stage-eb-v15、age_half、as_of 和产物类型。production_daily 对应越南昨日，cutoff 是今日零点。production_intraday 对应当天，cutoff 为该小时内实际观测时刻。日结重复引用相同 UUID 属正常情况。盘中关闭不要求盘中产物，模型未完整配置时只核对结算。首次模型晚于日结时检查 pending_first_close，不倒填。影子模型单独核对。检查失败阶段和已提交产物，当前时段缺项等待下个 tick，过期时段仅记录缺口。未知结果先核查，不强制重跑。

回退前暂停该任务的触发，排空在途批次并核实待核查项，同步回退 API 和 Worker。保留已发布预测、结算结果、原业务审计和队列记录。

### 系统任务迁移后复查

按[定时任务长期复查清单](system-jobs-followups.md)记录自然批次、换日、负载和外部副作用。未取得发布授权前只做隔离验证。
