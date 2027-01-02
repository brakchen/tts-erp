# Design

## Context

动机见 `proposal.md` 的 Why；本节只列决定方案所依据的现状事实（路径相对仓库根，行号取自 `41f2147b2`）。

运行形态与依赖：

- API 运行时没有任何抽帧能力：`pyproject.toml` 依赖里没有 av / opencv / Pillow / ffmpeg 绑定；仓库没有 Dockerfile；CI 注释写明「ffmpeg 已随 master 移除本地视频处理不再是测试依赖」（`.github/workflows/ci.yml:570`）。生产 API 是 systemd + uvicorn（`docs/ops/tts-erp.md` 部署拓扑）。
- 部署：`deploy.yml:119` 固定传 `--sync-deps`；`scripts/prod_deploy.sh:216-224` 只在 `pyproject.toml` 等依赖清单变化时执行生产机 `pip install -e .`；迁移在重启前自动 `alembic upgrade head`（`prod_deploy.sh:228-235`）；发布失败由 `deploy.yml:126-136` 回滚到旧 SHA，回滚不跑迁移也不 downgrade。

列表与游标：

- `tts_erp_v2/media/repository.py:265-279`：`total` 是过滤后的全量计数（在 keyset 条件之前算）；排序键由 `recent` 决定——非游标路径 `created_at DESC, id DESC`，**传 cursor 时切到 `updated_at DESC, id DESC`**。
- `tts_erp_v2/api/v2/media/_helpers.py:137-163`：游标 payload 硬编码 `{"updatedAt", "id"}`，解码失败返回 400 `INVALID_CURSOR`。
- `tts_erp_v2/api/v2/media/_asset_routes.py:167-221`：`limit` 默认 50、上限 200，`keyword` 上限 120，`cursor` 与 `offset` 同传返回 400 `OFFSET_WITH_CURSOR`；响应 `AssetListOut = {items, total, limit, offset, nextCursor}`。
- `tts_erp_v2/api/v2/media/_schemas.py:48-85`：`AssetOut` 以 snake_case 为主，只有 `captionUrl` / `captionLanguage` / `usedByPacks` 用 camelCase 别名；`usedByPacks` 在列表与详情都返回——列表由 `packs.pack_contexts_for_assets(sess, [asset.id for asset in rows])` 一次聚合填充，详情单独重建。

素材包与对象存储：

- `tts_erp_v2/api/v2/media_packs.py:172` 已有 `PUT /packs/{id}/videos/order`（必须提交完整成员，`tts_erp_v2/media/packs.py:235-244`），写入用两阶段 position 重写（`packs.py:200-215`）；200 段上限在 `packs.py:158-159`。**没有「移动到指定位置」的接口。**
- `tts_erp_v2/media/object_store.py:26-44` 的 `MediaObjectStore` 协议只有 `bucket / presign_put / presign_get / stat / get_bytes / remove / ensure_bucket`，**没有服务端写字节**；`tts_erp_v2/storage/minio_client.py:328-374` 有 `put_bytes` / `put_stream`，`get_bytes`（:430-442）是整读。
- 字幕对象 key 约定为 `{object_key}.captions.vtt`（`_asset_routes.py:302-303`）；预览签发走 `_presigned_get`（`_helpers.py:89-93`），只对 `ready` 资产签发，异常时返回空。

前端：

