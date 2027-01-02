import { Button, Chip, Input, Label, TextField } from '@heroui/react';
import { useEffect, useRef, useState } from 'react';
import { useOperationToast } from '../../shared/operation-toast';
import { ReadToast } from '../../shared/read-toast';
import { decodeAsset, decodeAssetList, type Asset } from '../media-assets/contracts';
import { confirmUpload, imageTypes, requestUpload, transferMediaFile } from '../media-assets/media-upload';
import { mediaError } from '../media-assets/media-ui';
import DispatchDialog from './DispatchDialog';
import FlowSteps, { type FlowStepItem } from './FlowSteps';
import ReferenceVideos from './ReferenceVideos';
import { batchStatusLabels, decodeBatch, decodeProviders, decodeWorkflows, type Batch } from './contracts';
import { command, errorText, useRead } from './requests';

const PAGE_SIZE = 24;
const acceptedImageTypes = imageTypes.split(',');
const wizardSteps: readonly FlowStepItem[] = [
  { id: 'images', label: '上传服装图片', description: '批量上传或从素材库选择' },
  { id: 'videos', label: '选择参考视频', description: '按文件夹浏览，左右切换预览' },
  { id: 'generate', label: '生成视频', description: '核对素材并确认派发' },
];

function outputSpecLabels(spec: Record<string, unknown>): string[] {
  const labels: string[] = [];
  const present = (value: unknown) => value !== undefined && value !== null && value !== '';
  if (present(spec.width) && present(spec.height)) labels.push(`分辨率 ${String(spec.width)}×${String(spec.height)}`);
  else if (present(spec.width)) labels.push(`宽度 ${String(spec.width)}`);
  else if (present(spec.height)) labels.push(`高度 ${String(spec.height)}`);
  if (present(spec.fps)) labels.push(`帧率 ${String(spec.fps)} fps`);
  const duration = spec.seconds ?? spec.durationSeconds;
  if (present(duration)) labels.push(`时长 ${String(duration)} 秒`);
  if (present(spec.codec)) labels.push(`编码 ${spec.codec === 'h264' ? 'H.264' : String(spec.codec).toUpperCase()}`);
  if (spec.audio === 'silent') labels.push('无音频');
  return labels;
}

interface DragState {
  pointerId: number;
  startX: number;
  startY: number;
  base: Set<string>;
  mode: 'add' | 'remove';
  active: boolean;
}

interface DragRectangle {
  left: number;
  top: number;
  width: number;
  height: number;
}

interface UploadItem {
  key: string;
  name: string;
  progress: number;
  status: 'queued' | 'uploading' | 'done' | 'failed';
  error?: string;
  assetId?: string;
}

