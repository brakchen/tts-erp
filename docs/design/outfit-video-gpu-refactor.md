# 换装视频端到端重构目标方案

> 状态：产品与技术目标方案。日期：2026-12-30。当前分支实现范围以 `docs/api/video-generation.md`、实际路由和第 10 节为准；本文其余未列入当前范围的能力仍属后续目标。
>
> 原型：[outfit-video-gpu.html](../../prd/prototypes/outfit-video-gpu.html)。本文描述目标交互和模块连接，现行行为分别以 `docs/api/video-generation.md`、`docs/guides/video-qc.md` 和实际路由为准。
>
> [完整交互长图](assets/outfit-video-gpu-full-interaction.png)：包含选材、拖选、派发、生成、批次详情、质检、证据、异常和下载共 10 个真实 Chromium 操作画面。

![创建生成工作区](assets/outfit-video-gpu-overview.png)

![鼠标拖选服装图片](assets/outfit-video-gpu-drag-select.png)

![自动质检工作区](assets/outfit-video-gpu-quality.png)

## 1. 背景与现状

本次把「换装视频」重构为一个端到端工作区：

**素材选择 → 智算云扉（AIGate）GPU 生成 → 边缘计算机器自动质检 → 质检管理查看机器结果 → 质检通过后内容下载。**

本期只启用智算云扉，RunningHub 保留既有历史数据和恢复合同，不从新工作区发起任务。数字人相关功能由另一工作流移除，本方案只依赖公共图片、视频与素材包。

最新主干已经有两块可直接复用的实现：

- `tts_erp_v2/video_generation/`：中立批次合同、供应商 Profile、AIGate 实例池、SKU/卡数预估、SSH/SFTP、ComfyUI runner、素材冻结和 raw/final MinIO 归档。
- `tts_erp_v2/video_qc/` 与 `tools/video_qc/`：Windows 边缘节点、SenseNova Decision、FFmpeg/FFprobe、拉模式队列、180 秒租约、预签名文件传输、证据截图、自动修复与复检。

因此重构重点是**统一产品入口、连接生成 Artifact 与 QC 队列、以机器最终结论建立下载门禁**，而不是再建一套供应商或节点架构。

### 已确认的现行事实

- `POST /v2/video-generation/batches` 接收 `workflowId + workflowVersion + items[]`，每个 item 是一对 `productImage` 与 `referenceVideo`；创建只保存 `PLANNED`，不启动计费。
- `motion-sol16@1` 和 `motion-sol@1` 属于智算云扉，目标输出为 720×1280、24 fps、360 帧、15 秒静音 H.264；预计耗时由后端计算。
- AIGate 资源按批次卡数创建，单卡串行执行任务并在批内复用；批次完成、取消或终止后释放。
- QC 节点输出 `initial/final: 通过 | 可修复 | 不通过`，另有 `rechecked`、`duration`、`retained`、`incidents`、`sha256`、`version` 等字段。
- 现有 `review` 是原片抽样评价，用于准确率和漏检率统计；新链路的下载资格只读取机器 `final` 和有效产物，不读取 `review`。
- 现有 QC 主要接受 `media.media_assets` 视频 ID，而生成结果保存在 `runninghub.artifacts`。两者之间需要正式的来源适配与血缘连接。

## 2. 产品目标与原则

1. 运营从一个「换装视频」入口完成全部工作，不在多个菜单之间寻找批次、质检和下载。
2. 创建、预估和启动保持三个阶段：先冻结计划，再核对供应商/GPU/预计时间，最后显式确认付费。
3. 生成完成与质量通过是两个事实。生成归档后可以释放云端 GPU，QC 在边缘机器独立执行。
4. 页面只渲染后端事实。计划任务数、预计耗时、可下载资格、产物版本和汇总数量均由服务端返回。
5. 机器质检自动完成初判、必要的自动修复和复检；质量管理页提供证据、异常处理和重生成入口，不提供人工改写结论的按钮。
6. 一个批次中已通过的内容可以先下载，其余任务继续生成或质检。

## 3. 信息架构

### 3.1 全局导航