- `frontend/src/pages/media-assets/index.tsx:116-149`：页签 `packs / videos / all`；筛选分 `filters`（草稿）与 `applied`（已生效）；地址栏只写 `view` / `asset` / `pack`，且只用 `history.replaceState`（`index.tsx:145`、`media-ui.tsx:109-122`）；勾选框只在 `videos` 页签（`index.tsx:196`）；页面不消费 `total`。
- `CursorFeed.tsx:15,30,52-64`：每页 12 条、尾节点 IntersectionObserver；`hasMore` 为假时 `CursorTail` 直接返回 null，所以「加载更多失败」只在还有下一页时可见。
- `AssetPreview.tsx:8-57`：客户端抽帧画布固定 640×360（竖屏被 letterbox），字幕 track 只挂在 `<video>` 分支；字幕上传在非 compact 且可写时渲染（`AssetPreview.tsx:99`），即出现在预览弹窗里。
- `media-workspace.css:44-52`：`.media-linked-card` 及其「勾选框浮在封面上」的规则存在但没有任何组件使用该类名；`.media-preview-compact` 固定 `height: 66px`。
- `PackViews.tsx:90-98,148-156`：包列表空态固定「资产库还没有素材包。」；包内排序是上移/下移按钮 + 整表 PUT。
- `UploadAsset.tsx:181-183`：文件框单选，界面不写格式与上限。`ViewAsset.tsx:12-26`：预览弹窗只有「关闭」，没有下载与编辑入口。
- `contracts.ts:135-166`：`decodeAsset` 逐字段严格解码，缺字段会抛错。

可复用实现：

- `frontend/src/app/router.tsx:117-120` 导出 `pushPageEntry`，页面自管 `popstate`（范式：`pages/finance/index.tsx:229-239`、`pages/runtime-configs/useConfigLocation.ts:36-44`）；`pages/ad-daily/query.ts` 是筛选条件编解码 + 写地址栏的现成范式。
- Toast：`shared/notice-toast.tsx`、`shared/read-toast.tsx`、`shared/operation-toast.ts`；「全选本页」写法见 `pages/spu-profitability/ProfitabilityTable.tsx:152`。
- 吸顶头部在共享壳层：`tts_erp_v2/static/css/navigation.css:17` 的 `.erp-header { position: sticky; top: 0; z-index: 20; min-height: 88px }`（530 宽度实测 103px）。

CI 与迁移：

- 后端 job 用 `uv pip install --python .venv/bin/python -e '.[dev]' pytest pytest-asyncio pytest-cov`（`ci.yml:617`），PR 跑 `scripts/test_baseline.sh --refresh-template --scope auto --base "$BASE"`（`ci.yml:648-653`）。
- 选测：`scripts/_test_selection.py:157` 把 media 映射到 `tests/api/test_media_api.py`；`tts_erp_v2/media/` 改动走 `_contract(selection, "media")`（:294-296）；`frontend/src/pages/<page>/` 改动会选该目录的 vitest（:366）。
- schema 快照：`scripts/regen_schema.py` 从真实库 `pg_dump --schema-only` 生成 `docs/schema/schema_tts_erp.sql`，CI 在 shard 0 重生成后 `git diff --exit-code`（`ci.yml:658-665`）。
- 迁移写法范式：`alembic/versions/0148_video_providers_page.py`、`alembic/versions/0133_media_captions.py`（原生 SQL、模块级 `revision` / `down_revision`、无头块）。静态解析的 head 是 `0148_video_providers_page`（历史合并点 `0037_merge_0036_heads.py` 已被子迁移占用）。
- 既有漂移（不在本次修）：`media.media_assets.is_portrait` 在库与快照里存在（`0075_media_card_feeds.py:16-22`），ORM `MediaAsset` 未声明；快照来自数据库，所以重生成不会因此产生额外 diff。

## Goals / Non-Goals

**Goals:**

- 封面在服务端生成并写入对象存储，列表与详情返回封面地址；封面缺失时前端回退，不阻断上传。
- 列表排序、总数、筛选空态、地址栏与后退、批量选择、上传多选、包内排序、预览与编辑分工、反馈与可访问性按 `specs/media-assets/spec.md` 落地。
- 接口只新增字段与可选参数；默认行为与权限门不变。
- 每一处改动都能被 PR CI 判定（后端走 `tests/api/test_media_api.py`，前端走 `src/pages/media-assets/` 的 vitest），CI 不依赖 ffmpeg。

**Non-Goals:**

- 不做转码、不做多尺寸封面；不合并同名资产；不改上传类型与大小上限、素材包 200 段上限、权限门。
- 不新增前端依赖（不引拖拽库）；不改 `frontend/src/app/**` 与共享壳层 `tts_erp_v2/static/css/navigation.css`（避免影响其他页面与全量前端选测）。
- 补跑脚本不进部署、不进 CI、不注册定时任务。
- 不新增视觉回归页面（`scripts/visual/check.py:17-23` 不含本页）。

