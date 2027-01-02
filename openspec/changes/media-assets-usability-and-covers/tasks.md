# Tasks

验证口径：每项任务的完成标准以 PR CI 为准（本机不装依赖、不跑全套测试）；需要在本机跑时只用 `bash scripts/test_isolated.sh`。后端用例入口是 `tests/api/test_media_api.py`（聚合 `tests/api/_media_*.py`），前端用例入口是 `frontend/src/pages/media-assets/*.test.ts(x)`。

## 1. 依赖、迁移与快照

- [x] 1.1 用 `.venv/bin/alembic heads` 复核当前 head 为 `0148_video_providers_page`，新增 `alembic/versions/0149_media_asset_covers.py`（`down_revision = "0148_video_providers_page"`，原生 SQL `ADD COLUMN` ×4：`cover_object_key TEXT`、`duration_seconds DOUBLE PRECISION`、`width INTEGER`、`height INTEGER`，downgrade `DROP COLUMN` ×4，风格照 `0133_media_captions.py`），并在 `tts_erp_v2/db/models/media.py` 的 `MediaAsset` 声明这 4 列。验证：隔离库 `alembic upgrade head` 成功、head 仍唯一，`bash scripts/test_isolated.sh fast tests/api/test_media_api.py` 不受影响。
- [x] 1.2 `pyproject.toml` 的 `dependencies` 增加 `av>=16.1,<17`（cp313 / cp314 wheel 都可用；上界锁 16.x，让 CI 与生产装同一条版本线）。验证：PR CI 的 backend job 安装成功且 `python -c "import av"` 通过。
- [ ] 1.3 重生成并提交 `docs/schema/schema_tts_erp.sql`（`python scripts/regen_schema.py --db-url <测试库>`，只读 `pg_dump`；需要数据库连接授权或由人工执行）。重生成用的 pg_dump 主版本要与 CI 使用的 postgresql-client 一致（脚本会剥离版本头，`scripts/regen_schema.py:178-180`，但不同主版本的输出格式仍可能产生 diff；本机是 pg_dump 18，必要时用 `PG_DUMP=` 指向匹配版本）。验证：PR CI shard 0 的「Schema 快照一致性检查」（`git diff --exit-code -- docs/schema/schema_tts_erp.sql`）通过。

## 2. 封面生成、签发与响应字段（后端）

- [x] 2.1 `tts_erp_v2/media/object_store.py` 的 `MediaObjectStore` 协议与 `MinioMediaStore` 增加 `put_bytes`（转发 `MinioClient.put_bytes`），并提供封面 key 派生 `{object_key}.cover.jpg`（沿用字幕 `{object_key}.captions.vtt` 约定）。验证：`tests/api/_media_*.py` 新增用例断言假 store 收到该 key 与 `content_type=image/jpeg`。
- [x] 2.2 新增 `tts_erp_v2/media/covers.py`：`generate_cover(store, *, object_key, data)` 与模块级 `get_cover_generator()` 接缝；用 PyAV 取首个可解码视频帧，按原始宽高比输出 JPEG（长边上限 720、只缩不放、swscale `AREA` 插值、像素格式 `yuvj420p` 回退 `yuv420p`、不传质量选项），并读出 `width` / `height` / `duration`；任何异常返回空结果且只记日志。验证：新增用例用注入的假生成器覆盖成功与失败两条路径，另有一条用 `tests/fixtures/media/TEST_preview.webm` 走真实 PyAV（断言 JPEG 魔数、SOF 尺寸 320×180、宽高与时长入库）；`bash scripts/test_isolated.sh fast tests/api/test_media_api.py` 通过，CI 不需要系统 ffmpeg。
- [x] 2.3 `confirm_upload` 成功后把封面任务提交到进程内单 worker 线程池（队列上限 8，超出即丢弃并记日志），不阻塞响应；失败时资产仍为 `ready` 且 `cover_object_key` 为空。验证：新增用例断言 confirm 返回 200、生成失败时状态与封面列。
- [x] 2.4 `tts_erp_v2/api/v2/media/_schemas.py` 的 `AssetOut` 增加 `cover_url`、`cover_url_expires_at`、`duration_seconds`、`width`、`height`（snake_case、无别名）；`_helpers.py` 复用 `_presigned_get`，仅 `status=ready` 且 `cover_object_key` 非空时签发，MinIO 未配置或签发异常时为空；`delete_asset` best-effort 移除封面对象。验证：列表与详情用例断言字段存在、空值与非 `ready` 不签发。
- [x] 2.5 列表项 `usedByPacks`：HEAD 已由 `pack_contexts_for_assets` 一次按本页 `asset_id` 聚合返回（不做 N+1），本次不改实现，只补 `test_asset_list_used_by_packs_matches_detail` 锁定。验证：新增用例断言列表项引用与详情一致。
- [x] 2.6 文档同步：`docs/design/media-asset-library.md` §1「不生成缩略图、转码或店铺级副本」改为「生成封面图，不转码」，§3 补封面字段与签发规则、§7 补前端封面回退；`docs/api/external-api.md` 媒体小节与端点表补新增字段。验证：回读文档，字段名与实现一致。

