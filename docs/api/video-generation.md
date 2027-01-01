# 多供应商视频生成

入口 `/v2/pages/runninghub`，API 前缀 `/v2/video-generation`。页面内以 `#create`、`#generation`、`#quality`、`#downloads` 连接选材、生成、机器质检和 Google Drive 下载；独立页面 `/v2/pages/video-providers`（供应商管理）配置供应商的请求接口、API Key 与实例参数。上游以 `workflowId + workflowVersion` 创建批次，在「确认批次派发」弹窗自动读取供应商 Profile 与 GPU 规格并自动估算，用户勾选付费确认并确认启动。该模块不调用 TikTok 写接口，也不自动发布。

新工作区只提供智算云扉。RunningHub adapter 与旧 `page:video-generation` 权限仅用于历史数据和授权兼容，页面不发起新的 RunningHub 批次。页面顶部标签栏以 hash 切换「创建生成 / 生成管理 / 质检管理 / 内容下载」四个工作区，切换时保留创建页的步骤与已选素材。创建页读取供应商 Profile，未启用 AIGate 时明确提示并禁止保存计划。创建页为三步向导（上传服装图片、选择参考视频、生成视频，向导仍用节点进度条）：

- 默认不预选任何服装图片或参考视频。第一步可从公共素材库选择或批量上传本地服装图片（JPG/PNG/WebP/GIF）：上传不跳页，队列全部完成后只刷新一次图片列表，成功提示列出文件名，并自动入库、选入本批；图片按名称/标签跨页搜索（点「查询」后由服务端按 keyword 过滤，分页文案标明搜索总数），支持鼠标拖选追加和从已选图片起拖取消，翻页后保留已选；只读账号显示只读说明并禁用上传。
- 第二步参考视频按素材包文件夹呈现，不进入文件夹也能在卡片内用左右箭头或键盘 ← → 切换预览并点击放大播放；进入文件夹后可按缩略图条或上一段/下一段切换和勾选，也支持键盘 ← →（焦点在输入框或打开弹窗时不切换）；「全部参考视频」与素材包内都支持名称/标签搜索（点「查询」后生效，无匹配只显示单一空态）；「全部参考视频」只加载前 200 条，卡片和文件夹内提示总数、实际显示段数及搜索/整包加入的作用范围；空文件夹禁用进入与整包加入；整包加入先弹确认框，写明将加入段数、其中已在本批段数和按当前图片数将生成的任务数，确认后按文件夹顺序追加并替换该文件夹已在本批的视频；清空已选也先确认；返回上一步后已选素材包视频名称仍保留。
- 第三步「确认生成计划」显示待保存/已保存、按当前选择将生成的任务数（图片数 × 参考视频数）、中文供应商与工作流说明和人类可读的输出规格，并列出已选服装图片与参考视频清单。保存调用 `POST /batches` 创建待派发批次后打开派发窗口；关闭窗口不会丢弃已保存批次，页面保留「待派发 · N 个任务」并提供「继续派发」；如果修改了已选素材，则换用新的 `requestId`，页面提示上一条待派发批次保留在「生成管理」。派发窗口自动读取已启用的智算云扉配置与区域对应的 GPU 规格，自动选中首个规格并自动估算，用户改动供应商、区域、规格或卡数时重新读取或估算；仍须手动勾选付费确认并点击「确认启动」触发唯一的 `/start` 路径。

生成 final Artifact 后自动进入边缘 QC；只有机器最终 `通过` 的原片或复检通过的修复副本才登记 Drive 交付。

## 固定合同

`POST /batches` 的输入：

```json
{
  "requestId": "upstream-stable-id",
  "workflowId": "motion-sol16",
  "workflowVersion": 1,
  "mode": "dry-run",
  "items": [
    {
      "productImage": {"assetId": "123"},
      "referenceVideo": {"assetId": "456"},
      "seed": 123456
    }
  ]
}
```

每个 item 生成一个任务。素材只能是 ERP 中 ready 的媒体资产 ID，图片与视频分别校验 kind；服务端冻结素材快照。`seed` 可省略并由服务端生成。其他提示词、模型、节点、帧率和分辨率属于不可变 workflow binding。