## Decisions

**D1 抽帧实现：API 进程内用 PyAV 后台生成**

- 备选：上传时浏览器抽帧再写对象存储（不是服务端生成，与已定口径冲突）；复用 Windows GPU / QC 节点（依赖隧道在线，离线即无封面）；本轮不做。选 PyAV 的理由：pip 依赖自带 FFmpeg，不需要系统包或容器，`prod_deploy.sh` 的 `--sync-deps` 会自动安装。
- 依赖：`pyproject.toml` 的 `dependencies` 增加 `av>=16.1,<17`（cp313 / cp314 manylinux wheel 都有；上界锁在 16.x，让 PR CI 与生产 `pip install -e .` 落在同一条版本线，封面失败又是静默的，不能让两边装不同大版本）。已按 v16.1.0 源码核对本设计用到的四点：`add_stream(codec_name, rate, options, **kwargs)` 接受 `width` / `height`、`stream._finalize_for_output()` 在 `start_encoding` 里把 pix_fmt 同步进 codecpar、传入文件对象时 `close_output` 不调用 `avio_closep`（`BytesIO.getvalue()` 在 `with` 之后仍可用）、`VideoFrame.reformat(..., interpolation="AREA")` 存在。
- 时机：`confirm_upload` 成功后把任务提交到进程内单 worker 线程池，不阻塞响应；队列超过 8 个直接丢弃并记日志（封面留空，由补跑补齐）。
- 失败语义：生成完成前、队列已满、任何异常或超时都只记日志，`cover_object_key` 保持 NULL，资产仍是 `ready`；不重试。
- 读取：媒体库只有 `get_bytes`（整读，上限 200 MiB）。并发固定为 1，峰值内存 = 视频大小 + 解码缓冲；不改共享 `MinioClient`。
- 抽帧参数：取首个可解码视频帧（与现有客户端 `currentTime = min(0.05, duration/2)` 等价）；长边上限 720px，只缩不放；保持原始宽高比，不 letterbox；缩放用 swscale `AREA` 插值。
- JPEG 编码：`av.open(BytesIO, "w", format="mjpeg")` + `add_stream("mjpeg", rate=1, width=, height=)`，像素格式优先 `yuvj420p`（全范围），该名字不可用时回退 `yuv420p`；不传质量选项——FFmpeg 7.1 的 mjpeg 编码器私有选项只有 `FF_MPV_COMMON_OPTS` + `huffman` + `force_duplicated_matrix`，`qscale` 不在其中（`options_table.h` 里它只是 `flags` 的常量名），传了不会被消费；编码器按标准量化表输出。
- 同一次打开容器读出 `width` / `height` / `duration` 写入新列；图片不生成封面也不写这些列（图片尺寸由浏览器读 `naturalWidth/Height`）。
- 可注入接缝：新增 `tts_erp_v2/media/covers.py`，暴露 `generate_cover(store, *, object_key, data)` 与模块级 `get_cover_generator()`（与现有 `get_store` 同风格），测试注入假实现；另有一条用例用 `tests/fixtures/media/TEST_preview.webm` 走真实 PyAV，编码路径坏了会在 CI 里红。

**D2 封面存储与签发**

- key 为 `{object_key}.cover.jpg`，沿用字幕 `{object_key}.captions.vtt` 的约定；同桶 `MEDIA_MINIO_BUCKET`，`content_type=image/jpeg`。
- `MediaObjectStore` 协议与 `MinioMediaStore` 增加 `put_bytes`（转发 `MinioClient.put_bytes`）。
- 签发复用 `_presigned_get`：仅 `status=ready` 且 `cover_object_key` 非空时签发；MinIO 未配置或签发异常时 `cover_url` 为空、元数据照常返回（与预览一致）。
- 删除资产时 best-effort 移除封面对象（沿用 `delete_asset` 现有的 best-effort remove）。

**D3 数据模型与迁移**

