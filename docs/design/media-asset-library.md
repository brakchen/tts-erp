# 媒体资产库与公共素材包 — 技术方案

## 1. 目标与边界

在 tts-erp 内提供全局图片 / 视频资产库、标签和公共素材包。资产不按店铺切分，可独立存在，也可被多个素材包引用。浏览器通过预签名 URL 直传 MinIO，API 只保存元数据和关联。

- 图片：JPEG / PNG / WebP / GIF，单文件不超过 20 MiB。
- 视频：MP4 / WebM / QuickTime，单文件不超过 200 MiB。
- 存储桶：默认 `tts-erp-media`，可用 `MEDIA_MINIO_BUCKET` 覆盖。
- 页面：`/v2/pages/media-assets`，权限点 `page:media-assets`；读取需 readonly，写入需 readwrite。
- 每个视频最多一份 WebVTT 字幕；生成封面图，不转码，也不做店铺级副本。
- 视频封面由服务端在确认入库后异步生成并写入同一存储桶（`<object_key>.cover.jpg`）；图片不生成封面。

## 2. 数据模型

现行 ORM 在 `tts_erp_v2/db/models/media.py`：

| 表 | 含义 |
| --- | --- |
| `media.media_assets` | 一个上传的图片或视频，保存对象存储绑定、状态、标签和可选字幕 |
| `media.media_packs` | 具名公共素材包，以唯一 `creation_token` 保证创建幂等 |
| `media.media_pack_videos` | 素材包与视频资产的关联，`position` 从 1 开始且在包内唯一 |

`media_assets` 的 `kind` 为 `image` / `video`；`status` 为 `awaiting_upload` / `ready` / `failed`。软删使用 `deleted_at`。`media_pack_videos` 使用 `(pack_id, asset_id)` 联合主键，并对 `(pack_id, position)` 唯一。`media_assets` 另有可空的封面与媒体信息列 `cover_object_key`、`duration_seconds`、`width`、`height`，由封面生成写入；为空表示尚未生成或生成失败。

既有历史表和对象数据是否清理由独立运维任务决定。结构事实以 Alembic 迁移为准，物理表存在不代表存在现行消费者。

## 3. 上传、确认与读取

对象键格式：

```text
assets/<YYYY-MM-DD>/<asset_id>-<slug>.<ext>
```

1. `POST /v2/media/assets/upload-url` 校验类型、大小和文件名，创建 `awaiting_upload` 记录并签发 PUT URL。标签与票据在同一事务中保存，签名失败不留票据。
2. 浏览器按 `required_headers` 直接 PUT 到 MinIO。
3. `POST /v2/media/assets/{id}/confirm` 检查对象存在且大小一致。缺失返回 409 `UPLOAD_NOT_FOUND`，大小不符返回 409 `SIZE_MISMATCH`。成功转为 `ready`；重复确认保留首次 `uploaded_at`。确认成功后异步发起封面生成（单 worker、待处理上限 8），不阻塞也不使确认失败；生成完成前、队列已满、失败或超时时封面为空，资产仍为 `ready`。
4. `GET /v2/media/assets` 支持 `kind`、`status`、`keyword`、`tag`、`packId`、`excludePackId`、`limit`、`offset`、`sort` 和游标。关键词匹配名称、说明或标签的字面子串；标签按规范化后的完整值匹配。`sort` 取 `created_desc`（默认）、`created_asc`、`filename_asc`、`filename_desc`，未知取值返回 400 `INVALID_SORT`；游标与 `offset` 不能同传（400 `OFFSET_WITH_CURSOR`）；游标携带排序键与 `id`，与请求的 `sort` 不一致或格式不符返回 400 `INVALID_CURSOR`；游标续页与非游标路径使用同一排序。
5. 列表和详情只给 `ready` 资产签发预览 URL；`cover_object_key` 非空时用同一套签发规则返回封面地址。MinIO 未配置时元数据仍可读，预览与封面为空；申请上传和确认 pending 票据返回 503。
6. 资产对象返回封面与媒体信息 `cover_url`、`cover_url_expires_at`、`duration_seconds`、`width`、`height`，均可空；图片不生成封面，媒体信息为空。封面对象与原视频对象分离，封面缺失或被删除不影响原视频。

`GET /v2/media/assets/tags` 返回就绪且未删除资产的去重排序标签。上传和编辑会去除首尾空白、折叠连续空白、移除空标签并保序去重；读取历史标签使用同一套 Unicode 规范化。

## 4. 资产编辑、详情与删除

- `GET /v2/media/assets/{id}` 返回资产及 `usedByPacks`，每项含 `{packId, name, position}`；资产列表项同样返回 `usedByPacks`。
- `PATCH /v2/media/assets/{id}` 只修改调用方提供的名称、说明和标签。
- `DELETE /v2/media/assets/{id}` 是幂等软删除，并 best-effort 删除对象、字幕对象和封面对象。
- 任一素材包仍引用资产时返回 409 `ASSET_IN_USE`，元数据和对象保持不变。解除全部素材包引用后才可删除。
- 删除检查和素材包写入共用资产行锁，避免并发新增引用绕过检查。

