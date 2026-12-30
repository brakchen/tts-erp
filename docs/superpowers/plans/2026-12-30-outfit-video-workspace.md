# 换装视频端到端工作区 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在当前主干的素材库、边缘 QC 和 Google Drive 集成上，交付可选材、AIGate 生成、自动 QC、Drive 合格内容下载的一体化换装视频工作区。

**Architecture:** 选择性恢复删除前的中立生成执行器与 `runninghub` 持久表映射，排除数字人模板和旧 RunningHub 页面。新增 `outfit_video` 交付域连接 GenerationArtifact → QCJob → DriveDelivery；生成和 QC 过程文件继续使用现有 MinIO，合格交付与 ZIP 长期保存到 Google Shared Drive。

**Tech Stack:** FastAPI、SQLAlchemy 2、PostgreSQL、Alembic、现有 AIGate/ComfyUI runner、现有 Windows SenseNova QC、google-auth AuthorizedSession、React 19、TypeScript、HeroUI、Vitest。

## Global Constraints

- 新页面只显示「换装视频」，不恢复数字人模板或旧 RunningHub 菜单；本期新批次只选择 AIGate。
- 数据库只做加法迁移；禁止生产迁移、生产写入、真实 AIGate 计费和真实 Drive 写入。
- 测试只走 `scripts/test_isolated.sh`；本地 PostgreSQL 未就绪时使用 GitHub Actions 隔离环境。
- Drive 禁止 `anyone/reader`；OAuth 凭据不进浏览器、普通业务表或日志。
- 后端决定计划数、QC 结论、下载资格和 ZIP 内容；前端只做展示格式化。
- 同步 FastAPI handler 承载同步数据库工作；不改变 `app.py` 中间件顺序。
- 不新增 Python 或 npm 依赖；复用当前 google-auth、requests、React、HeroUI。

---

### Task 1: 中立生成执行器与现有 AIGate API

**Files:**
- Restore: `tts_erp_v2/video_generation/**`
- Restore: `tts_erp_v2/api/v2/video_generation/**`
- Restore: `tts_erp_v2/runninghub/{__init__,client,media,repository,workflow}.py`
- Restore: `tts_erp_v2/db/models/runninghub.py`
- Restore: `tests/video_generation/**`, `tests/api/test_video_generation.py`
- Modify: `tts_erp_v2/db/base.py`, `tts_erp_v2/db/models/__init__.py`, `tts_erp_v2/app.py`
- Modify: `tts_erp_v2/access/_policy.py`, `tts_erp_v2/accounts/{pages,route_pages}.py`

**Interfaces:**
- Consumes: 当前 `media.media_assets`、`0146_video_generation_providers` 已持久化的生成表。
- Produces: `/v2/video-generation/providers|workflows|batches|jobs`、`GenerationArtifact`、`get_provider_adapter()`、`Worker`。

- [ ] **Step 1: 恢复中立实现并写权限回归**

选择性恢复，不恢复旧 React 页面和数字人：

```bash
git restore --source=279c63fd^ -- \
  tts_erp_v2/video_generation \
  tts_erp_v2/api/v2/video_generation \
  tts_erp_v2/runninghub \
  tts_erp_v2/db/models/runninghub.py \
  tests/video_generation tests/api/test_video_generation.py
```

从 `db/models/runninghub.py` 删除 `VideoTemplate`，保留其余生成、资源、Attempt、Artifact 模型。将 `runninghub` 加回 `SCHEMAS` 和模型导入。注册生成 router；新增可见页面 `runninghub`，隐藏兼容权限 `video-generation` 保留，导航只显示 `runninghub`。

新增断言：

```python
def test_outfit_page_is_single_visible_generation_entry():
    pages = navigation_pages(frozenset({"page:runninghub", "page:video-generation"}))
    assert [p.page_id for p in pages if p.group == "内容资产"] == ["runninghub"]
    assert required_pages("GET", "/v2/video-generation/batches", {}) == (
        "page:runninghub", "page:video-generation"
    )
```

- [ ] **Step 2: 跑生成 API 和 adapter 基线**