- `media.media_assets` 新增 4 个可空列：`cover_object_key TEXT`、`duration_seconds DOUBLE PRECISION`、`width INTEGER`、`height INTEGER`；ORM `MediaAsset` 同步声明。
- 迁移 `0149_media_asset_covers`，`down_revision = "0148_video_providers_page"`，原生 SQL `ADD COLUMN` ×4，downgrade `DROP COLUMN` ×4，风格照 `0133_media_captions.py`。
- 全部可空、无默认值：旧代码忽略新列，回滚（不 downgrade）也安全。
- 不动既有 `is_portrait` 漂移。

**D4 响应字段**

- `AssetOut` 增加 `cover_url`、`cover_url_expires_at`、`duration_seconds`、`width`、`height`，snake_case、无 serialization_alias（与 `url` / `url_expires_at` 一致）；素材包视频条目复用 `AssetOut`（`tts_erp_v2/api/v2/media_packs.py:41-43,95-102`），自动带上这些字段。
- 列表项的 `usedByPacks` 已由现有 `pack_contexts_for_assets` 一次按本页 `asset_id` 聚合返回（与详情同结构），本次不改实现，只补用例锁定列表与详情一致。
- 前端 `decodeAsset` 增加对应 camelCase 字段，且必须「缺失即 null」的宽松解码，否则 `contracts.test.ts` 的现有最小夹具会抛错。

**D5 排序与游标**

- 新增可选 `sort`：`created_desc`（默认，与现状一致）、`created_asc`、`filename_asc`、`filename_desc`；不传时行为不变。
- 去掉「传 cursor 就切 `updated_at`」的隐式切换：续页排序键必须与首页一致，这修掉现有「首页 `created_at`、续页 `updated_at`」的不一致。
- 游标 payload 改为 `{"sort", "key", "id"}`；`sort` 与请求不一致或类型不符返回 400 `INVALID_CURSOR`（复用现有错误码）；`offset` 与 `cursor` 同传仍是 400 `OFFSET_WITH_CURSOR`。
- 排序键都带 `id` 作为稳定并列键，keyset 条件按方向构造 `(key, id) > / < (cursor.key, cursor.id)`。
- 不新增索引：`created_desc` 走既有 `ix_media_assets_created`，其余排序在当前数据量下可接受。
- UI 文案用「最新入库 / 最早入库 / 名称 A→Z / 名称 Z→A」；卡片上显示的「上传时间」仍是 `uploadedAt`，排序键用非空的 `created_at`（入库时间）。

**D6 总数**：后端已返回过滤后的 `total`，前端 `CursorFeed` 暴露并在视频 / 全部素材页签显示；不新增接口。

**D7 地址栏与后退**

- 页签、包详情、素材预览改用 `pushPageEntry` 入栈，页面自管 `popstate`（范式见 Context）；不再用 `replaceState`。
- 已生效筛选（关键词、类型、分类、排序）与页签写进地址栏，用 query 编解码（范式 `pages/ad-daily/query.ts`）；草稿条件不写；带参数打开时按参数初始化 `applied` 与页签。
- 关闭预览或详情时用 `history.back()`（当前条目是本页入栈时），不再用 `replaceState`，避免历史长度不变导致后退跳出本页。
- 只调用 `app/router.tsx` 的导出，不修改它。

**D8 切页签保留列表与滚动位置**：按页签缓存 feed 快照（items / nextCursor / total / scrollTop），切回直接渲染缓存、不重新请求第一页；筛选或排序变化时清缓存。备选「三个面板同时挂载用 `hidden` 隐藏」会改变 IntersectionObserver 与 DOM 成本，不采用。

**D9 空态**：三个页签统一——有已生效筛选且无结果时显示「没有符合条件的…」并提供「清除筛选」；无筛选且无数据时显示空库文案。库本身为空且带筛选时先显示无结果 + 清除筛选，清除后显示空库文案。

**D10 卡片与选择**

- 真正使用 `.media-linked-card`：勾选框移到封面区域，命中区不小于 24×24 CSS 像素，选中态加边框或底色。
- `all` 页签对视频也渲染勾选框（现在写死 `tab === 'videos'`）。
- 视频页签加「全选本页」与「清空选择」。
- 素材包卡片整卡可点（现在只有按钮可点）。