保留「内容资产 → 换装视频」作为唯一生产工作区入口。目标页面内设置四个导航视图：

1. **创建生成**
2. **生成管理**
3. **质检管理**
4. **内容下载**

「资产管理」「同款检索」继续作为独立全局入口。现有 `/v2/pages/video-generation` 与 `/v2/pages/video-qc` 在实施后分别兼容跳转到新工作区的生成和质检视图，旧书签不丢失。

权限迁移期间保留 `page:runninghub`、`page:video-generation`、`page:video-qc` 三个已有权限点的有效授权，按现有 API 各自校验。新页面可见性采用已有换装权限的并集，服务端接口仍是最终权限边界。

### 3.2 页头与全局状态

页头显示：

- 标题「换装视频」和一句当前任务说明。
- 当前供应商「智算云扉」、工作流版本、边缘节点在线概况。
- 「供应商配置」和「质检策略」入口，仅管理员可修改。
- 全局刷新；加载与一次性操作反馈复用共享 Toast。

四个视图使用真正的页面导航语义和可复制 URL，例如 `#create`、`#generation`、`#quality`、`#downloads`，不把页面跳转伪装成 ARIA tablist。

## 4. 核心产品逻辑

### 4.1 业务对象

- **素材**：公共库中 ready 的服装图片和参考视频，可使用名称、说明和标签检索。
- **素材包**：共享视频集合，可整包加入或挑选单项；跨包重复资产按 ID 去重。
- **批次视频序列**：本次选择的参考视频及其顺序，只保存在批次计划，不回写共享素材包。
- **生成批次**：包含一组明确的图片/视频 item、不可变 workflow binding、冻结素材和种子。
- **GenerationJob / Attempt**：一段目标视频及其一次实际生成尝试。重新生成保留旧 Attempt、费用和产物。
- **GenerationArtifact**：当前 Attempt 的 raw/final 对象，具有 bucket、object key 和 SHA-256。
- **QCJob**：某个生成 Artifact 的一次自动质检任务，记录节点、租约、设置、结果与证据。
- **可下载产物**：机器最终「通过」的原生成视频，或自动修复后复检通过的 QC 输出视频。

### 4.2 创建生成

#### 第一步：服装图片

- 默认不预选任何服装图片或参考视频。默认仅显示 ready 图片，支持名称/标签搜索和跨页多选（搜索由服务端按 keyword 过滤，点「查询」后生效，分页文案标明搜索总数）。选材区采用宽版紧凑网格，单击切换单张；按住鼠标左键拖过多张卡片可连续追加选中（从已选卡片起拖为取消），拖动结束不触发误单击，并提供当前页全选与清空。
- 已选区逐张填写款式、SKU；默认值只作为草稿，最终归档字段由后端保存。
- 空库、无搜索结果、读取失败和部分数据不可预览分别呈现，不能互相冒充。支持一次选择多张本地图片批量上传（JPG/PNG/WebP/GIF），上传完成后自动入库并选入本批，上传不跳页且队列全部完成后只刷新一次列表，成功提示列出文件名；上传列表展示等待、进度、失败重试和已完成状态；只读账号显示只读说明并禁用上传。

#### 第二步：参考视频

- 参考视频以文件夹呈现（公共素材包，外加虚拟文件夹「全部参考视频」），可点击进入；不进入文件夹时也能在卡片内用左右箭头或键盘 ← → 切换预览缩略图，点击预览放大播放并加入或移出本批。进入文件夹后可用大图轮播、上一段/下一段箭头和缩略图条切换，也支持键盘 ← →（焦点在输入框或打开弹窗时不切换），支持单项勾选与按名称/标签搜索（点「查询」后生效）；搜索无匹配只显示单一空态；空文件夹禁用进入和整包加入；「全部参考视频」只加载前 200 条，卡片和文件夹内显示总数、实际显示段数与搜索/整包加入的作用范围提示。
- 「整包加入」先打开确认框，写明将加入段数、其中已在本批段数和按当前图片数将生成的任务数；确认后移除该文件夹已在本批的视频，再按文件夹内顺序追加到本批序列末尾。清空已选同样先确认。返回上一步后已选视频名称不丢失。
- 已选序列支持移除、上移和下移；相同资产只出现一次。
- 当前合同每个 item 是一对图片/视频。默认组合方式为所选图片与视频序列的笛卡尔展开，由服务端创建前返回实际 items 和任务总数；后续若增加一对一配对，应作为独立匹配模式，不在前端暗改计划。

