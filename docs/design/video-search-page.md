# 同款视频检索页设计

## 目标与主流程

主入口面向只有一段视频或一张图片的选品人员：

1. 浏览器选择 JPEG、PNG、WebP、MP4、WebM 或 MOV，显示本地预览并立即自动检索；文件不超过 64 MiB。上传区只有一个按钮，未选文件时为“上传并检索”，选择后为“更换文件”。
2. 本机 GPU Worker 使用同一 FashionSigLIP 图像塔现场编码。视频沿用 8 帧采样、掩码、均值池化和单位归一化；图片使用同一预处理和单帧向量。
3. 生产 API 对全库 pgvector 做精确余弦排序，按向量距离和 `video_pk` 键集分页并按 SHA-256 去重，返回最多 100 条。不足 100 个独立文件时继续读取后续页，不重读已扫描候选，也不做全库哈希分组排序。
4. 结果展示 Drive 缩略图、博主、作品号、相似度，支持复制作品号和打开 Drive 原片总索引。上传文件及向量不持久化。

辅助入口保留“已入库作品号 → 同博主原榜前 100 → 首屏 20 条确认 → 冻结 v1.0.0 重排 100 条”。首屏及后续查询共享快照；可切换原排序/冻结版、按 0.99 折叠高度近似视频。小候选池（含种子不足 101 个不同文件）返回全部原始排序，不应用反馈模型。确认项不是首屏前 20 条、种子超出快照或数据集不匹配时，请求失败并提示重新检索。

## API

`POST /v2/video-search/upload?datasetId=<数据集>` 接收 multipart 的 `file`，与 `GET /v2/video-search/seed`、`POST /v2/video-search/rank` 均要求 `readonly` tier 和 `page:video-search`。`datasetId` 默认 `sq_v1`，上传、POST 不持久化媒体、向量、查询或点击。

上传响应：`datasetId`、`mediaKind`、`throughPk`、`totalWorks`、`distinctFiles`、`candidateCount`、`driveIndexUrl`、`items[]`。每项包含 `rank`、`awemeId`、`videoPk`、`author`、`similarity`，反馈字段固定为 false。上传不支持首屏反馈重排。

错误语义：不支持媒体 415，空文件或无法解码 422，超过 64 MiB 413，数据集不存在 404，编码服务不可用 503；同时最多处理两个上传，超出立即返回 429。错误文案不包含 SQL、向量、媒体内容或连接信息。

`GET /v2/video-search/thumbnail?datasetId=<数据集>&awemeId=<作品号>` 要求 `readonly` tier 和 `page:video-search`。服务端读取已回填 fileId 的 Drive `thumbnailLink`，仅代理 `googleusercontent.com` 的 HTTPS JPEG/PNG/WebP，最大 5 MiB，返回 `Cache-Control: private, max-age=300`。未建映射或预览未生成返回 404；授权失败、索引冲突和服务不可用分别返回 403、409、503。

`POST /v2/video-search/drive-link` 接收 `datasetId`、`awemeId`，要求 `readwrite` tier 和 `page:video-search`。响应为 `awemeId`、`driveUrl`、`permissionCreated`；只处理点击对应的单个文件，不批量授权。

作品号检索统一响应：

- `datasetId`、`author`、`throughPk`、`totalWorks`、`distinctFiles`、`candidateCount`、`nearThreshold`、`rankerVersion`、`confirmedCount`、`driveIndexUrl`。
- `items[]`：`rank`、`awemeId`、`videoPk`、`similarity`、`confirmedAllowed`、`replacedByFeedback`。

`confirmedAllowed` 仅首屏前 20 条为真；`replacedByFeedback` 标记冻结合并中由反馈榜补入的作品。作品号按字符串原样返回，相似度仅作展示，模型分数不返回也不解释为同款概率。

错误语义：无效参数 422，作品或数据集不存在 404，快照/确认冲突 409，数据库异常 503。错误文案不包含 SQL、向量或连接信息。

## 服务端组件