**D11 封面显示与回退**

- `AssetPreview` 优先用 `coverUrl`（`<img>` + `onError` 回退到 `CompactVideoPoster`）；封面与回退都失败时用现有 `media-preview-unavailable` 占位。
- 封面区按原始比例：已知 `width` / `height` 时用 `aspect-ratio`，否则 `object-fit: contain` 配中性底色；去掉固定 66px 高度与 640×360 画布，回退抽帧的 canvas 也按 `videoWidth / videoHeight` 原比例（长边上限 720）。
- 图片仍直接用预览 URL。字幕 track 仍只在 `<video>` 分支，列表封面替换后不显示字幕——列表不需要字幕，保持现状。

**D12 上传**

- 文件框加 `multiple`，多文件各自走现有三阶段（申请票据 / 直传 / 确认）。
- 弹窗写明允许类型与上限（图片 20 MiB、视频 200 MiB，来源 `docs/design/media-asset-library.md:7-8`）。
- 重名提示：选文件后用 `GET /assets?keyword=<文件名>&limit=50` 取回并在客户端按文件名精确比对；文件名超过 120 字符时跳过检查（`keyword` 上限 120）。不新增接口。

**D13 包内排序**：复用 `PUT /packs/{id}/videos/order`（必须提交完整成员）。`PackDetail` 增加原生 HTML5 拖拽与「移到第 N 位」输入，二者都换算成完整顺序后一次提交；保留现有上移 / 下移；失败回滚到原顺序并 toast。不引拖拽库。

**D14 预览与编辑分工**

- `ViewAsset` 增加下载入口（`<a href={asset.url} download={asset.filename}>`；生产 MinIO 公网地址与页面同源，本地跨域环境可能退化为打开预览，属已知边界）与「编辑」入口（打开 `index.tsx:54` 的 `EditAsset`）。
- 字幕上传从 `AssetPreview` 移到 `EditAsset`。

**D15 被引用资产删除置灰**：用 D4 的列表 `usedByPacks`，卡片删除按钮在有引用时置灰并写明「被 N 个素材包引用」；服务端仍返回 409 `ASSET_IN_USE`；删除确认重新读取引用的现有行为不变。

**D16 加入已有包标记**：`PackPicker` 对当前页候选包读取 `GET /packs/{id}/videos`（返回全部成员，上限 200），标出「已包含全部所选」或「已包含 N 段」。`GET /packs` 没有成员信息，不新增接口；按页顺序读取，避免并发打满。

**D17 导入模板文件夹说明**：把 `TemplateImport.tsx:150-151` 的规则文案常驻到素材包页签。

**D18 反馈与可访问性**

- 列表首次加载显示网格骨架（在 media 目录内新增，不改 `shared/PageSkeleton`）。
- `CursorTail` 在 `hasMore` 为假时早退会把失败提示一起吃掉：把失败提示移出早退分支；`index.tsx:192` 现在只在没有数据时暴露 error，改为有旧数据时也用 toast 提示。
- 弹窗 `aria-modal` 由 HeroUI / react-aria 提供：先在 jsdom 断言 `getByRole('dialog')` 与 `aria-modal`，已满足则不改代码，只补测试与焦点归还断言。
- 吸顶头部遮挡：只在 `media-workspace.css` 给本页滚动目标加 `scroll-margin-top`（不小于 120px），不改共享 `navigation.css`。

**D19 存量补跑**：`scripts/oneoff_backfill_media_covers.py`（范式 `scripts/oneoff_backfill_miaoshou_purchase_order_links.py`），只处理 `kind='video' AND status='ready' AND deleted_at IS NULL AND cover_object_key IS NULL`，逐条生成 → 写对象 → 更新列；支持 `--dry-run` 与 `--confirm`；不注册定时任务、不进部署与 CI；生产执行需单独授权。

**D20 测试与 CI**