#### 第三步：生成与质检策略

- 工作流默认 `motion-sol16@1`，可切换已绑定的智算云扉工作流。
- 显示输出规格、最短保留时长、是否必须有参考图、允许一次拼接、自动修复和复检策略。
- 可选首段试片：只允许一张图和一个参考视频，先验证生成与 QC 链路；最终「通过」后才允许确认后续计划。
- 质检不通过时可以选择仅保留结果，或按预先确认的最大 Attempt 上限自动换种子重生成。技术异常只重跑 QC。

#### 第四步：保存计划与确认派发

1. 在「确认生成计划」中点击「保存生成计划」调用现有创建批次接口，冻结素材并返回 `PLANNED` 批次和实际任务数；保存前页面按已选图片数 × 已选参考视频数展示将生成的任务数，并列出已选服装图片与参考视频清单。
2. 保存成功后打开「确认批次派发」弹窗，顶部显示批次状态、任务数与工作流版本，不显示原始批次 ID 或内部工作流键。弹窗自动读取已启用的智算云扉配置、自动选择区域与首个 GPU 规格，并在规格/卡数确定后自动调用 estimate；用户修改供应商、区域、规格或卡数时重新读取或估算。实时 SKU 响应不代表库存承诺。
3. estimate 返回任务数、卡数、基准秒数、预计总耗时和预计完成时间，前端格式化为人类可读时长（例如 480 秒显示「约 8 分钟」）和规格说明；自动估算失败时提供「重新计算预计时间」手动重试。
4. 关闭弹窗（「稍后派发」或关闭按钮）不会取消已保存批次：第 3 步保留「待派发 · N 个任务」并提供「继续派发」。修改已选素材会换用新的 `requestId` 重新保存，页面提示上一条待派发批次保留在「生成管理」。
5. live 批次须勾选付费确认并点击「确认启动」才会调用 `POST /batches/{id}/start`；启动相同参数幂等，不同参数返回冲突；写入超时不得自动重放。

### 4.3 生成管理

#### 批次列表

- 筛选：待确认、进行中、待质检、部分通过、全部通过、异常/终止。
- 列：批次与工作流、任务数、生成进度、QC 进度、可下载数、云扉资源、创建时间、操作。
- 生成进度与 QC 进度分开，不能用生成成功数冒充可下载数。

#### 批次详情

- 计划快照、供应商 Profile、SKU、卡数、预估与实际情况、逐任务状态。
- 云扉资源卡显示创建、就绪、使用中、释放中和已释放；释放异常单独提示。
- 每个任务可查看原始输入、Attempt、远端任务、raw/final Artifact、QC 状态和错误。
- 创建结果未知时进入核对，不自动重新创建实例或 prompt；明确失败才允许新 Attempt。
- 取消停止新派发并进入取消/清理流程，已归档视频和 QC 证据保留。

### 4.4 自动质检衔接

1. 当前 Attempt 的 final Artifact 完整持久化后，生成 Worker 在同一持久化边界内创建或登记 QC 任务。
2. QC 输入使用本次生成实际使用的**冻结服装图和生成 Artifact**，避免源素材后续变化导致质检对象不一致。
3. 边缘节点认领后下载输入，执行媒体检查、SenseNova 检查、必要的裁剪/拼接与复检。
4. 服务端校验当前租约、输入哈希、模型策略版本和证据文件后保存结果。
5. 最终「通过」自动进入内容下载；「可修复」但尚未形成复检通过产物时继续等待或显示未放行原因；「不通过」进入重生成策略。
6. QC 状态为 queued/running/error 或租约过期时均无下载资格。过期任务可由合格节点重新认领，技术重试不触发 GPU 生成。

### 4.5 质检管理

#### 列表与筛选