## 3. 列表排序、游标与总数

- [x] 3.1 `GET /v2/media/assets` 增加可选 `sort`（`created_desc` 默认、`created_asc`、`filename_asc`、`filename_desc`），去掉「传 cursor 切 `updated_at`」的隐式切换，游标 payload 改为 `{"sort", "key", "id"}` 并带 `id` 并列键；`sort` 不匹配或类型不符返回 400 `INVALID_CURSOR`，`offset` 与 `cursor` 同传仍 400。验证：新增用例覆盖四种排序、翻页不重不漏、`sort` 不匹配 400、旧参数兼容。
- [x] 3.2 文档同步：`docs/api/external-api.md` 媒体小节第 4 条与 `docs/design/media-asset-library.md` §3 第 4 条补 `sort` 与新游标语义。验证：回读文档，参数名与错误码和实现一致。
- [ ] 3.3 前端：`CursorFeed` 暴露 `total`，视频与全部素材页签显示总数；新增排序下拉（复用 `MediaSelect`），切换排序回到第一页。验证：`src/pages/media-assets/` 的 vitest 用例断言总数显示与排序参数。

## 4. 地址栏、后退与列表状态（前端）

- [ ] 4.1 页签、包详情、素材预览改用 `pushPageEntry` 入栈并自管 `popstate`（范式 `pages/finance/index.tsx`、`pages/runtime-configs/useConfigLocation.ts`），关闭预览或详情用 `history.back()`，不再用 `replaceState`；不改 `frontend/src/app/**`。同步核对 `workflows.test.tsx`、`workflows.cursor.test.tsx`、`workflows.tags.test.tsx` 里用 `history.replaceState(null, '', '/?view=all')` 进入「全部素材」页签的准备步骤（`workflows.test.tsx:47`），地址栏初始化改动后一起更新。验证：vitest 用例断言打开详情后历史长度增加、`popstate` 后回到列表且不跳出本页，且三个 workflows 测试文件仍能进入「全部素材」页签。
- [ ] 4.2 已生效筛选（关键词、类型、分类、排序）与页签写进地址栏（query 编解码，范式 `pages/ad-daily/query.ts`），草稿条件不写；带参数打开时按参数初始化 `applied` 与页签。验证：vitest 用例断言查询后 `window.location.search`、改草稿不改地址栏、带参数打开还原。
- [ ] 4.3 切页签保留已加载列表与滚动位置（按页签缓存 feed 快照，筛选或排序变化时清缓存）。验证：vitest 用例断言切走再切回不重新请求第一页。
- [ ] 4.4 文档同步：`prd/pages/media-assets.md` 与 `docs/design/media-asset-library.md` §7 补地址栏与后退行为。验证：回读一致。
- [ ] 4.5 筛选入口文案统一为「查询」（素材页 `index.tsx:168-181` 现在写「搜索」，素材包页 `PackFilters.tsx:17-34` 写「筛选」），草稿与已生效条件的行为不变。验证：vitest 用例断言两处筛选入口同名，且页面上只有一个筛选入口。

## 5. 封面显示、空态与卡片选择（前端）

- [ ] 5.1 `contracts.ts` 增加封面与媒体信息字段，`decodeAsset` 用「缺失即 null」的宽松解码。验证：`contracts.test.ts` 现有最小夹具仍通过，并新增字段用例。
- [ ] 5.2 `AssetPreview` 优先使用 `coverUrl`（`<img>` + `onError` 回退到 `CompactVideoPoster`），封面与回退都失败时显示现有占位；封面区按原始比例（已知宽高用 `aspect-ratio`，否则 `object-fit: contain`），去掉固定 66px 与 640×360 画布，回退抽帧 canvas 也按原比例。验证：更新 `AssetPreview.test.tsx` 覆盖「有封面不抽帧 / 无封面回退 / 都失败占位」。
- [ ] 5.3 三个页签空态统一：有已生效筛选且无结果时显示「没有符合条件的…」并提供「清除筛选」，无筛选且无数据时显示空库文案。验证：vitest 用例覆盖素材包筛选无结果与清除筛选后恢复。
- [ ] 5.4 卡片：启用 `.media-linked-card`，勾选框移到封面区域且命中区不小于 24×24，选中态有可见样式；`all` 页签对视频也渲染勾选框；素材包卡片整卡可点。验证：vitest 用例 + 530 与 1280 两种宽度的人工截图核对。
- [ ] 5.5 视频页签加「全选本页」与「清空选择」。验证：vitest 用例断言选中集合变化。
- [ ] 5.6 列表显示上传时间、时长、画面尺寸与资产编号（同名可区分），未知值显示占位。验证：vitest 用例断言字段渲染与占位。
- [ ] 5.7 文档同步：`prd/pages/media-assets.md` 补空态、卡片与选择交互。验证：回读一致。