- 后端：`tests/api/_media_*.py` 增加用例（假 store + 假封面生成器）：confirm 后封面列与响应字段、生成失败仍 `ready` 且封面为空、非 `ready` 不签发、MinIO 未配置封面为空、排序与游标不重不漏、`sort` 不匹配 400、列表 `usedByPacks`、旧参数兼容；另加一条不走假生成器、用 `tests/fixtures/media/TEST_preview.webm` 走真实 PyAV 的用例（断言 JPEG 魔数与 SOF 尺寸 320×180、宽高与时长入库）。
- 前端：`frontend/src/pages/media-assets/*.test.tsx` 增加用例（现有 9 个测试文件）；改动都在该目录内，CI 会选该目录的 vitest。
- schema 快照：新增列后必须重生成 `docs/schema/schema_tts_erp.sql`（`ci.yml:658-665` 会重生成并 `git diff --exit-code`）。本机有 `.venv` 与 PostgreSQL 18，但未获授权连库，列为需要授权或人工执行的任务；重生成用的 pg_dump 主版本要与 CI 的 postgresql-client 一致（脚本会剥离版本头，`scripts/regen_schema.py:178-180`，但格式差异仍可能产生 diff）。

**D21 筛选入口名称统一**：素材页的提交按钮现在写「搜索」（`index.tsx:168-181`），素材包页写「筛选」（`PackFilters.tsx:17-34`）；统一为「查询」（沿用筛选只保留一个「查询」按钮的既有约定），草稿与已生效条件的行为不变。

## Risks / Trade-offs

- [生产装不上 `av` 或 wheel 不匹配] → 发布中止并由 `deploy.yml` 自动回滚到旧 SHA，数据不受影响；合并前以 PR CI（ubuntu + cp313）验证安装，生产 pip 源可用性需人工确认。
- [抽帧内存峰值 = 视频大小（≤200 MiB）+ 解码缓冲，生产机约 4 GiB] → 单 worker、并发 1、队列上限 8、只解首帧。
- [后台线程无法强杀，超时只能放弃] → 整读上限 200 MiB + 只解首帧，实际耗时秒级；放弃后封面留空，由补跑补齐。
- [新增列与迁移] → 全部可空、无默认；回滚不 downgrade，旧代码忽略新列。
- [游标语义变更] → 旧形态游标失效返回 400；前端总是从第一页开始；同步更新 `docs/api/external-api.md`。
- [schema 快照未重生成 → CI 红] → tasks 里单列，需授权或人工执行。
- [`decodeAsset` 严格解码] → 新字段必须宽松解码，否则现有最小夹具测试抛错。
- [视觉回归不覆盖本页] → 封面与卡片改动靠人工验收（530 与 1280 两种宽度）。
- [首帧可能是黑帧] → 与现有客户端行为一致，取帧位置留作可调项。
- [PackPicker 逐包读成员] → 每页最多 12 次只读请求；数据量小可接受。
- [下载依赖同源] → 本地或跨域环境 `download` 可能退化为打开预览。

## Migration Plan

1. apply 首步用 `.venv/bin/alembic heads` 复核 head 为 `0148_video_providers_page`，再写 `0149_media_asset_covers`。
2. 合并后 `deploy.yml` → `prod_deploy.sh --yes --sync-deps`：发布前端 release → 替换代码 → `pip install -e .`（装 `av`）→ `alembic upgrade head`（加 4 列）→ 重启 → 健康校验；任一失败自动回滚旧 SHA（不 downgrade，列保留、旧代码忽略）。
3. 存量封面：合并后由人工授权执行 `scripts/oneoff_backfill_media_covers.py --dry-run` 再 `--confirm`（写生产对象存储并更新列）。
4. 回滚：前端可独立回滚（无封面时回退客户端抽帧）；后端回滚后新列与封面对象保留；封面对象与原视频对象分离，删除封面不影响原视频。
5. 合并后确认 master CI 与 deploy 结果（按 deploy 日志的 `TARGET_SHA` 核对）。

## Open Questions

- 封面取帧位置（首帧还是约 10% 处）：后续可调，不影响契约。
- 是否为 `filename` 排序加索引：数据量增长后再定。
- 是否给 `GET /packs` 增加成员信息以替代 `PackPicker` 逐包读取：包数量增长后再定。