- 状态：待质检、检测中、租约过期、处理失败、已完成。
- 结论：通过、可修复、不通过。
- 业务筛选：批次、款式、SKU、节点、模型策略版本。
- 节点卡：在线/离线、启用/停用、GPU、可用显存、本地排队、版本和最近心跳。

#### 详情抽屉

- 原生成视频与服装图对照、证据截图、问题时段按钮；点击时段定位视频。
- 初判、最终结论、是否复检、原时长、保留时长、耗时、模型策略版本、节点和内容哈希。
- 如果自动修复后复检通过，明确标记「交付版本：修复副本」；否则为「原始生成版本」。
- 「处理失败/租约过期」提供重新检测；「不通过」提供重新生成并再次确认费用。
- 抽样评价可以继续用于模型准确率统计，但与下载开关完全分离。

### 4.6 内容下载

- **长期存储选择 Google Drive 共享云端硬盘**。合格成片和 ZIP 由服务端写入专用 Shared Drive，内容下载不占用 MinIO 的长期下载副本。
- 列表只包含当前有效、机器最终「通过」且 Drive 交付对象完整的记录。
- 筛选项：批次、工作流、款式、SKU、素材包、通过时间。
- 每行显示文件名、批次、最终结论、交付版本、保留时长、文件大小、通过时间和操作。
- 支持单文件下载、跨页多选 ZIP、按批次选择全部合格内容；有 Drive 权限的用户也可打开 `webViewLink`。
- ZIP 由服务端重新核对资格，只包含请求时仍有效的产物，并附 manifest：批次、任务、Attempt、QCJob、原 Artifact、Drive file ID、交付对象 SHA-256、模型策略版本。
- 文件路径包含款式、SKU、段号/任务短 ID 和版本，避免同名覆盖。
- 浏览器下载由 ERP 校验权限后从 Drive 流式读取，不创建 `anyone/reader` 公共权限，也不把 OAuth token 或永久下载地址交给前端。
- 重新生成不会静默替换已审核对象；每个交付版本独立质检、独立 Drive file ID 和独立授权。

## 5. 状态与异常口径

### 5.1 两条状态轴

**生成轴**沿用现行状态机：

`PLANNED → PREPARING → SUBMITTING → QUEUED/RUNNING → DOWNLOADING → FINALIZING → SUCCEEDED`

**质量轴**沿用 QC 状态机：

`queued → running → done | error`，另展示租约 expired。

业务读模型把两轴映射为：

- 生成中：生成尚未归档。
- 待质检：final 已归档，QC 尚未领取。
- 质检中：QC 已认领且租约有效。
- 可下载：QC `final=通过` 且交付对象已核验。
- 未通过：QC `final=不通过`，或仍为「可修复」且没有合格复检产物。
- 质检异常：QC error、租约连续过期、结果或证据不合法。

### 5.2 失败处理

| 场景 | 处理 |
| --- | --- |
| 实例创建回执未知 | 按唯一资源名只读核对，禁止直接再开卡 |
| prompt 提交结果未知 | 保留 Attempt 与配额，核对远端 ID，不自动重提 |
| 云端查询/成片下载失败 | 恢复原 Attempt，不重新生成 |
| QC 节点失联/租约过期 | 重新排队原 QC 任务；旧租约不能覆盖新结果 |
| QC 模型/解码/证据异常 | 标记技术异常并重新检测，不重新生成 |
| QC 不通过 | 按批次策略保留或新建生成 Attempt |
| 自动修复复检通过 | 上传并登记修复副本，下载切换到该版本 |
| 实例释放失败 | 独立清理告警，不能重跑视频或假定停止计费 |

## 6. 技术设计

### 6.1 模块边界

