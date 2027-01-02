# Proposal

## Why

媒体资产页（`/v2/pages/media-assets`）已经能完成上传、组包、编辑、删除，但「找得到」和「看得清」两环有实测问题：

- 封面由浏览器现场抽帧，切页签后约 5 秒才出全图，期间卡片是空框；竖屏素材被画进 640×360 的横屏画布，实际可见内容只剩窄窄一条。
- 素材包页签筛选无结果时显示「资产库还没有素材包。」，而库里有 19 个包，也没有清除筛选的出口。
- 打开包详情后按浏览器后退键直接跳出本页，回不到列表；筛选条件也不进地址栏，不能收藏和分享。
- 库里有同名资产（`羊毛衫_分镜9_正面走动.mp4` 有两条），界面上除了「所在素材包 · 第 N 段」没有任何区分信息。

运营每天用这页选片和组包，这些问题直接影响效率，所以现在改。

## What Changes

封面：

- 上传确认入库时由服务端为视频生成封面图并写入对象存储；列表与详情接口返回封面地址。
- 前端优先使用服务端封面，缺失时回退到现有客户端抽帧。
- 存量视频用一次性补跑脚本生成封面；脚本不接入自动部署。
- 卡片封面按素材原始比例显示，加载中显示占位。
- `docs/design/media-asset-library.md` §1「不生成缩略图、转码」的口径改为「生成封面图，不转码」。

找得到：

- 素材包页签筛选无结果时显示「没有符合条件的素材包」，并提供「清除筛选」；三个页签的空态文案统一。
- 页签、包详情、素材预览改用 `pushState`；关键词、素材类型、分类写进地址栏。
- 素材与视频页签显示总数，并提供排序。
- 切页签时保留已加载列表与滚动位置。
- 「筛选」与「搜索」统一成一个名字。

看得清：

- 素材包卡片整卡可点。
- 勾选框移到封面上并放大；选中卡片有视觉反馈。
- 视频页签加「全选本页」与「清空选择」。
- 列表显示上传时间与时长、尺寸，同名资产可以区分；上传时提示重名。

拿得走、改得动：

- 上传支持一次选择多个文件。
- 上传弹窗写明允许的格式与大小上限。
- 包内排序支持拖拽或指定目标位置。
- 预览弹窗只放只读信息、下载入口和编辑入口；字幕上传移到编辑弹窗。
- 「全部素材」页签也能勾选视频加入素材包。
- 被引用的素材卡片把删除按钮置灰并写明原因。
- 「加入已有包」标出已经包含所选视频的素材包。
- 导入模板文件夹的规则说明放到素材包页签上。

有反馈：

- 吸顶头部不再遮挡滚动定位到的元素。
- 列表加载中显示占位骨架；加载失败时（包括已有旧数据的情况）给出提示。
- 弹窗补 `aria-modal` 与焦点管理。

不做什么（范围外）：

- 不做视频转码，不做多尺寸封面。
- 不改权限门：`page:media-assets` 与 readonly / readwrite 档位不变。
- 不做同名资产合并，只做展示区分。
- 不改上传大小上限（图片 20 MiB、视频 200 MiB）与允许的文件类型。
- 不改素材包 200 段上限。
- 补跑脚本不接入自动部署，生产执行需单独授权。

无 **BREAKING** 变更：接口只新增字段与可选参数，不删除或改名现有字段。游标编码会变更（旧游标失效并返回 400 `INVALID_CURSOR`），前端总是从第一页重新开始。

## Capabilities

### New Capabilities

- `media-assets`: 媒体资产库（页面 `/v2/pages/media-assets` 与 `/v2/media` 接口）的行为：封面、列表筛选与排序、地址栏与后退、批量选择、上传、组包、预览与编辑、状态反馈与可访问性。

### Modified Capabilities

无。现有 `openspec/specs/`（access-policy、ad-sync-coverage、finance-center、spu-profitability）没有覆盖媒体资产；access-policy 的页面权限门与档位不变。

## Impact

- 前端：`frontend/src/pages/media-assets/*`（index.tsx、AssetCard.tsx、AssetPreview.tsx、PackViews.tsx、PackFilters.tsx、PackEditor.tsx、UploadAsset.tsx、ViewAsset.tsx、CursorFeed.tsx、contracts.ts、media-ui.tsx、media-workspace.css）及其测试。
- 后端：`tts_erp_v2/media/*`（封面生成、列表排序与游标、封面字段）、`tts_erp_v2/db/models/media.py`（新增 4 个可空列）、新增 alembic 迁移、对象存储写入（`MediaObjectStore` 增加 `put_bytes`）。
- 接口：`GET /v2/media/assets`、`GET /v2/media/assets/{id}` 与 `GET /v2/media/packs/{id}/videos`（条目复用 `AssetOut`）响应新增封面与媒体信息字段（`cover_url`、`cover_url_expires_at`、`duration_seconds`、`width`、`height`）；资产列表项的 `usedByPacks` 沿用现有按本页 `asset_id` 的一次聚合查询（本次只补用例锁定，不改实现）；资产列表新增可选 `sort` 参数，游标编码改为 `{sort, key, id}` 并统一首页与续页排序键。
- 依赖：新增 `av`（PyAV，自带 FFmpeg）pip 依赖，不需要系统包或容器镜像；部署时 `prod_deploy.sh --sync-deps` 会自动在生产机执行 `pip install -e .`。
- 文档：`docs/design/media-asset-library.md`（§1 口径）、`docs/api/external-api.md`（新增字段与参数）、`prd/pages/media-assets.md`（空态与交互）。
- 测试：`tests/api/test_media_api.py` 与 `frontend/src/pages/media-assets/*.test.ts(x)` 补用例；验证以 PR CI 为准，本机不装依赖。
- 部署：合并后自动发生产；依赖安装与迁移由部署流程自动执行，任一失败即中止并自动回滚到旧 SHA；`docs/schema/schema_tts_erp.sql` 必须随迁移重生成并提交，否则 CI 快照校验失败；存量封面补跑脚本需人工授权后单独执行。
- 回滚：前端可独立回滚（没有服务端封面时回退客户端抽帧）；新增列为可空，回滚代码后旧数据仍可读；封面对象与原视频对象分离，删除封面不影响原视频。
