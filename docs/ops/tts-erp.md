# tts-erp 部署与运维

## 部署拓扑

| 位置 | 生产职责 |
| --- | --- |
| 生产机（`85.189.59.112`，SSH 别名 `tts-erp-prod`；原 IP `207.57.126.199`，因供应商原因更换） | Nginx 接收 `https://chen.daqiangplatform.com/tts`，保留 `/tts` 前缀转给本机 `127.0.0.1:9878`。系统级 `tts-erp.service` 从 `/opt/tts-erp` 运行。系统级 `tts-erp-sync.service` 从 `/opt/tts-erp-sync/releases/<sha>` 运行。Nginx、frps、API、Sync Worker 均配置开机自启。 |
| 云 PostgreSQL（`47.104.129.50:5432`，凭据见生产机 `/opt/tts-erp/.env`） | 生产数据库。白名单放行生产机；备份策略见 [pg-backup-design](pg-backup-design.md)。 |
| HP desk（`schan@192.168.31.223`，SSH 别名 `daqiang`） | 运行 MinIO、frpc 与本地测试用 PostgreSQL 容器(`postgres`,仅测试/开发库)。生产机经 frp 的 `127.0.0.1:6005` 访问 MinIO；`/minio/` 仍经 `:6008` 转到 HP desk 网关。 |
| 开发机 | 目前无专用测试机。手动验证时启动绑定 `127.0.0.1` 的临时实例。自动化测试使用 [隔离测试入口](../guides/agent-testing.md)。 |

> 2026-12-01 核实：生产 PostgreSQL 已迁移到云实例，HP desk 的 `postgres` 容器只剩
> `tts_erp`(旧本地库,rev 0076)与 `tts_erp_test_template` 等测试库，不再承载生产数据。
> 本文早期版本"HP desk 承载生产 PostgreSQL"的描述已过期。

发布前请确认本机和 HP desk 的 SSH 配置里，别名 	ts-erp-prod 的 HostName 已指向当前生产 IP 85.189.59.112。

HP desk 上的旧 API、Sync Worker、Publish Worker 均已停止并关闭开机自启。
旧 Sync Worker 的单元、代码和配置保留供回退。旧插件地址 `http://207.57.126.199:6007`
的上游已停止，生产接入使用 HTTPS 公网入口。

迁移时核实的版本为 API `0b92d97d`、Sync Worker `723779dd`。前端迁移、调度注册等
主线代码的状态以 Git 为准，现场运行版本用下面的只读命令查询。

## 发布与回退

**主路径是 GitHub Actions**(`.github/workflows/deploy.yml`,2026-12-01 起):

- master 的 `ci` 工作流绿灯后 `deploy` 自动发布 API 与 Sync Worker(同一 SHA,串行),无审批门。
- 发布脚本自带健康校验;任一失败时流水线自动把两个服务回滚到发布前记录的版本。
- 手动发布或回滚:Actions 页面触发 `deploy` 工作流,填入目标 SHA(回滚填旧的已验证 SHA)
  并选择范围(api / sync / both);也可以 re-run 历史成功的部署 run。部署历史见
  GitHub Environment `production`。
- 需要的仓库 secrets:`PROD_SSH_KEY`(生产机专用部署私钥)、`PROD_KNOWN_HOSTS`;
  可选 vars:`PROD_HOST`。
- **数据库迁移永远是人工操作**,不在任何流水线内;发布脚本检测到新 alembic 迁移只警告。

发布与回退统一走上面的 GitHub Actions,不再保留人工发布流程。`deploy.yml` 内部调用
[prod_deploy.sh](../../scripts/prod_deploy.sh) 与 [prod_sync_deploy.sh](../../scripts/prod_sync_deploy.sh)
完成打包、systemd 切换与健康校验:API 部署到 `/opt/tts-erp`,Sync Worker 部署到
`/opt/tts-erp-sync/releases/<sha>`,两者共用生产机的 `/opt/tts-erp/.env` 和 Python 虚拟环境。
这两个脚本只是流水线的执行机制,不再是独立的发布入口;流水线不可用时的人工应急直接执行
前,须核对目标主机、当前运行版本、数据库 schema 及依赖兼容性。