Run: `bash scripts/test_isolated.sh fast tests/api/test_video_generation.py tests/video_generation --maxfail=1`
Expected: 现有 AIGate dry-run、SKU、卡数、实例恢复用例通过；若环境不可用，记录原因并由 PR CI 的同名用例验证。

- [ ] **Step 3: 只保留新流程需要的供应商事实**

UI 只展示 `provider == "aigate"` 的 Profile 和 `motion-sol16@1` / `motion-sol@1`。保留旧 RunningHub adapter 仅用于历史数据兼容，不注册旧页面、不创建新 RunningHub Profile。修正 `runninghub/media.py` 调用 `MinioVideoStore` 时显式传 `expected_bucket=bound.bucket`，避免真实桶校验冲突。

- [ ] **Step 4: 提交**

```bash
git add tts_erp_v2/video_generation tts_erp_v2/api/v2/video_generation \
  tts_erp_v2/runninghub tts_erp_v2/db tests/api/test_video_generation.py \
  tests/video_generation tts_erp_v2/accounts tts_erp_v2/access tts_erp_v2/app.py
git commit -m "feat: 恢复中立视频生成执行器"
```

### Task 2: GenerationArtifact 自动进入边缘 QC

**Files:**
- Create: `alembic/versions/0147_outfit_video_delivery.py`
- Create: `tts_erp_v2/outfit_video/{__init__,qc_bridge.py}`
- Modify: `tts_erp_v2/db/models/{video_qc,runninghub}.py`
- Modify: `tts_erp_v2/video_qc/queue.py`, `tts_erp_v2/api/v2/video_qc.py`
- Modify: `tts_erp_v2/video_generation/worker.py`
- Test: `tests/outfit_video/test_qc_bridge.py`

**Interfaces:**
- Consumes: 当前 Attempt final Artifact 和冻结 `GenerationJob.inputs["productImage"]`。
- Produces: `enqueue_generated_artifact(session, artifact_id) -> QCJob`、`QCJob.generation_artifact_id`。

- [ ] **Step 1: 写失败测试**

```python
def test_generated_final_artifact_is_claimable_with_frozen_reference(db_session):
    artifact = make_final_artifact(db_session)
    job = enqueue_generated_artifact(db_session, artifact.id)
    db_session.commit()
    node = make_enabled_node(db_session)
    claimed = claim_job(db_session, node.id)
    assert claimed["jobId"] == job.id
    assert claimed["videoUrl"].endswith("generated-final.mp4?TEST=1")
    assert claimed["referenceUrl"].endswith("frozen-product.png?TEST=1")
```

```python
def test_qc_finish_rejects_hash_from_another_artifact(db_session):
    job = enqueue_generated_artifact(db_session, make_final_artifact(db_session).id)
    with pytest.raises(HTTPException) as error:
        verify_generated_hash(job, "0" * 64)
    assert error.value.status_code == 409
```

- [ ] **Step 2: 运行测试确认失败**

Run: `bash scripts/test_isolated.sh fast tests/outfit_video/test_qc_bridge.py`
Expected: `enqueue_generated_artifact` 不存在，测试失败。

- [ ] **Step 3: 加法迁移与来源适配**

`0147` 为 `media.qc_jobs` 增加 `generation_artifact_id`，并创建后续 Drive 交付表。QC 来源必须满足 `source IS NOT NULL OR generation_artifact_id IS NOT NULL`。`claim` 同时接受两类来源；生成来源通过 `runninghub.ObjectStore.url(bucket,key)` 签名视频与冻结商品图。

```python
def enqueue_generated_artifact(session: Session, artifact_id: str) -> QCJob:
    artifact = session.get(GenerationArtifact, artifact_id)
    if artifact is None or artifact.kind != "final":
        raise ValueError("GENERATED_FINAL_ARTIFACT_REQUIRED")
    existing = session.scalar(select(QCJob).where(
        QCJob.generation_artifact_id == artifact_id
    ))
    if existing:
        return existing
    attempt = session.get(GenerationAttempt, artifact.attempt_id)
    job = QCJob(
        id=uuid4().hex,
        name=f"generated-{artifact_id}.mp4",
        actor="video-generation-worker",
        generation_artifact_id=artifact_id,
        settings=Settings().model_dump(),
        state="queued",
    )
    session.add(job)
    session.flush()
    return job
```