```text
React 换装视频工作区
  ├─ 素材：/v2/media/assets、/v2/media/packs
  ├─ 生成：/v2/video-generation/*
  ├─ 质检：/v2/video-qc/*
  └─ 下载：/v2/video-generation/downloads*

video_generation Worker
  ├─ AIGate ProviderAdapter / 单卡实例池 / ComfyUI runner
  ├─ raw/final MinIO 归档
  └─ 生成完成后的 QC 入队连接

边缘 QC Worker（Windows 节点）
  ├─ heartbeat / claim / lease / finish
  ├─ FFmpeg + SenseNova + 自动修复与复检
  └─ 预签名 GET 输入 / PUT 证据和修复副本

PostgreSQL + MinIO（现有过程文件）
  ├─ runninghub：生成批次、Attempt、ProviderResource、Artifact
  └─ media：素材、QCNode、QCJob、QC 证据

Google Drive Shared Drive（下载长期存储）
  ├─ 合格原片 / 修复复检副本 / ZIP / manifest
  └─ Drive file ID、SHA-256、大小、权限与导出状态
```

### 6.2 生成 Artifact 进入 QC

建议对 `media.qc_jobs` 做加法扩展，同时保留现有媒体资产任务：

- 新增可空 `generation_artifact_id`，关联 `runninghub.artifacts.id`。
- 来源约束为 `media_asset` 或 `generation_artifact` 二选一；现有 `source` 行继续使用媒体来源。
- 生成来源通过 `Artifact → Attempt → GenerationJob` 获得任务血缘、冻结图片和参考视频，不复制一份公共素材。
- 入队保存生成 Artifact 的 SHA-256、QC 设置和策略版本，唯一键至少覆盖来源、内容哈希和策略版本，保证重放入队幂等。
- `claim` 为生成来源签发正确 bucket 的视频 URL 和冻结商品图 URL；`finish` 额外核对回执中的源视频 SHA-256。
- 现有 `review` 字段和统计保留用于模型评估，不进入下载查询条件。

生成 Worker 的 SUCCEEDED 仍表示生成和归档完成，使现行实例释放逻辑保持稳定。QC 资格是独立读模型，不把 QC 等待塞进生成 Worker 的终态。

### 6.3 Google Drive 交付对象模型

新增 QC 交付对象记录，至少包含：

- `qc_job_id`、`generation_artifact_id`、`kind=original|repaired|zip|manifest`。
- `storage_provider=google_drive`、`drive_id`、`drive_file_id`、`parent_id`。
- `size`、`content_type`、`sha256`、`upload_state=uploading|ready|error`、`web_view_link`。
- `model_version/policy_version`、`created_at`、证据对象引用。

选择规则：

1. `final != 通过`：不创建交付对象。
2. `final=通过 且 rechecked=true`：必须上传复检修复视频，交付 `kind=repaired`。
3. `final=通过 且 rechecked=false`：上传当前 Attempt 的原 final Artifact，交付 `kind=original`。
4. Drive 元数据中的 `size`、`sha256Checksum`、`trashed=false` 和 `capabilities.canDownload` 必须满足要求；对象缺失、类型或 SHA-256 不一致时无下载资格。
5. 每个交付版本使用新的 Drive file ID，不能以同名覆盖旧版本；文件名只用于展示，file ID 与内容哈希用于身份和审计。

目录建议：

```text
换装视频/
  {year}/{batchId}/{style}/{sku}/{taskId}-{kind}.mp4
  exports/{exportId}.zip
  exports/{exportId}.manifest.json
```

### 6.4 Google Drive 上传与下载 API

复用 `video_search.drive_client` 的 file ID 校验、OAuth 会话刷新、错误分类和 Drive 元数据读取边界；新下载链路不得调用现有 `create_share_link()` 创建公共权限。OAuth 凭据通过统一 token service resolver 读取，目标身份只授予指定 Shared Drive 的必要权限。