- 两个脚本支持 `--dry-run` 预检和 `--verify-only` 只读查询运行版本,供排查时使用。
- **数据库迁移永远是人工操作**,按 [生产安全规则](../guides/agent-safety.md) 单独处理。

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
任务结果；依赖故障分别核对 PostgreSQL、MinIO 和 frp。

采购价同步停用核验（2026-11-26）：`miaoshou.purchase_price_clean` 的注册入口已注释。
按上面的 `deploy` 工作流发布 Sync Worker 版本并重启后，确认本次启动的调度器日志不再注册
该任务，运行 `python -m tts_erp_v2.sync_worker.main list` 的输出也不再包含该任务。
发布后连续 24 小时确认它没有新的执行记录；旧 Worker 进程退出前仍可能继续调度，
只发布 API 不会停用采购价同步。历史采购数据保留，采购价由人工维护。

Worker 资源核验：生产机约 1 GiB 内存、无 swap，Worker systemd 上限为
`MemoryMax=400M`。代码将全局任务子进程并发限制为 2；不要只提高此上限而不增加
主机内存。发布后检查 `journalctl -u tts-erp-sync.service` 是否仍有 OOM，以及
`systemctl show tts-erp-sync.service -p MemoryCurrent -p MemoryPeak`。

### 生产 MinIO 预签名

生产机的 `MINIO_ENDPOINT=127.0.0.1:6005` 用于应用经 frp 访问 MinIO。
浏览器经 `MINIO_PUBLIC_HOST` 的 `/minio` 路径访问时，HP desk 网关向 MinIO
转发 `Host: 127.0.0.1:9000`。生产机的 `MINIO_PRESIGN_ENDPOINT=127.0.0.1:9000`
用于匹配该请求头。改动后在资产管理中核对上传、播放和拖动进度。

## 每日视频控制系统的独立交付

每日控制的生产迁移、API/UI 发布、Windows 执行端接入、独立通知服务及旧 cron 切换，
按[专用切换手册](../video-publish/daily/rollout.md)串行执行。现有 API 发布脚本不会安装或启用
`tts-erp-daily-notifications.service`，也不会替换 Windows skill 或创建 harness 定时任务。
通知服务由人工安装及启用，运行版本需与共享 schema 兼容；检查其健康文件和只读队列指标，
不能用 API `/healthz` 代替通知服务检查。

## 本地验证

使用 Python 3.13+。安装依赖和启动回环实例的步骤见
[测试指南](../guides/agent-testing.md#本地启动与手动验证)。`scripts/test_deploy.sh`
对应退役的 HP desk 测试发布流程。自动化测试、模板刷新和残留临时库处理按测试指南执行。

## 故障排查

| 症状 | 检查方式 |
| --- | --- |
| TikTok `106001 invalid sign` | 对照 [HMAC 签名规范](../reference/tiktok-hmac-signing.md) 检查 canonical 参数。 |
| TikTok `105005 Access denied` | 在 Partner Center 检查 app scope 和店铺授权。 |
| TikTok `36009004 PageSize is required` | 核对 Request Body 字段和 [分页实测](../reference/tiktok-open-api-pagination.md)。 |
| `?shop_id=` 没有过滤 | 从 `GET /v2/commerce/channel-accounts` 查内部 `shop_pk`。 |
| PostgreSQL 连接失败 | 先确认 HP desk 的 PostgreSQL 容器和 frpc，再核对生产机的 frps 与数据库隧道。 |
| 同步数据未更新 | 查看生产机的 Worker journal 和 `integration.sync_jobs` 的近期结果。 |

当前端点见 [外部 API](../api/external-api.md)，数据库结构见 [schema 索引](../schema/README.md)。
历史切流材料见 [文档归档](../archive/README.md)。