| workflowId / version | 供应商 | 输出与基准 |
| --- | --- | --- |
| `outfit-h3@1` | RunningHub | 原 5 秒工作流；外部 workflowId 仍为 `2111762608670990337`；无文档基准 |
| `motion-sol16@1` | 智算云扉 | 720×1280、24 fps、360 帧、15 秒静音 H.264；233.53 秒/任务 |
| `motion-sol@1` | 智算云扉 | 同输出规格；271.50 秒/任务 |

创建按 `requestId + requestHash` 幂等。同一 ID 不同正文返回 409。创建只保存 PLANNED 批次，不启动付费操作。

## Profile 与 workflow binding

- `PUT /providers/{id}`：创建或更新 Profile，字段包括 provider、credentialRef、apiKey（只写）、config、concurrency、priority、enabled。密钥只能使用配置中心 `secret://<凭证名>` 引用或历史 `env:`/`integration:` 引用，不能写入 config。传 `apiKey` 时服务端加密写入运行配置凭证（`config.runtime_config_secrets`），Profile 保存 `secret://` 引用并返回凭证指纹，不回显明文；未显式指定引用时新建 Profile 默认绑定 `secret://vg-<id>-<短哈希>-api-key`（由 Profile ID 确定性生成），写入前处于未配置状态。供应商管理页面通过运行配置凭证管理写入和轮换 API Key。
- `POST /providers/{id}/workflow-bindings`：传完整 API graph + validation，或引用已有 `workflowVersionId`。保存前校验 provider、逻辑 workflowId/version、外部 workflowId 和节点映射。
- `GET /providers`、`GET /workflows`：读取可用 Profile 和固定合同；响应不返回 credentialRef 或秘密。Profile 返回 `credential` 元数据（来源、凭证名、指纹、更新时间、是否已配置或归档）。
- `GET /providers/{id}/skus?areaName=华东一区`：实时查询供应商 SKU 规格。返回不代表实时库存或可用余量。

RunningHub 绑定保存时使用外部数字 workflowId；启动后走原有任务链，不创建 GPU resource。AIGate 绑定保存逻辑 workflowId，启动时按卡数创建 `ProviderResource`。

## 预估与启动

`POST /batches/{id}/estimate`：

```json
{"providerProfileId":"aigate-east1","skuName":"5090-32GB","gpuCount":2}
```

服务端计算：

```text
estimatedSeconds = ceil(jobCount / gpuCount) × benchmarkSeconds
estimatedCompletedAt = 当前 UTC 时间 + estimatedSeconds
```

预估不含实例开机、模型与素材下载、云端排队和人工复核。没有基准的 workflow 返回 422 `ESTIMATE_UNAVAILABLE`。前端只渲染服务端结果，并把时长格式化为人类可读文本（例如 480 秒显示「约 8 分钟」）；派发窗口在规格与卡数确定后自动调用 estimate，自动估算失败时提供「重新计算预计时间」手动重试。live 批次仍必须勾选付费确认并点击「确认启动」才会调用 start。

`POST /batches/{id}/start` 在预估字段上增加 `confirmPaid`。live 必须为 true。服务端校验 Profile enabled、provider 与 workflow 匹配、binding 存在及外部 workflowId 一致，然后冻结配置：

- AIGate：创建恰好 gpuCount 个资源。live 从 PLANNED 开始 provision；dry-run 使用 READY 的本地模拟资源。
- RunningHub：沿用原凭据配额和外部 workflowId，不创建 ProviderResource。

同参数重复 start 返回原批次，不重复建资源；不同参数返回 409。`POST /batches/{id}/cancel` 停止新派发并进入取消/终止流程。

## 云扉实例池

每个单卡资源同一时刻只运行一个 Attempt，完成后在批内复用。Profile 的 `concurrency` 是跨批次共享的全局任务配额，gpuCount 只决定本批资源数。每批任务完成、取消或终止后释放实例；只有成片 raw/final 均持久化到 MinIO 才算成功。

AIGate Profile 需要：

- `areaName`、`skuName` 或 `gpuModel`、`imageId`、`imageType`；首版建议华东一区、单 RTX 5090 32 GB。
- 私有镜像预装经验证的 ComfyUI、模型、固定 workflow runner 和 HTTPX。实例本地可用空间建议至少 100 GB，共享模型盘建议 100 GB。
- `sshHostKeySha256` 或 `sshKnownHosts`（也可使用服务端 `AIGATE_SSH_KNOWN_HOSTS`）。未知 SSH host key 会拒绝连接。
- MinIO 预签名输入 URL 必须能从 GPU 实例访问。runner 只连接本机 ComfyUI，不开放公网 ComfyUI 或任意 shell。