## 6. 上传、包内排序与预览/编辑（前端）

- [ ] 6.1 `UploadAsset` 文件框加 `multiple`，多文件各自走现有三阶段；弹窗写明允许类型与大小上限（图片 20 MiB、视频 200 MiB）；选择文件后按文件名做重名提示（`GET /assets?keyword=<文件名>&limit=50` 后客户端精确比对，超过 120 字符的文件名跳过）。验证：vitest 用例覆盖多文件、重名提示与超长文件名跳过。
- [ ] 6.2 `PackDetail` 增加原生 HTML5 拖拽与「移到第 N 位」输入，二者都换算成完整顺序后提交 `PUT /packs/{id}/videos/order`，保留上移 / 下移，失败回滚原顺序并 toast；不引拖拽库。验证：vitest 用例覆盖拖拽、指定位置与被拒绝时保持原顺序。
- [ ] 6.3 `ViewAsset` 增加下载入口与「编辑」入口，字幕上传从 `AssetPreview` 移到 `EditAsset`。验证：vitest 用例断言预览弹窗无字幕上传、编辑弹窗可上传字幕、下载链接指向预览 URL。
- [ ] 6.4 被引用资产的卡片删除按钮置灰并写明原因；`PackPicker` 标出已包含所选视频的素材包；导入模板文件夹的规则说明常驻素材包页签。验证：vitest 用例覆盖三项。

## 7. 反馈、可访问性与吸顶（前端）

- [ ] 7.1 列表首次加载显示网格骨架；加载失败在有旧数据时也提示，`CursorTail` 在没有下一页时不再吞掉失败提示。验证：vitest 用例覆盖首次加载、加载更多失败与无下一页时的失败提示。
- [ ] 7.2 弹窗补 `aria-modal` 与焦点管理：先在 jsdom 断言 HeroUI `Modal.Dialog` 是否已输出 `aria-modal` 与焦点归还，缺则补齐。验证：vitest 用例用 `getByRole('dialog')` 断言，不依赖源码属性。
- [ ] 7.3 `media-workspace.css` 给本页滚动目标加 `scroll-margin-top`（不小于 120px），不改共享 `tts_erp_v2/static/css/navigation.css`。验证：530 与 1280 宽度下滚动定位的元素不被吸顶头部遮挡（人工核对）。

## 8. 存量补跑与交付

- [x] 8.1 新增 `scripts/oneoff_backfill_media_covers.py`（范式 `scripts/oneoff_backfill_miaoshou_purchase_order_links.py`）：只处理 `kind='video' AND status='ready' AND deleted_at IS NULL AND cover_object_key IS NULL`，逐条生成 → 写对象 → 更新列，支持 `--dry-run` 与 `--confirm`，重复执行幂等；不注册定时任务、不进部署与 CI。验证：`--dry-run` 在隔离库输出待处理清单且不写库。
- [x] 8.2 文档同步：`docs/design/media-asset-library.md` 补补跑说明（人工授权后执行）。验证：回读一致。
- [ ] 8.3 推 `feat/media-assets-ux` 分支向 master 开 PR，只暂存本 change 的明确路径；盯 CI 到终态并汇报通过与失败项（backend / frontend / schema 快照）。验证：PR 上 CI 全绿。
- [ ] 8.4 合并后确认 master CI 与生产部署结果（按 deploy 日志的 `TARGET_SHA` 核对，检查 `/healthz` 与前端 `releaseId`）。验证：deploy 工作流成功且线上版本等于合并后的 SHA。

## Workflow follow-up

- 合并并确认生产部署后归档本 change，并在归档说明里注明 PR 编号。
- 存量封面补跑在生产执行前需单独授权（`--dry-run` 先行）。