在生成 Worker 登记 final Artifact 的同一数据库事务中调用；`finish` 核对 `QCResult.sha256 == GenerationArtifact.sha256`，不合法回执不能完成 QC。

- [ ] **Step 4: 跑 QC 桥接与既有 QC 回归**

Run: `bash scripts/test_isolated.sh fast tests/outfit_video/test_qc_bridge.py tests/api/test_video_qc.py tests/video_generation/test_worker.py`
Expected: 生成来源可领取、哈希不符拒绝、旧媒体 QC 行为不变、Worker 不重复入队。

- [ ] **Step 5: 提交**

```bash
git add alembic/versions/0147_outfit_video_delivery.py tts_erp_v2/outfit_video \
  tts_erp_v2/db/models tts_erp_v2/video_qc tts_erp_v2/api/v2/video_qc.py \
  tts_erp_v2/video_generation/worker.py tests/outfit_video/test_qc_bridge.py
git commit -m "feat: 生成成片自动进入边缘质检"
```

### Task 3: Google Drive 交付 Worker 与幂等上传

**Files:**
- Create: `tts_erp_v2/outfit_video/{drive_client,delivery}.py`
- Create: `tts_erp_v2/db/models/outfit_video.py`
- Create: `tests/outfit_video/test_drive_delivery.py`
- Modify: `tts_erp_v2/api/v2/video_qc.py`, `tts_erp_v2/db/models/__init__.py`

**Interfaces:**
- Consumes: `video_search.drive_client` 的 OAuth AuthorizedSession 和 file ID 校验。
- Produces: `DriveDelivery`、`DriveClient.upload_resumable()`、`process_delivery_once()`、`downloadEligible`。

- [ ] **Step 1: 写 Drive 上传和状态测试**

```python
def test_drive_upload_uses_preassigned_id_and_verifies_sha256(fake_drive):
    delivery = make_delivery(sha256="a" * 64)
    result = process_delivery_once(delivery, drive=fake_drive)
    assert fake_drive.generated_ids == [delivery.drive_file_id]
    assert fake_drive.uploads[0].supports_all_drives is True
    assert result.upload_state == "ready"
    assert result.web_view_link.endswith("/view")
```

```python
def test_drive_delivery_does_not_open_before_metadata_matches(fake_drive):
    fake_drive.metadata["sha256Checksum"] = "0" * 64
    result = process_delivery_once(make_delivery(), drive=fake_drive)
    assert result.upload_state == "error"
    assert result.error == "DRIVE_CONTENT_HASH_MISMATCH"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `bash scripts/test_isolated.sh fast tests/outfit_video/test_drive_delivery.py`
Expected: Drive 交付模块不存在。

- [ ] **Step 3: 实现交付登记和 Drive 客户端**

QC `final=通过` 时创建 `pending` 交付：原片指向 GenerationArtifact，修复副本指向 QC 上传对象。Drive client 使用 `files.generateIds` 预分配 ID，resumable upload 分片为 256 KiB 倍数；完成读取 `size/sha256Checksum/trashed/capabilities.canDownload`。只有全部一致才置 `ready`。

```python
READY_FIELDS = "id,driveId,size,sha256Checksum,trashed,capabilities,webViewLink"

def delivery_is_ready(row: DriveDelivery, metadata: dict) -> bool:
    return (
        row.upload_state == "ready"
        and metadata["id"] == row.drive_file_id
        and int(metadata["size"]) == row.size
        and metadata.get("sha256Checksum") == row.sha256
        and metadata.get("trashed") is False
        and metadata.get("capabilities", {}).get("canDownload") is True
    )
```

提供 `python -m tts_erp_v2.outfit_video.delivery --once`，使用短事务认领和完成，Drive I/O 不持有数据库行锁。不记录 OAuth 或 resumable URI 到普通业务表。

- [ ] **Step 4: 跑 Drive 与 QC 回归**

Run: `bash scripts/test_isolated.sh fast tests/outfit_video tests/video_search/test_drive_client.py`
Expected: 预生成 ID 重试不重复、哈希错误不放行、现有 Drive 用例不受影响。

- [ ] **Step 5: 提交**

```bash
git add tts_erp_v2/outfit_video tts_erp_v2/db/models/outfit_video.py \
  tts_erp_v2/api/v2/video_qc.py tests/outfit_video/test_drive_delivery.py