创建实例请求不重试。回执不明时按唯一 `vg-<resourceId>` 实例名只读核对，唯一匹配才认领。provision 非预期异常也保留 UNKNOWN，避免重复开卡。释放结果不明独立记录清理错误，不重跑视频。

## Dry-run 与恢复

dry-run 不加载真实供应商凭据、不创建实例、不调用 SSH 或供应商任务接口。它使用模拟任务 ID，并沿同一 raw/final 存储链归档冻结的参考视频；该结果不代表真实生成质量。

已受理或提交未知的任务不自动切换供应商。明确失败才允许人工安排新 Attempt；下载失败恢复原任务，不重新生成。实例创建与 ComfyUI prompt 提交分别保存远端 ID 和恢复状态。

## 接口与权限

GET 为 readonly，写命令为 readwrite；cookie 写请求需 `X-Requested-With: tts-erp`。站点会话的换装视频接口需 `page:runninghub`（兼容 `page:video-generation`），供应商配置接口（`/providers*`）同时接受 `page:video-providers`；API key 走角色矩阵。

| 方法与后缀 | 用途 |
| --- | --- |
| `GET /providers`、`PUT /providers/{id}` | 查询或配置 Profile |
| `POST /providers/{id}/workflow-bindings` | 校验并绑定不可变 workflow |
| `GET /workflows`、`GET /providers/{id}/skus` | 固定合同与供应商 SKU |
| `POST /batches`、`GET /batches[/{id}]` | 创建或查询批次 |
| `POST /batches/{id}/estimate`、`/start`、`/cancel` | 预估、确认启动、取消 |
| `GET /jobs/{id}`、`GET /jobs/{id}/artifacts` | 任务、Attempt、清理状态与成片 |
| `GET /downloads`、`GET /downloads/{id}` | 分页返回 Drive 交付状态、实时下载资格与不可下载原因 |
| `GET /downloads/{id}/content` | 重新校验 Drive 元数据后流式下载；支持单个 Range，保留 206、Content-Range 与 Content-Length |
| `POST /downloads/export` | 按 `requestId + deliveryIds` 幂等导出 ZIP 与 manifest 到 Drive；进行中的重复请求返回 409 |

生成 Worker 入口为 `python -m tts_erp_v2.video_generation.worker`，交付 Worker 入口为 `python -m tts_erp_v2.outfit_video.delivery`。旧 `python -m tts_erp_v2.runninghub.worker` 保留兼容；同一生成进程处理两类批次，不能再启动第二生成消费者。API 进程不启动 worker。生产单元分别为 `tts-erp-outfit-generation.service` 与 `tts-erp-outfit-delivery.service`，见[换装视频运维](../ops/outfit-video.md)。

真实 live 联调必须配置实际私有镜像、原版权重、workflow graph、SSH host key 与凭据，并由操作者显式付费确认后逐条验收成片、平台账单和实例释放。

## 自动质检与 Drive 交付

final Artifact 与 QCJob 在生成 Worker 的同一数据库事务中登记，`media.qc_jobs.generation_artifact_id` 唯一约束防止重复入队。QC 领取地址指向生成 Artifact 与冻结商品图，回执的输入 SHA-256 必须与 Artifact 一致。机器最终结论不通过、待检、检测中或异常都不会创建可下载对象。

`media.drive_deliveries` 区分 `original` 与 `repaired`，以 `qc_job_id + kind + source_sha256` 幂等。上传使用预生成 Drive file ID 和 resumable upload；已有 file ID 时先读取远端元数据，哈希、大小、回收站状态和 `canDownload` 均合格才恢复为 ready，避免未知回执导致重复上传。`GOOGLE_DRIVE_DELIVERY_PARENT_ID` 指定共享云端硬盘中的目标目录，OAuth 复用现有 `TTS_ERP_DRIVE_OAUTH_DB`，不创建 `anyone/reader` 公共权限。

下载列表包含 pending、uploading、ready、error 记录，但只有 ready 且本次 Drive 元数据复核合格的行返回 `downloadEligible=true`。ZIP 与 manifest 均上传完成后才返回 ready 和 Drive 链接；只有 pending 或部分文件 ID 的响应不作为成功结果返回。前端只展示服务端资格，不能人工改写机器结论或下载门禁。