## 5. 公共素材包

### 列表与创建

- `GET /v2/media/packs` 返回 `{items, total, nextCursor}`，支持 `category`、`keyword` 和 `limit`。条目含 `{packId, name, videoCount, category, templateNumber}`。
- 排序为分类、数字模板序号、名称、ID。`GET /packs/categories` 返回去重分类。继续加载传上一页 `nextCursor`。
- `POST /v2/media/packs` 接收 `{name, assetIds, creationToken}`。相同创建令牌重放返回同一素材包；初始 ID 顺序成为片段顺序。
- 仅接受已确认的视频。重复资产 ID 只形成一个成员，每个包最多 200 段，超限返回 422 `PACK_VIDEO_LIMIT_EXCEEDED`。

### 成员与顺序

- `GET /v2/media/packs/{packId}/videos` 返回 `{items, total}`，成员包含从 1 开始的 `position` 和资产预览。
- `POST /v2/media/packs/{packId}/videos` 追加就绪视频，已有成员不重复添加，新成员按请求顺序追加。
- `PUT /v2/media/packs/{packId}/videos/order` 接收完整当前成员列表。缺少、额外、重复或遗漏成员返回 422 `PACK_ORDER_MEMBERS_REQUIRED`，原顺序不变。
- `DELETE /v2/media/packs/{packId}/videos/{assetId}` 移除成员并压缩后续位置，不删除全局资产。

读取需 readonly；写入需 readwrite。Cookie 会话写请求必须带 `X-Requested-With: tts-erp`。

## 6. 字幕

- `POST /v2/media/assets/{id}/caption/upload-url` 和 `/caption/confirm` 管理单个 WebVTT 文件，最大 1 MiB。
- 确认时同时核对声明大小、实际字节和 `WEBVTT` 标头，支持可选 BCP 47 `language`。
- 对象键为 `<video object_key>.captions.vtt`，替换沿用同一键。读取资产返回 `captionUrl` / `captionLanguage`。
- 字幕只允许挂在已确认的视频资产上。删除资产时同时 best-effort 清理字幕对象。

## 7. 前端

`frontend/src/pages/media-assets/` 提供三个视图：

- **素材包**：分类与关键词筛选、建包、模板文件夹导入（规则说明常驻本页签）、包内添加 / 移出视频，拖拽或指定位置排序（都提交完整顺序）。
- **视频**：多选（含全选本页与清空选择）后加入已有包或新建包，候选包标出已包含所选视频；显示总数并可排序。
- **全部素材**：按名称、说明、标签和类型查询，可排序并显示总数；上传（可多选）、预览、编辑、删除；视频也能勾选加入素材包。

上传使用显式开始、传输、确认入库三个阶段。传输完成 100% 不代表入库成功；确认失败可重试原票据，准备结果不明时先核对资产库。视频封面优先使用服务端封面，缺失时回退浏览器端抽帧，都失败时显示占位；封面按素材原始比例显示。列表媒体延迟加载，当前详情保持即时读取。

写操作反馈使用共享 Toast；读取失败提供重试，列表加载中显示占位。未保存编辑离开时要求确认。删除确认重新读取素材包引用，引用存在时禁用删除，被引用的卡片删除按钮直接置灰并写明原因。页签、包详情与素材预览进入浏览器历史，后退回到上一个页面状态；已生效筛选与页签写进地址栏，草稿条件不写。预览弹窗只放只读信息、下载入口和编辑入口，字幕上传在编辑弹窗内。三个页签空态统一：有筛选无结果时显示「没有符合条件的…」并提供「清除筛选」，库内为空时显示空库文案。

## 8. 运维与测试

- 前端变更通过 `bash scripts/build_frontend.sh` 执行类型检查、构建和打包。
- Nginx `/minio/` 上传上限需允许 200 MiB 视频；生产建议 `client_max_body_size 500m`。
- 生产 bucket、迁移和服务发布遵循部署手册，不在开发任务中直接操作生产。
- `tests/api/test_media_api.py` 使用隔离数据库和受控对象存储，覆盖角色、上传确认、标签、游标、字幕、素材包顺序、200 段上限、引用删除、封面生成与签发、排序与游标一致性。
- 存量封面用 `scripts/oneoff_backfill_media_covers.py` 补跑：默认 `--dry-run` 只列待处理资产，`--confirm` 才写对象与列；只处理缺封面的就绪视频，重复执行幂等；不接入部署与 CI，生产执行需单独授权。
- `frontend/src/pages/media-assets/*.test.ts(x)` 覆盖契约、上传重试、编辑、标签、游标、预览和引用删除交互。
- 窄集使用 `bash scripts/test_isolated.sh fast tests/api/test_media_api.py tests/frontend/test_components.py`，正式门禁以 CI 为准。