export default function CreateGeneration({ root, canWrite }: { root: string; canWrite: boolean }) {
  const notify = useOperationToast();
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [imagesRevision, setImagesRevision] = useState(0);
  const [imageOffset, setImageOffset] = useState(0);
  const [queryDraft, setQueryDraft] = useState('');
  const [appliedQuery, setAppliedQuery] = useState('');
  const imageParams = new URLSearchParams({
    kind: 'image', status: 'ready', limit: String(PAGE_SIZE), offset: String(imageOffset),
  });
  if (appliedQuery) imageParams.set('keyword', appliedQuery);
  const images = useRead(root, `/v2/media/assets?${imageParams.toString()}`, imagesRevision, decodeAssetList);
  const videos = useRead(root, '/v2/media/assets?kind=video&status=ready&limit=200&offset=0', 0, decodeAssetList);
  const workflows = useRead(root, '/v2/video-generation/workflows', 0, decodeWorkflows, 0);
  const providers = useRead(root, '/v2/video-generation/providers', 0, decodeProviders, 0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [sequence, setSequence] = useState<string[]>([]);
  const [knownAssets, setKnownAssets] = useState<Map<string, Asset>>(new Map());
  const [uploadedImages, setUploadedImages] = useState<Map<string, Asset>>(new Map());
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [batch, setBatch] = useState<Batch>();
  const [dispatchOpen, setDispatchOpen] = useState(false);
  const [supersededBatch, setSupersededBatch] = useState<Batch>();
  const batchRef = useRef<Batch | undefined>(undefined);
  const requestId = useRef(crypto.randomUUID());
  const saving = useRef(false);
  const gridRef = useRef<HTMLDivElement>(null);
  const drag = useRef<DragState | null>(null);
  const suppressClick = useRef<{ x: number; y: number } | null>(null);
  const [dragRectangle, setDragRectangle] = useState<DragRectangle>();
  const fileInput = useRef<HTMLInputElement>(null);
  const uploadFiles = useRef(new Map<string, File>());
  const uploadQueue = useRef<string[]>([]);
  const uploadControllers = useRef(new Map<string, AbortController>());
  const uploadPumping = useRef(false);
  const uploadMounted = useRef(true);
  const uploadSequence = useRef(0);

  useEffect(() => {
    if (images.data?.items.length) rememberAssets(images.data.items);
  }, [images.data]);

  useEffect(() => {
    if (videos.data?.items.length) rememberAssets(videos.data.items);
  }, [videos.data]);

  useEffect(() => {
    uploadMounted.current = true;
    return () => {
      uploadMounted.current = false;
      uploadControllers.current.forEach((controller) => controller.abort());
    };
  }, []);

  function rememberAssets(assets: Asset[]) {
    if (!assets.length) return;
    setKnownAssets((current) => {
      let changed = false;
      const next = new Map(current);
      assets.forEach((asset) => {
        if (!asset.assetId || next.has(asset.assetId)) return;
        next.set(asset.assetId, asset);
        changed = true;
      });
      return changed ? next : current;
    });
  }

  function invalidate() {
    requestId.current = crypto.randomUUID();
    if (batchRef.current) {
      setSupersededBatch(batchRef.current);
      batchRef.current = undefined;
      setBatch(undefined);
      setDispatchOpen(false);
    }
  }

  function toggle(id: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
    invalidate();
  }

  function addVideos(assets: Asset[]) {
    if (!assets.length) return;
    rememberAssets(assets);
    setSequence((current) => {
      const next = [...current];
      assets.forEach((asset) => { if (!next.includes(asset.assetId)) next.push(asset.assetId); });
      return next;
    });
    invalidate();
  }

  function addFolderVideos(assets: Asset[]) {
    if (!assets.length) return;
    rememberAssets(assets);
    const folderIds: string[] = [];
    assets.forEach((asset) => { if (!folderIds.includes(asset.assetId)) folderIds.push(asset.assetId); });
    setSequence((current) => [...current.filter((id) => !folderIds.includes(id)), ...folderIds]);
    invalidate();
  }

  function clearVideos() {
    setSequence([]);
    invalidate();
  }

  function removeVideo(id: string) {
    setSequence((current) => current.filter((item) => item !== id));
    invalidate();
  }

  function moveVideo(index: number, delta: number) {
    setSequence((current) => {
      const target = index + delta;
      if (target < 0 || target >= current.length) return current;
      const next = [...current];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
    invalidate();
  }

  function updateUpload(key: string, patch: Partial<UploadItem>) {
    if (!uploadMounted.current) return;
    setUploads((current) => current.map((item) => item.key === key ? { ...item, ...patch } : item));
  }

  async function uploadOne(key: string) {
    const file = uploadFiles.current.get(key);
    if (!file) return false;
    updateUpload(key, { status: 'uploading', progress: 0, error: undefined });
    try {
      const ticket = await requestUpload(root, file, file.name.slice(0, 255), []);
      const controller = new AbortController();
      uploadControllers.current.set(key, controller);
      try {
        await transferMediaFile(ticket, file, controller, (progress) => updateUpload(key, { progress }));
      } finally {
        uploadControllers.current.delete(key);
      }
      await confirmUpload(root, ticket);
      let asset: Asset | undefined;
      try {
        asset = decodeAsset(await command<unknown>(root, `/v2/media/assets/${encodeURIComponent(ticket.assetId)}`, 'GET'));
      } catch {
        asset = undefined;
      }
      if (!uploadMounted.current) return false;
      setSelected((current) => new Set(current).add(ticket.assetId));
      if (asset) {
        const uploaded = asset;
        rememberAssets([uploaded]);
        setUploadedImages((current) => {
          const next = new Map(current);
          next.set(uploaded.assetId, uploaded);
          return next;
        });
      }
      invalidate();
      updateUpload(key, { status: 'done', progress: 100, assetId: ticket.assetId });
      return true;
    } catch (error) {
      updateUpload(key, { status: 'failed', error: mediaError(error, true) });
      return false;
    }
  }

  async function pumpUploads() {
    if (uploadPumping.current) return;
    uploadPumping.current = true;
    let uploaded = 0;
    let failed = 0;
    const names: string[] = [];
    try {
      while (uploadQueue.current.length && uploadMounted.current) {
        const key = uploadQueue.current.shift()!;
        const name = uploadFiles.current.get(key)?.name ?? '未命名图片';
        if (await uploadOne(key)) { uploaded += 1; names.push(name); } else failed += 1;
      }
    } finally {
      uploadPumping.current = false;
    }
    if (!uploadMounted.current) return;
    if (uploaded) {
      setImagesRevision((value) => value + 1);
      const summaryNames = names.length > 3 ? `${names.slice(0, 3).join('、')} 等 ${names.length} 张` : names.join('、');
      notify.success(`已上传 ${uploaded} 张服装图片：${summaryNames}`, '已自动加入并选入本批服装图片');
    }
    if (failed) notify.failure(`有 ${failed} 张图片上传失败`, '可在上传列表重试或重新选择文件');
  }

  function enqueueFiles(fileList: FileList | File[]) {
    if (!canWrite) return;
    const files = Array.from(fileList);
    if (!files.length) return;
    const items: UploadItem[] = [];
    let pending = 0;
    files.forEach((file) => {
      uploadSequence.current += 1;
      const key = `upload-${uploadSequence.current}`;
      if (!file.size) {
        items.push({ key, name: file.name, progress: 0, status: 'failed', error: '文件为空' });
        return;
      }
      if (!acceptedImageTypes.includes(file.type)) {
        items.push({ key, name: file.name, progress: 0, status: 'failed', error: '仅支持 JPG、PNG、WebP、GIF 图片' });
        return;
      }
      uploadFiles.current.set(key, file);
      items.push({ key, name: file.name, progress: 0, status: 'queued' });
      uploadQueue.current.push(key);
      pending += 1;
    });
    setUploads((current) => [...current, ...items]);
    if (pending > 0) void pumpUploads();
  }

  function retryUpload(key: string) {
    if (!uploadFiles.current.has(key) || uploadQueue.current.includes(key)) return;
    updateUpload(key, { status: 'queued', progress: 0, error: undefined });
    uploadQueue.current.push(key);
    void pumpUploads();
  }

  function clearFinishedUploads() {
    setUploads((current) => {
      const remaining = current.filter((item) => item.status === 'queued' || item.status === 'uploading');
      current.forEach((item) => {
        if (item.status === 'done' || item.status === 'failed') uploadFiles.current.delete(item.key);
      });
      return remaining;
    });
  }

  function onPickImages(event: React.ChangeEvent<HTMLInputElement>) {
    const input = event.currentTarget;
    if (input.files?.length) enqueueFiles(input.files);
    input.value = '';
  }

  function onDropImages(event: React.DragEvent<HTMLDivElement>) {
    event.preventDefault();
    if (event.dataTransfer?.files?.length) enqueueFiles(event.dataTransfer.files);
  }

  function onPointerDown(event: React.PointerEvent<HTMLDivElement>) {
    if (event.pointerType !== 'mouse' || event.button !== 0) return;
    const startElement = (event.target as Element | null)?.closest?.('[data-image]') ?? null;
    const startId = startElement?.getAttribute('data-image') ?? undefined;
    drag.current = {
      pointerId: event.pointerId, startX: event.clientX, startY: event.clientY,
      base: new Set(selected), mode: startId && selected.has(startId) ? 'remove' : 'add', active: false,
    };
  }

  function onPointerMove(event: React.PointerEvent<HTMLDivElement>) {
    const current = drag.current;
    const grid = gridRef.current;
    if (!current || !grid || current.pointerId !== event.pointerId) return;
    if (!current.active && Math.hypot(event.clientX - current.startX, event.clientY - current.startY) < 6) return;
    if (!current.active) {
      current.active = true;
      grid.setPointerCapture(event.pointerId);
      grid.classList.add('is-dragging');
    }
    event.preventDefault();
    const bounds = grid.getBoundingClientRect();
    const left = Math.min(current.startX, event.clientX);
    const top = Math.min(current.startY, event.clientY);
    const right = Math.max(current.startX, event.clientX);
    const bottom = Math.max(current.startY, event.clientY);
    const next = new Set(current.base);
    grid.querySelectorAll<HTMLElement>('[data-image]').forEach((card) => {
      const rect = card.getBoundingClientRect();
      if (rect.left < right && rect.right > left && rect.top < bottom && rect.bottom > top) {
        const id = card.dataset.image!;
        if (current.mode === 'remove') next.delete(id); else next.add(id);
      }
    });
    setSelected(next);
    setDragRectangle({
      left: left - bounds.left + grid.scrollLeft,
      top: top - bounds.top + grid.scrollTop,
      width: right - left,
      height: bottom - top,
    });
  }

  function onPointerUp(event: React.PointerEvent<HTMLDivElement>) {
    const grid = gridRef.current;
    const current = drag.current;
    if (!current || !grid || current.pointerId !== event.pointerId) return;
    if (current.active) {
      event.preventDefault();
      invalidate();
      suppressClick.current = { x: event.clientX, y: event.clientY };
      grid.classList.remove('is-dragging');
      if (grid.hasPointerCapture(event.pointerId)) grid.releasePointerCapture(event.pointerId);
      setDragRectangle(undefined);
      setTimeout(() => { suppressClick.current = null; }, 0);
    }
    drag.current = null;
  }

  async function save() {
    if (!canWrite || !aigate || providers.loading || providers.error || !selected.size || !sequence.length || saving.current) return;
    saving.current = true;
    setBusy(true);
    const closePending = notify.pending('正在保存生成计划');
    try {
      const items = [...selected].flatMap((productImage) => sequence.map((referenceVideo) => ({
        productImage: { assetId: productImage }, referenceVideo: { assetId: referenceVideo },
      })));
      const created = await command<unknown>(root, '/v2/video-generation/batches', 'POST', {
        requestId: requestId.current, workflowId: 'motion-sol16', workflowVersion: 1, mode: 'live', items,
      });
      const createdBatch = decodeBatch(created);
      batchRef.current = createdBatch;
      setBatch(createdBatch);
      setDispatchOpen(true);
      setSupersededBatch(undefined);
      notify.success('生成计划已保存', '素材已冻结，确认派发后才会启动计费。');
    } catch (error) {
      notify.failure('保存生成计划失败', errorText(error));
    } finally {
      closePending();
      saving.current = false;
      setBusy(false);
    }
  }

  const libraryItems = images.data?.items ?? [];
  const mergedImages = [
    ...(imageOffset === 0 && !appliedQuery
      ? [...uploadedImages.values()].filter((item) => !libraryItems.some((row) => row.assetId === item.assetId))
      : []),
    ...libraryItems,
  ];
  const rows = mergedImages;
  const imageTotal = Math.max(Number(images.data?.total ?? 0), mergedImages.length);
  const workflow = workflows.data?.items.find((item) => item.key === 'motion-sol16@1');
  const aigate = providers.data?.items.find((item) => item.provider === 'aigate' && item.enabled);
  const outputSpecs = workflow ? outputSpecLabels(workflow.outputSpec) : [];
  const uploading = uploads.some((item) => item.status === 'queued' || item.status === 'uploading');
  const canNextToVideos = selected.size > 0;
  const canNextToGenerate = canNextToVideos && sequence.length > 0;

  function selectStep(index: number) {
    if (index === 0) setStep(1);
    else if (index === 1 && canNextToVideos) setStep(2);
    else if (index === 2 && canNextToGenerate) setStep(3);
  }

  function stepSelectable(index: number) {
    if (index === 0) return true;
    if (index === 1) return canNextToVideos;
    return canNextToGenerate;
  }

  return <div className="ov-create">
    <ReadToast loading={images.loading} title="正在读取公共图片素材" />
    <ReadToast title="图片素材读取失败" error={images.error} retry={images.retry} blocked={images.blocked} />
    <ReadToast title="工作流读取失败" error={workflows.error} retry={workflows.retry} blocked={workflows.blocked} />
    <ReadToast loading={providers.loading} title="正在读取智算云扉配置" />
    <ReadToast title="供应商配置读取失败" error={providers.error} retry={providers.retry} blocked={providers.blocked} />

    <section className="ov-card ov-wizard-bar" aria-label="创建生成步骤">
      <FlowSteps label="创建生成步骤" items={wizardSteps} current={step - 1} canSelect={stepSelectable} onSelect={selectStep} />
    </section>

    {step === 1 && <section className="ov-card ov-stage" aria-labelledby="ov-images-title">
      <div className="ov-card-header">
        <h2 id="ov-images-title">上传服装图片 <Chip size="sm">已选 {selected.size} 张</Chip></h2>
        <div className="ov-selection-tools">
          <Button size="sm" variant="secondary" onPress={() => {
            setSelected((current) => new Set([...current, ...rows.map((item) => item.assetId)]));
            invalidate();
          }}>全选当前页</Button>
          <Button size="sm" variant="ghost" isDisabled={!selected.size} onPress={() => { setSelected(new Set()); invalidate(); }}>清空全部</Button>
        </div>
      </div>
      {!canWrite && <p role="status">当前账号为只读权限，不能上传服装图片。</p>}
      <div className="ov-upload-zone"
        onClick={(event) => {
          if (!canWrite) return;
          const target = event.target as Element | null;
          if (target?.closest('button, input, a')) return;
          fileInput.current?.click();
        }}
        onDragOver={(event) => { event.preventDefault(); }} onDrop={onDropImages}>
        <div className="ov-upload-copy">
          <strong>批量上传服装图片</strong>
          <span className="ov-muted ov-small">支持 JPG、PNG、WebP、GIF，可一次选择多张；上传完成后自动入库并选入本批。</span>
        </div>
        <input ref={fileInput} className="ov-upload-input" type="file" multiple hidden
          aria-label="选择要上传的服装图片" accept={imageTypes} disabled={!canWrite} onChange={onPickImages} />
        <Button size="sm" variant="secondary" isDisabled={!canWrite} onPress={() => fileInput.current?.click()}>选择图片上传</Button>
      </div>
      {uploads.length > 0 && <div className="ov-upload-panel">
        <div className="ov-upload-head">
          <strong>上传列表 {uploading ? '· 正在上传' : ''}</strong>
          <Button size="sm" variant="ghost" onPress={clearFinishedUploads}>清除已完成</Button>
        </div>
        <ul className="ov-upload-list" aria-label="上传列表">
          {uploads.map((item) => <li key={item.key} className={`ov-upload-item is-${item.status}`}>
            <span className="ov-upload-name">{item.name}</span>
            <span className="ov-upload-status">
              {item.status === 'queued' && '等待上传'}
              {item.status === 'uploading' && `上传中 ${item.progress}%`}
              {item.status === 'done' && '已入库并选中'}
              {item.status === 'failed' && (item.error ?? '上传失败')}
            </span>
            {item.status === 'failed' && uploadFiles.current.has(item.key)
              && <Button size="sm" variant="ghost" onPress={() => retryUpload(item.key)}>重试</Button>}
          </li>)}
        </ul>
      </div>}
      <p className="ov-muted ov-small">点击单张切换选中；按住鼠标左键拖动可批量选中或取消（从已选图片上开始拖动为取消，从未选图片上开始为选中）；翻页后保留已选。</p>
      <div className="ov-filter-bar">
        <TextField value={queryDraft} onChange={setQueryDraft}>
          <Label>搜索全部服装图片</Label><Input placeholder="名称或标签" />
        </TextField>
        <Button size="sm" variant="secondary" onPress={() => { setAppliedQuery(queryDraft.trim()); setImageOffset(0); }}>查询</Button>
        {appliedQuery && <Button size="sm" variant="ghost" onPress={() => { setQueryDraft(''); setAppliedQuery(''); setImageOffset(0); }}>清除搜索</Button>}
      </div>
      <div className="ov-asset-grid" id="image-grid" ref={gridRef}
        onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}
        onClickCapture={(event) => {
          const suppressed = suppressClick.current;
          if (!suppressed) return;
          suppressClick.current = null;
          if (event.clientX !== suppressed.x || event.clientY !== suppressed.y) return;
          event.preventDefault();
          event.stopPropagation();
        }}>
        {dragRectangle && <div className="ov-drag-rectangle" style={{
          left: dragRectangle.left, top: dragRectangle.top, width: dragRectangle.width, height: dragRectangle.height,
        }} />}
        {rows.map((asset) => <label className={`ov-asset ${selected.has(asset.assetId) ? 'is-selected' : ''}`}
          data-image={asset.assetId} key={asset.assetId}>
          <input className="ov-native-check" type="checkbox" checked={selected.has(asset.assetId)}
            onChange={() => toggle(asset.assetId)} aria-label={`选择 ${asset.filename}`} />
          <span className="ov-asset-check" aria-hidden="true">✓</span>
          {asset.url
            ? <img className="ov-garment" src={asset.url} alt="" loading="lazy" />
            : <span className="ov-garment ov-image-placeholder" aria-hidden="true">图片</span>}
          <span className="ov-asset-meta"><span className="ov-asset-name">{asset.filename}</span></span>
        </label>)}
      </div>
      {images.data && !rows.length && !images.loading && <p className="ov-muted">{appliedQuery ? `没有匹配「${appliedQuery}」的服装图片。` : '当前页没有图片。'}</p>}
      <div className="ov-pagination">
        <span>{appliedQuery ? `搜索「${appliedQuery}」共 ${imageTotal} 张 · 第 ${Math.floor(imageOffset / PAGE_SIZE) + 1} 页` : `共 ${imageTotal} 张 · 第 ${Math.floor(imageOffset / PAGE_SIZE) + 1} 页`}</span>
        <Button size="sm" variant="ghost" isDisabled={!imageOffset || images.loading}
          onPress={() => setImageOffset((value) => Math.max(0, value - PAGE_SIZE))}>上一页</Button>
        <Button size="sm" variant="ghost" isDisabled={imageOffset + PAGE_SIZE >= imageTotal || images.loading}
          onPress={() => setImageOffset((value) => value + PAGE_SIZE)}>下一页</Button>
      </div>
      <div className="ov-step-actions">
        <span className="ov-muted ov-small">{selected.size ? `已选 ${selected.size} 张服装图` : '请至少选择 1 张服装图'}</span>
        <Button onPress={() => { if (canNextToVideos) setStep(2); }} isDisabled={!canNextToVideos}>下一步：选择参考视频</Button>
      </div>
    </section>}

    {step === 2 && <ReferenceVideos root={root} videos={videos.data?.items ?? []} videosLoading={videos.loading}
      videosError={videos.error} videosBlocked={videos.blocked} videosRetry={videos.retry}
      videosTotal={Number(videos.data?.total ?? 0)} imageCount={selected.size} knownAssets={knownAssets}
      sequence={sequence}
      onAddVideos={addVideos} onAddFolderVideos={addFolderVideos} onClearVideos={clearVideos}
      onRemoveVideo={removeVideo} onMoveVideo={moveVideo}
      onBack={() => setStep(1)} onNext={() => { if (canNextToGenerate) setStep(3); }} />}

    {step === 3 && <section className="ov-card ov-stage" aria-labelledby="ov-plan-title">
      <div className="ov-card-header"><h2 id="ov-plan-title">确认生成计划 <Chip size="sm">{batch ? '已保存' : '待保存'}</Chip></h2></div>
      <div className="ov-summary-total"><strong>{batch?.total ?? selected.size * sequence.length}</strong><span>{batch ? '已保存的任务数' : '按当前选择将生成的任务数'}</span></div>
      <p className="ov-muted">{selected.size} 张服装图 × {sequence.length} 段参考视频</p>
      <dl className="ov-summary-list">
        <div><dt>供应商</dt><dd>{aigate ? '智算云扉' : providers.data ? '未配置智算云扉' : '读取中…'}</dd></div>
        <div><dt>工作流</dt><dd>{workflow ? `换装视频生成（第 ${workflow.workflowVersion} 版）` : workflows.data ? '未注册换装视频生成工作流' : '读取中…'}</dd></div>
        <div><dt>下游流程</dt><dd>生成后自动质检，通过后上传到 Google Drive</dd></div>
        <div><dt>计划状态</dt><dd>{batch ? (batchStatusLabels[batch.status] ?? batch.status) : '尚未保存'}</dd></div>
      </dl>
      {workflow && outputSpecs.length > 0 && <div className="ov-specs">{outputSpecs.map((label) =>
        <Chip size="sm" key={label}>{label}</Chip>)}</div>}
      {batch && <div className="ov-saved-state" role="status">
        <strong>{`${batchStatusLabels[batch.status] ?? batch.status} · ${batch.total} 个任务`}</strong>
        <span>关闭窗口不会取消这条计划；可在“生成管理”或这里继续派发。</span>
      </div>}
      {!batch && supersededBatch && <p className="ov-plan-notice" role="status">已修改所选素材，需要重新保存生成计划。上一条待派发批次保留在“生成管理”，下次保存会创建新批次。</p>}
      <section className="ov-picked-groups" aria-label="已选素材清单">
        <div className="ov-picked-group">
          <h3>服装图片（{selected.size} 张）</h3>
          <ol className="ov-picked-list" aria-label="已选服装图片">
            {[...selected].map((id, index) => <li key={id}><span>{String(index + 1).padStart(2, '0')}</span><strong>{knownAssets.get(id)?.filename ?? `图片资产 ${id}`}</strong></li>)}
          </ol>
        </div>
        <div className="ov-picked-group">
          <h3>参考视频（{sequence.length} 段）</h3>
          <ol className="ov-picked-list" aria-label="已选参考视频">
            {sequence.map((id, index) => <li key={id}><span>{String(index + 1).padStart(2, '0')}</span><strong>{knownAssets.get(id)?.filename ?? `视频资产 ${id}`}</strong></li>)}
          </ol>
        </div>
      </section>
      {providers.data && !aigate && <p className="ov-danger" role="status">未配置智算云扉，无法保存生成计划</p>}
      {!canWrite && <p role="status">当前账号为只读权限，不能保存生成计划或启动批次。</p>}
      <p className="ov-summary-note">保存只冻结图片、视频和任务数量，不会启动计费；在派发窗口确认供应商、GPU 规格并勾选付费确认后才会开始生成。</p>
      <div className="ov-step-actions">
        <Button variant="secondary" onPress={() => setStep(2)}>上一步</Button>
        {batch
          ? <Button onPress={() => setDispatchOpen(true)}>继续派发</Button>
          : <Button isDisabled={!canWrite || !aigate || providers.loading || Boolean(providers.error) || busy || !selected.size || !sequence.length}
              isPending={busy} onPress={() => void save()}>保存生成计划</Button>}
      </div>
    </section>}

    {batch && dispatchOpen && <DispatchDialog batch={batch} root={root} canWrite={canWrite}
      onClose={() => setDispatchOpen(false)}
      onStarted={() => {
        batchRef.current = undefined;
        setBatch(undefined);
        setDispatchOpen(false);
        requestId.current = crypto.randomUUID();
        notify.success('批次已启动');
        window.location.hash = 'generation';
      }} />}
  </div>;
}