git commit -m "feat: 合格视频交付 Google Drive"
```

### Task 4: 下载列表、授权流式读取和 ZIP 导出

**Files:**
- Create: `tts_erp_v2/api/v2/outfit_video/{__init__,downloads.py}`
- Create: `tts_erp_v2/outfit_video/downloads.py`
- Test: `tests/outfit_video/test_downloads.py`

**Interfaces:**
- Consumes: `DriveDelivery.upload_state == "ready"` 和 Drive 元数据。
- Produces: `GET /downloads`、`GET /downloads/{id}`、`GET /downloads/{id}/content`、`POST /downloads/export`。

- [ ] **Step 1: 写下载门禁和 ZIP 测试**

```python
def test_only_verified_drive_delivery_is_downloadable(client, ready_delivery):
    listed = client.get("/v2/video-generation/downloads").json()
    assert listed["items"][0]["downloadEligible"] is True
    response = client.get(f"/v2/video-generation/downloads/{ready_delivery.id}/content")
    assert response.status_code == 200
    assert response.content == b"TEST_video"
    assert "Authorization" not in response.text
```

```python
def test_zip_export_is_streamed_to_drive_with_manifest(client, ready_delivery):
    response = client.post(
        "/v2/video-generation/downloads/export",
        json={"requestId": "TEST_export_1", "deliveryIds": [ready_delivery.id]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["zip"]["fileId"] and body["manifest"]["fileId"]
    assert body["zip"]["sha256"]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `bash scripts/test_isolated.sh fast tests/outfit_video/test_downloads.py`
Expected: 下载路由 404。

- [ ] **Step 3: 实现下载和导出**

列表只返回 ready 且 Drive 元数据仍有效的记录。内容路由返回 `StreamingResponse`，在打开响应前完成权限和 Drive 校验，随后以 `alt=media` 流式读取，支持 Range。ZIP 使用 `ZIP_STORED` 逐文件写入 Drive resumable stream，manifest 包含 QCJob、Attempt、Drive file ID 和 SHA-256；`requestId + requestHash` 防重复导出。

```python
@router.get("/downloads/{delivery_id}/content")
def content(delivery_id: str, session: SessionDep) -> StreamingResponse:
    row, metadata = require_downloadable(session, delivery_id)
    upstream = drive().open_content(row.drive_file_id)
    return StreamingResponse(
        upstream.iter_bytes(),
        media_type=row.content_type,
        headers=content_disposition(row, metadata),
    )
```

- [ ] **Step 4: 跑 API、权限和异常回归**

Run: `bash scripts/test_isolated.sh fast tests/outfit_video tests/access/test_route_page_coverage.py`
Expected: 待上传、哈希错误、无权限、Drive 回收站均不可下载；ZIP 不含未合格对象。

- [ ] **Step 5: 提交**

```bash
git add tts_erp_v2/api/v2/outfit_video tts_erp_v2/outfit_video/downloads.py \
  tests/outfit_video/test_downloads.py
git commit -m "feat: 增加 Drive 内容下载与 ZIP 导出"
```

### Task 5: 四工作区 React 前端

**Files:**
- Create: `frontend/src/pages/outfit-video/{index.tsx,CreateGeneration.tsx,GenerationManagement.tsx,QualityManagement.tsx,DownloadManagement.tsx,contracts.ts,requests.ts,outfit-video.css}`
- Create: `frontend/src/pages/outfit-video/index.test.tsx`
- Restore/Modify: `frontend/src/pages/video-generation/DispatchConfirmation.tsx`
- Modify: `frontend/src/app/page-loader.ts`, `tts_erp_v2/api/v2/{pages,frontend_pages}.py`

**Interfaces:**
- Consumes: 素材 `/v2/media/assets|packs`、生成 `/v2/video-generation/*`、QC `/v2/video-qc/dashboard`、Drive 下载 API。
- Produces: `/v2/pages/runninghub#create|generation|quality|downloads`。

- [ ] **Step 1: 写失败组件测试**

```tsx
it('supports additive mouse drag selection without a phantom click', async () => {
  renderPage();
  const suit = await screen.findByLabelText('选择 黑色西装');
  const sport = screen.getByLabelText('选择 运动套装');
  await drag(suit, sport);
  expect(screen.getAllByRole('checkbox', {checked: true})).toHaveLength(8);
  await user.click(suit);
  expect(screen.getAllByRole('checkbox', {checked: true})).toHaveLength(7);
});

it('shows Drive eligibility only from the server', async () => {
  renderPage('downloads');
  expect(await screen.findByText('Google Drive · 共享云端硬盘')).toBeVisible();
  expect(screen.getByText('修复副本')).toBeVisible();
  expect(screen.queryByText('人工通过')).not.toBeInTheDocument();
});
```

- [ ] **Step 2: 运行组件测试确认失败**

Run: `npm --prefix frontend run test:unit -- src/pages/outfit-video/index.test.tsx`
Expected: 页面模块不存在。

- [ ] **Step 3: 实现四个工作区**

创建页用原生 checkbox 卡片、六列紧凑网格、跨页保留选择、当前全选/清空、Pointer Capture 拖选、素材包整包加入、视频排序；保存批次后复用派发确认完成 estimate/start。生成页显示两轴进度和资源。QC 页显示节点、初判/最终、证据与异常操作，不提供人工改写结论。下载页展示 Drive 交付状态、单文件下载、ZIP 导出和授权 Drive 链接。

所有 GET 使用共享 `useRealtimeRead`，加载和结果反馈使用共享 Toast；hash 导航使用 `<nav><a aria-current>`，不是 ARIA tablist。

- [ ] **Step 4: 跑组件、类型与构建**

Run: `npm --prefix frontend run test:unit -- src/pages/outfit-video/index.test.tsx && npm --prefix frontend run typecheck && npm --prefix frontend run build`
Expected: 组件交互、TypeScript、Vite manifest 和 `pages.json` 通过。

- [ ] **Step 5: 提交**

```bash
git add frontend/src/pages/outfit-video frontend/src/app/page-loader.ts \
  tts_erp_v2/api/v2/pages.py tts_erp_v2/api/v2/frontend_pages.py
git commit -m "feat: 实现换装视频统一工作区"
```

### Task 6: 契约、运维文档和完整验收

**Files:**
- Modify: `docs/api/{video-generation,external-api}.md`, `docs/guides/{current-pages,video-qc}.md`
- Modify: `docs/design/outfit-video-gpu-refactor.md`, `.env.example`
- Modify: `docs/api/_generated/endpoints.md`, `docs/schema/schema_tts_erp.sql`
- Create: `scripts/systemd/tts-erp-outfit-delivery.service`

- [ ] **Step 1: 更新运行配置和文档**

新增 `GOOGLE_DRIVE_DELIVERY_ROOT` 和目标 Shared Drive ID 的非秘密配置说明；OAuth 只引用现有授权。Drive Worker 独立 unit，明确 dry-run、未知上传核对、配额错误和回退。

- [ ] **Step 2: 生成契约和 schema**

Run: `python scripts/dump_api_contract.py && bash scripts/regen_schema.py --db-url <隔离模板连接>`
Expected: 新下载端点、角色和 0147 表结构进入生成物。

- [ ] **Step 3: 完整验证**

Run: `bash scripts/test_isolated.sh fast tests/api/test_video_generation.py tests/video_generation tests/outfit_video tests/video_search/test_drive_client.py tests/access/test_route_page_coverage.py`
Run: `npm --prefix frontend run typecheck && npm --prefix frontend run build`
Run: `git diff --check`
Expected: 全部通过；真实 AIGate 和 Drive 不调用。再推送分支开 PR，以 CI 全绿为最终门禁。

- [ ] **Step 4: 提交并开 PR**

```bash
git add docs .env.example scripts/systemd/tts-erp-outfit-delivery.service
git commit -m "docs: 完善换装视频交付与运维契约"
git push -u origin feature/outfit-video-workspace
gh pr create --base master --title "feat: 换装视频生成质检下载一体化"
```