- `video_search.encoder_client`：生产 API 到回环编码服务的固定客户端，校验 768 维单位向量，区分媒体错误与服务不可用。
- `video_search.encoder_worker`：仅在装有原 GPU 环境的 Windows 主机运行；模型保持热加载，单路推理，HTTP 仅监听 `127.0.0.1:9765`。
- `video_search.repository`：通过现有 SQLAlchemy 连接池借还连接；上传查询按全库相似度键集分页取候选，Python 按 SHA-256 去重；作品号查询用服务端游标逐行读取种子、作者和快照候选，避免额外保存整份行列表，保持 FP32、负内积与 `video_pk` 稳定排序。
- `video_search.drive_backfill`：读取总索引和作者明细，校验作品号与 fileId，只写 NULL；相同映射幂等跳过，冲突中止并回滚。
- `video_search.drive_client`：按 fileId 读取元数据、缩略图和分享权限；缩略图仅允许 Google HTTPS 图片，OAuth access token 在进程内按有效期复用。
- `video_search.ranker_v1`：冻结包逐字携带 `model.json` 及校验和，实现首屏确认、直接重排、16 特征评分与严格替换规则。近似折叠沿用 seed-first、稳定 0.99 greedy 过滤。
- `api/v2/video_search.py`：参数校验、统一响应和错误映射；同步 psycog/NumPy 工作在线程池中执行，不阻塞 async event loop。
- 权限与导航：`PAGES`、migration、`route_pages`、页面 renderer 和前端 lazy loader 同源登记 `video-search`，admin/operator 默认授权。

## 页面

复用 AppShell、HeroUI、共享 Toast 和 `requestJson/pathFor`。

- 主检索区提供单按钮文件选择、文件名和大小、本地图片/视频预览；合法文件选中后立即上传检索，辅助检索区保留作品号、0.99 开关。
- 结果卡懒加载 Drive 缩略图，加载失败或尚未生成时显示明确占位；上传结果展示全库范围、名次、博主、完整作品号和查询余弦，不显示确认控件；两种查询使用独立取消和过期响应保护。
- 作品号首屏是 20 张可勾选结果卡，支持全选首屏、清空、复制作品号。
- 结果区展示作者、作品数、独立文件数、候选数、快照行号和冻结版本。最终 100 条保留首屏及勾选状态，以标签标出反馈补入项。
- 原排序/冻结版切换只读取本次响应，不发请求；改变确认项后由用户显式重新应用。新作品号或近似设置变化时开启新查询并清除旧确认，防止混榜。
- Drive 总索引用于人工查找和幂等回填。`video_search.videos.drive_file_id` 保存已验证映射；每条结果的“创建公开链接”直接读取该列，不重复下载作者 CSV。用户点击后才创建该文件的 `anyone/reader` 权限并返回 `webViewLink`。已有公开权限时幂等返回 `permissionCreated=false`，未建索引、索引不唯一或不可分享分别返回 404、409、403。
- 加载、错误、冷却和复制结果统一 Toast。无成功响应时不把空数组描述成“没有同款”。窄屏单列、桌面多列，键盘和触屏均有明确控件名称。

## 验证

- 冻结包自检、Top-100、反馈补入、SHA 去重、稳定 tie、近似折叠、小池回退、快照和非法确认。
- HTTP tier/page 门、404/409/413/415/422/503、响应字段与同步调用不进入 async handler；上传去重和编码客户端异常；连接池复用与归还，以及重复文件占优时键集分页不重读前页。
- 前端单按钮选中即检索、图片/视频本地预览、Drive 缩略图及失败占位、确认/全选/清空、冻结与原榜切换、过期响应、失败重试、复制和移动布局。
- CI 全量后端与前端检查；合成页面视觉检查覆盖 390、1440、2560 宽度。
- 本机 GPU 用真实视频和图片验证 768 维单位向量；同一原片与已入库向量逐分量核对。生产用真实上传完成全库 Top-100，并用真实种子完成首屏和确认重排。
