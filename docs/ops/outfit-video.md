# 换装视频生成、QC 与 Drive 运维

## 运行组件

| 组件 | 入口 | 职责 |
| --- | --- | --- |
| ERP API | 现有 `tts-erp.service` | 素材、批次、派发、QC、Drive 下载和导出 API |
| 生成 Worker | `tts-erp-outfit-generation.service` | 智算云扉实例、ComfyUI 执行、raw/final 归档、自动 QC 入队 |
| 边缘 QC | 现有 Windows `tools/video_qc` 节点 | 下载冻结输入、机器检查、修复复检、证据回传 |
| Drive Worker | `tts-erp-outfit-delivery.service` | 合格原片/修复副本的 resumable upload 与元数据核验 |

生成 Worker 全进程处理生成批次，不能再启动第二个 `video_generation.worker` 或兼容的 `runninghub.worker` 消费者。Drive Worker 是独立消费者。API 进程不执行本地模型或后台生成循环。

## 配置

生产私有 `/opt/tts-erp/.env` 除现有数据库、MinIO 和鉴权配置外，还需要：

- 供应商 API Key 通过「运行配置 → 业务配置 → 凭证管理」或独立页面「供应商管理」（`/v2/pages/video-providers`）保存，加密存入 `config.runtime_config_secrets`；Provider Profile 保存 `secret://vg-<id>-<短哈希>-api-key` 引用（凭证名由 Profile ID 确定性生成，含短哈希避免归一化碰撞），不在 `config` 或普通业务表保存明文。旧的 `env:AIGATE_API_KEY` 引用仍兼容读取，但新建 Profile 不再默认环境变量。
- 在「供应商管理」页面配置 AIGate Profile 的请求接口 `baseUrl`、区域、SKU/GPU 型号、私有镜像与 SSH host key；workflow binding 仍通过 `POST /v2/video-generation/providers/{id}/workflow-bindings` 绑定。SSH 也可使用 `AIGATE_SSH_KNOWN_HOSTS`，未知主机密钥必须拒绝。
- `GOOGLE_DRIVE_DELIVERY_PARENT_ID`：专用 Shared Drive 中目标目录的 file ID。
- `TTS_ERP_DRIVE_OAUTH_DB`：沿用现有离线 OAuth 数据库，默认 `/var/lib/tts-drive-oauth/oauth.sqlite`。授权身份需要目标 Shared Drive 的文件创建、读取、上传和下载权限。
- `RUNNINGHUB_SPOOL_DIR`：可选的生成临时文件目录；名称保留用于兼容，不代表启用 RunningHub。

OAuth 数据库、AIGate 密钥、SSH 私钥和 Drive resumable URI 不进入 Git、浏览器、普通业务表或日志。新下载链路不调用公共分享接口，不创建 `anyone/reader`。

## 安装与启停

合并部署并完成自动迁移后，由生产操作者安装两个系统单元：

```bash
cd /opt/tts-erp
install -m 0644 scripts/systemd/tts-erp-outfit-generation.service /etc/systemd/system/
install -m 0644 scripts/systemd/tts-erp-outfit-delivery.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tts-erp-outfit-generation.service tts-erp-outfit-delivery.service
systemctl status tts-erp-outfit-generation.service tts-erp-outfit-delivery.service
journalctl -u tts-erp-outfit-generation.service -u tts-erp-outfit-delivery.service --since today
```

停止或回退应用代码前，先停止新批次派发，核对在途 Attempt、远端实例、QC 租约和 Drive 上传。保留生成、QC、交付与导出记录，不回退迁移，不删除证据。实例释放结果未知时按既有唯一资源名核对，不重跑视频或假定停止计费。

## 验收顺序

1. 在隔离环境运行生成、QC 和 Drive fake 测试。`--once` 入口也只能在隔离环境使用，禁止对生产库做 dry-run 探测。
2. 使用无计费的 dry-run 批次验证素材冻结、raw/final 归档、自动 QC 入队与下载门禁；dry-run 结果不代表真实生成质量。
3. 用真实但明确授权的 Drive 测试目录验证预生成 file ID、分片上传、SHA-256、`canDownload`、Range、ZIP 和 manifest。 OAuth 与 Drive 权限分别核对。
4. 最后由操作者显式确认一次真实 AIGate live 派发，核对供应商账单、远端任务、实例释放、实际 QC 证据和合格下载。页面显示配置或 dry-run 成功不等于真实付费链路已经验收。

## 异常核对

- **生成或提交回执未知**：沿用 Attempt/ProviderResource 的远端 ID 和 fencing 核对，禁止直接再开实例或重提 prompt。
- **QC 租约过期**：由合格节点重新领取原任务，旧租约不能覆盖新结果；技术重试不新建 GPU 任务。
- **Drive 上传失败**：检查 `media.drive_deliveries.error` 和 Worker 日志。上传租约默认 30 分钟，每个远端分片确认后续租；过期 uploading 才重新领取。已有 file ID 时先读取 Drive 元数据，哈希与权限均符合才恢复 ready，禁止盲目新建文件。
- **下载资格关闭**：核对文件是否回收站、SHA-256/大小是否一致、`capabilities.canDownload` 是否仍为 true。页面不能人工覆盖。
- **ZIP 重复请求**：ready 返回同一导出；pending 返回 409，先核对原请求是否仍在执行；error 可按相同 `requestId + deliveryIds` 重试。不同内容复用 requestId 返回 409。
- **配额或权限错误**：保持 error，修复目标 Shared Drive 配额/权限后再核对，不切换公共链接，不删除历史对象。