- **大文件上传**：按 [Drive 官方 resumable upload](https://developers.google.com/workspace/drive/api/guides/manage-uploads) 分片上传，分片为 256 KiB 的整数倍；session URI 与已确认 Range 仅暂存于 Worker 的私有执行状态，普通业务表保存 Drive file ID 和完成状态。
- **幂等**：使用 `files.generateIds` 预生成 file ID。上传结果未知时按原 ID 核对，已成功不重复创建；同时以数据库唯一键约束 `qc_job_id + kind + sha256`。
- **完整性**：上传后读取 `id/size/sha256Checksum/md5Checksum/capabilities/webViewLink`，其中 SHA-256 同时保存在 ERP；Drive 元数据未就绪时保持 `uploading`，不能提前开放下载。
- **ZIP**：逐段读取已合格视频，ZIP 字节流直接写入 resumable upload，避免整包落 API 本地磁盘；manifest 单独上传并记录 file ID。
- **单文件下载**：`GET /v2/video-generation/downloads/{id}/content`，ERP 校验页面权限、QC 结果和交付记录后，以 [files.get + alt=media](https://developers.google.com/workspace/drive/api/guides/manage-downloads) 流式读取 Drive，支持 Range；不返回公共链接。
- **列表**：`GET /v2/video-generation/downloads`，服务端分页、筛选并返回逐行 `downloadEligible`、Drive 状态和不可下载原因。
- **导出**：`POST /v2/video-generation/downloads/export` 创建导出任务；只有 Drive ZIP 和 manifest 均核验完成后才返回 `/content` 下载入口。
- **Drive 查看**：`webViewLink` 只作为有 Drive 权限用户的辅助入口，ERP 权限与 Drive 权限分别校验。

列表汇总和可下载数量在同一查询范围内由后端计算。前端只格式化时长、大小和时间。Drive [Files 资源](https://developers.google.com/workspace/drive/api/reference/rest/v3/files) 中的 `driveId/headRevisionId/sha256Checksum/capabilities.canDownload` 用于核对归属与内容，不用文件名推断唯一性。

### 6.5 可靠性与安全

- 创建实例、prompt 提交和付费重生成沿用现有 UNKNOWN/fencing 语义，网络超时不能触发不透明重试。
- QC 复用现有节点 API Key 所有者校验、启停、180 秒租约和旧租约拒绝；增加生成 Artifact 的哈希与血缘校验。
- 节点只取得当前任务所需的短期预签名 URL，媒体请求不携带 ERP 密钥；不把 MinIO 主密钥部署到边缘机器。
- 模型、FFmpeg、证据和修复文件都在边缘节点处理，ERP API 不启动本地模型，也不接受任意文件路径。
- 写接口沿用现有角色、CSRF 和页面授权；供应商 Profile 不回传 credentialRef，密钥仍通过 token service。
- Drive OAuth token、refresh token、resumable session URI 不写日志、不进入浏览器或业务表；服务端按目标 Shared Drive 最小授权，禁止 `anyone/reader`。
- Drive 上传失败与配额不足保持 `error` 并允许按原 file ID 恢复；配额不足、文件被移入回收站或 `canDownload=false` 时关闭对应下载入口。容量告警只展示 Drive 实际回执，清理历史版本需要另行授权和共享破坏性操作保护。
- 共享手机发布/GPU 的机器沿用 ComfyUI 让行和资源保护，节点停用只影响领取，不吊销凭据的既有语义需在运维中保留。

## 7. 分阶段实施建议

1. **产品壳与选材**：整合导航，复用素材包/视频组件，形成创建计划和服务端派发确认。
2. **生成管理**：补齐批次、任务、AIGate 资源和 Attempt 的读模型与详情。
3. **QC 来源连接**：扩展 QCJob 的生成 Artifact 来源、冻结参考图、入队幂等和哈希校验。
4. **Drive 交付与下载**：配置专用 Shared Drive，完成 resumable upload、file ID 幂等、original/repaired 交付对象、ZIP 流式上传和下载权限门禁。
5. **异常与运维**：补齐重试、节点状态、实例清理告警、权限和文档。
6. **隔离联调**：dry-run 生成 → 真实可解码夹具 QC → 通过/不通过/修复复检/异常 → 下载；最后再单独验收真实 AIGate 计费链路。

## 8. 验收场景

- 多图、多参考视频、跨包重复资产和顺序调整生成正确 items；重复 requestId 不产生新批次。
- 计划创建不计费，estimate 与 start 使用服务端数值，启动必须确认付费。
- 生成完成即允许释放云端实例，QC 排队不占用云扉资源。
- QC 初判通过、可修复后复检通过、不通过、处理失败、租约过期分别得到正确展示与下载资格。
- 修复副本与原片哈希不同，下载不会混用；旧 Attempt 与旧 QC 结果完整保留。
- 部分任务通过时可以只下载合格内容；ZIP 不包含待检、失败或不通过对象。
- 无权限、只读、节点停用、素材不可用、Drive 对象缺失、配额不足、上传中断恢复和 `canDownload=false` 都有明确反馈；浏览器与日志不暴露 OAuth 凭据。
- 1440px 桌面、390px 窄屏和超宽屏下导航、表格、抽屉、视频与证据可操作，无全页横向溢出。

## 9. 实施前需要校准的输入

- AIGate 实际 Profile、私有镜像、SSH host key、SKU/价格回执、账单与释放结果。
- 边缘节点现有模型文件、策略版本、FFmpeg 和推理二进制版本，以及各节点并发能力。
- 已标注的合格/不合格/可修复样本，用于校准阈值和评估误拦、漏检；模型选项权重未做概率校准时不得伪造分数。
- 端到端网络：GPU 实例和边缘节点分别能否访问过程素材的 MinIO 地址；ERP 与 Drive API 的 OAuth、上传、下载连通性，以及目标 Shared Drive 的配额和权限。

原型中的供应商状态、节点、时间、质检结果和文件信息全部是演示数据，不代表真实生产状态或模型效果。

## 10. 当前实现范围

本次代码交付四个 React 工作区和真实 API 连接：公共图片/视频与素材包选材、跨页多选和鼠标拖选/取消、批次保存与智算云扉派发、生成任务和 GPU 资源详情、机器质检与证据、Google Drive 单文件下载及 ZIP/manifest 导出。页面 hash 为 `#create`、`#generation`、`#quality`、`#downloads`；顶部工作区导航是标签栏，创建生成页保持挂载，切换工作区不会丢失已选图片、参考视频和向导步骤。创建页是三步向导（向导仍用节点进度条显示当前位置）：上传服装图片（默认不预选；批量上传本地图片时不跳页且队列完成后只刷新一次列表，成功提示带文件名；公共图片支持名称/标签跨页搜索、当前页全选与清空、拖选追加和从已选卡片起拖取消；只读账号显示只读说明并禁用上传）→ 选择参考视频（文件夹卡片内外用左右箭头或键盘 ← → 切换预览、点击放大播放；文件夹内支持缩略图条、上一段/下一段、单项勾选和包内名称/标签搜索；「全部参考视频」只加载前 200 条并提示总数与实际范围；整包加入先确认段数与任务数并按文件夹顺序追加；清空已选前确认；空文件夹禁用进入和整包加入；返回上一步后素材包视频名称不丢失）→ 确认生成计划（标题「确认生成计划」，显示待保存/已保存、按当前选择将生成的任务数、人类可读的输出规格和已选服装图片/参考视频清单；保存失败或未配置 AIGate Profile 时提示并禁用保存）。保存成功后显示待派发批次并打开「确认批次派发」弹窗：自动读取供应商配置、自动读取 GPU 规格并自动估算（仍须勾选付费确认并点击「确认启动」才会调用 `/start`）；关闭弹窗后保留「待派发 · N 个任务」与「继续派发」，修改已选素材会换用新 `requestId` 并提示上一条待派发批次保留在「生成管理」。异常时段定位有真实 Chromium 媒体场景回归。供应商 Profile 配置使用独立页面 `/v2/pages/video-providers`（仅管理员页面授权），可配置请求接口、实例参数与 API Key；API Key 通过运行配置凭证管理加密保存，Profile 只保存 `secret://` 引用。

生成 final Artifact 自动进入现有边缘 QC；QC 机器最终通过后登记 original 或 repaired 交付。Drive 列表同时展示待上传、上传中、就绪和失败记录，每行下载资格由服务端实时核验。长期交付使用 `GOOGLE_DRIVE_DELIVERY_PARENT_ID` 指向的 Shared Drive 目录，过程素材仍使用现有 MinIO。

后台入口为 `tts_erp-outfit-generation.service`、`tts-erp-outfit-delivery.service` 和现有 Windows QC 节点。生产配置、启停和验收见[换装视频运维](../ops/outfit-video.md)。本文其余目标能力需在对应 API、权限和验收证据齐备后启用。
