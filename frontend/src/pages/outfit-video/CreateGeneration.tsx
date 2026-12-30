import { Button, Chip, Input, Label, TextField } from '@heroui/react';
import { useEffect, useRef, useState } from 'react';
import { useOperationToast } from '../../shared/operation-toast';
import { ReadToast } from '../../shared/read-toast';
import { decodeAssetList, decodeMediaPackFeed, decodePackVideos, type Asset } from '../media-assets/contracts';
import DispatchDialog from './DispatchDialog';
import { decodeBatch, decodeProviders, decodeWorkflows, type Batch } from './contracts';
import { command, errorText, useRead } from './requests';

const PAGE_SIZE = 24;
const VIDEO_PAGE_SIZE = 12;

interface DragState {
  pointerId: number;
  startX: number;
  startY: number;
  base: Set<string>;
  active: boolean;
}

interface DragRectangle {
  left: number;
  top: number;
  width: number;
  height: number;
}

export default function CreateGeneration({ root, canWrite }: { root: string; canWrite: boolean }) {
  const notify = useOperationToast();
  const [imageOffset, setImageOffset] = useState(0);
  const images = useRead(root, `/v2/media/assets?kind=image&status=ready&limit=${PAGE_SIZE}&offset=${imageOffset}`, 0, decodeAssetList);
  const videos = useRead(root, '/v2/media/assets?kind=video&status=ready&limit=100&offset=0', 0, decodeAssetList);
  const packs = useRead(root, '/v2/media/packs?limit=20', 0, decodeMediaPackFeed);
  const workflows = useRead(root, '/v2/video-generation/workflows', 0, decodeWorkflows, 0);
  const providers = useRead(root, '/v2/video-generation/providers', 0, decodeProviders, 0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [sequence, setSequence] = useState<string[]>([]);
  const [extraVideos, setExtraVideos] = useState<Map<string, Asset>>(new Map());
  const [query, setQuery] = useState('');
  const [videoQuery, setVideoQuery] = useState('');
  const [videoPage, setVideoPage] = useState(0);
  const [busy, setBusy] = useState(false);
  const [batch, setBatch] = useState<Batch>();
  const initializedImages = useRef(false);
  const initializedVideos = useRef(false);
  const requestId = useRef(crypto.randomUUID());
  const saving = useRef(false);
  const gridRef = useRef<HTMLDivElement>(null);
  const drag = useRef<DragState | null>(null);
  const suppressClick = useRef<{ x: number; y: number } | null>(null);
  const [dragRectangle, setDragRectangle] = useState<DragRectangle>();

  useEffect(() => {
    if (initializedImages.current || !images.data?.items.length) return;
    initializedImages.current = true;
    setSelected(new Set(images.data.items.slice(0, 2).map((item) => item.assetId)));
  }, [images.data]);

  useEffect(() => {
    if (initializedVideos.current || !videos.data?.items.length) return;
    initializedVideos.current = true;
    setSequence(videos.data.items.slice(0, 2).map((item) => item.assetId));
  }, [videos.data]);

  function invalidate() {
    requestId.current = crypto.randomUUID();
    setBatch(undefined);
  }

  function toggle(id: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
    invalidate();
  }

  function addSequence(id: string) {
    setSequence((current) => current.includes(id) ? current : [...current, id]);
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

  async function addPack(packId: string) {
    try {
      const response = await command(root, `/v2/media/packs/${encodeURIComponent(packId)}/videos`, 'GET');
      const decoded = decodePackVideos(response);
      setExtraVideos((current) => {
        const next = new Map(current);
        decoded.items.forEach((item) => next.set(item.asset.assetId, item.asset));
        return next;
      });
      setSequence((current) => [...current, ...decoded.items.map((item) => item.asset.assetId).filter((id) => !current.includes(id))]);
      invalidate();
      notify.success('已加入素材包', '重复视频已按资产 ID 去重');
    } catch (error) {
      notify.failure('素材包读取失败', errorText(error));
    }
  }

  function onPointerDown(event: React.PointerEvent<HTMLDivElement>) {
    if (event.pointerType !== 'mouse' || event.button !== 0) return;
    drag.current = {
      pointerId: event.pointerId, startX: event.clientX, startY: event.clientY,
      base: new Set(selected), active: false,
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
        next.add(card.dataset.image!);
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
      setBatch(decodeBatch(created));
      notify.success('生成计划已保存', '素材已冻结，确认派发后才会启动计费。');
    } catch (error) {
      notify.failure('保存生成计划失败', errorText(error));
    } finally {
      closePending();
      saving.current = false;
      setBusy(false);
    }
  }

  const rows = images.data?.items.filter((item) => !query
    || `${item.filename} ${item.tags.join(' ')}`.toLowerCase().includes(query.trim().toLowerCase())) ?? [];
  const videoById = new Map([...(videos.data?.items ?? []), ...extraVideos.values()].map((item) => [item.assetId, item]));
  const workflow = workflows.data?.items.find((item) => item.key === 'motion-sol16@1');
  const aigate = providers.data?.items.find((item) => item.provider === 'aigate' && item.enabled);
  const imageTotal = Number(images.data?.total ?? 0);
  const filteredVideos = (videos.data?.items ?? []).filter((item) => !videoQuery.trim()
    || `${item.filename} ${item.tags.join(' ')}`.toLowerCase().includes(videoQuery.trim().toLowerCase()));
  const videoPageCount = Math.max(1, Math.ceil(filteredVideos.length / VIDEO_PAGE_SIZE));
  const currentVideoPage = Math.min(videoPage, videoPageCount - 1);
  const pageVideos = filteredVideos.slice(
    currentVideoPage * VIDEO_PAGE_SIZE,
    (currentVideoPage + 1) * VIDEO_PAGE_SIZE,
  );

  return <div className="ov-create-grid">
    <ReadToast loading={images.loading} title="正在读取公共图片素材" />
    <ReadToast title="图片素材读取失败" error={images.error} retry={images.retry} blocked={images.blocked} />
    <ReadToast loading={videos.loading} title="正在读取公共视频素材" />
    <ReadToast title="视频素材读取失败" error={videos.error} retry={videos.retry} blocked={videos.blocked} />
    <ReadToast title="素材包读取失败" error={packs.error} retry={packs.retry} blocked={packs.blocked} />
    <ReadToast title="工作流读取失败" error={workflows.error} retry={workflows.retry} blocked={workflows.blocked} />
    <ReadToast loading={providers.loading} title="正在读取智算云扉配置" />
    <ReadToast title="供应商配置读取失败" error={providers.error} retry={providers.retry} blocked={providers.blocked} />

    <div className="ov-stack">
      <section className="ov-card" aria-labelledby="ov-images-title">
        <div className="ov-card-header">
          <h2 id="ov-images-title">01 选择服装图片 <Chip size="sm">已选 {selected.size} 张</Chip></h2>
          <div className="ov-selection-tools">
            <Button size="sm" variant="secondary" onPress={() => {
              setSelected((current) => new Set([...current, ...rows.map((item) => item.assetId)]));
              invalidate();
            }}>全选当前页</Button>
            <Button size="sm" variant="ghost" isDisabled={!selected.size} onPress={() => { setSelected(new Set()); invalidate(); }}>清空全部</Button>
          </div>
        </div>
        <p className="ov-muted ov-small">点击单张切换；按住鼠标左键拖过图片，可连续追加选中。翻页后保留已选图片。</p>
        <TextField value={query} onChange={setQuery}>
          <Label>筛选当前页</Label><Input placeholder="名称或标签" />
        </TextField>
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
            <span className="ov-asset-meta"><span className="ov-asset-name">{asset.filename}</span><span className="ov-asset-sub">公共图片 · 就绪</span></span>
          </label>)}
        </div>
        {images.data && !rows.length && <p className="ov-muted">当前页没有匹配图片。</p>}
        <div className="ov-pagination">
          <span>共 {imageTotal} 张 · 第 {Math.floor(imageOffset / PAGE_SIZE) + 1} 页</span>
          <Button size="sm" variant="ghost" isDisabled={!imageOffset || images.loading}
            onPress={() => setImageOffset((value) => Math.max(0, value - PAGE_SIZE))}>上一页</Button>
          <Button size="sm" variant="ghost" isDisabled={imageOffset + PAGE_SIZE >= imageTotal || images.loading}
            onPress={() => setImageOffset((value) => value + PAGE_SIZE)}>下一页</Button>
        </div>
      </section>

      <section className="ov-card" aria-labelledby="ov-videos-title">
        <div className="ov-card-header"><h2 id="ov-videos-title">02 选择参考视频</h2></div>
        {packs.data?.items.map((pack) => <div className="ov-pack-row" key={pack.packId}>
          <span><strong>{pack.name}</strong><small>{pack.videoCount} 段视频</small></span>
          <Button size="sm" variant="secondary" onPress={() => void addPack(pack.packId)}>整包加入</Button>
        </div>)}
        <h3>本批视频序列 <small className="ov-muted">顺序仅保存到当前批次</small></h3>
        <ol className="ov-sequence" aria-label="本批视频序列">
          {sequence.map((id, index) => <li className="ov-sequence-item" key={id}>
            <span>{String(index + 1).padStart(2, '0')}</span>
            <div><strong>{videoById.get(id)?.filename ?? `视频资产 ${id}`}</strong><small>参考视频</small></div>
            <div className="ov-icon-actions">
              <Button size="sm" variant="ghost" isDisabled={index === 0} onPress={() => moveVideo(index, -1)}>上移</Button>
              <Button size="sm" variant="ghost" isDisabled={index === sequence.length - 1} onPress={() => moveVideo(index, 1)}>下移</Button>
              <Button size="sm" variant="ghost" onPress={() => { setSequence((current) => current.filter((item) => item !== id)); invalidate(); }}>移除</Button>
            </div>
          </li>)}
        </ol>
        <TextField value={videoQuery} onChange={(value) => { setVideoQuery(value); setVideoPage(0); }}>
          <Label>筛选参考视频</Label><Input placeholder="搜索全部候选名称或标签" />
        </TextField>
        <ul className="ov-reference-grid" aria-label="参考视频候选">
          {pageVideos.map((asset) => <li key={asset.assetId}><Button size="sm" variant="secondary"
            aria-pressed={sequence.includes(asset.assetId)} isDisabled={sequence.includes(asset.assetId)}
            onPress={() => addSequence(asset.assetId)}>{sequence.includes(asset.assetId) ? '已加入 ' : '加入 '}{asset.filename}</Button></li>)}
        </ul>
        {videos.data && !filteredVideos.length && <p className="ov-muted">没有匹配参考视频。</p>}
        <div className="ov-pagination">
          <span>共 {filteredVideos.length} 段 · 第 {currentVideoPage + 1} / {videoPageCount} 页</span>
          <Button size="sm" variant="ghost" isDisabled={currentVideoPage === 0}
            onPress={() => setVideoPage(currentVideoPage - 1)}>上一页参考视频</Button>
          <Button size="sm" variant="ghost" isDisabled={currentVideoPage + 1 >= videoPageCount}
            onPress={() => setVideoPage(currentVideoPage + 1)}>下一页参考视频</Button>
        </div>
      </section>
    </div>

    <aside className="ov-card ov-summary">
      <h2>03 生成与质检计划</h2>
      <div className="ov-summary-total"><strong>{batch?.total ?? '—'}</strong><span>保存后由服务端返回任务数</span></div>
      <p className="ov-muted">{selected.size} 张服装图 · {sequence.length} 段参考视频</p>
      <dl className="ov-summary-list">
        <div><dt>供应商</dt><dd>{aigate ? `智算云扉 · ${aigate.id}` : providers.data ? '未配置智算云扉' : '读取中…'}</dd></div>
        <div><dt>工作流</dt><dd>{workflow?.key ?? (workflows.data ? 'motion-sol16@1 未注册' : '读取中…')}</dd></div>
        <div><dt>下游流程</dt><dd>边缘机器质检 → Google Drive</dd></div>
        <div><dt>计划状态</dt><dd>{batch?.status ?? '尚未保存'}</dd></div>
      </dl>
      {workflow && <div className="ov-specs">{Object.entries(workflow.outputSpec).map(([key, value]) =>
        <Chip size="sm" key={key}>{key}: {typeof value === 'object' ? JSON.stringify(value) : String(value)}</Chip>)}</div>}
      <Button className="ov-full" isDisabled={!canWrite || !aigate || providers.loading || Boolean(providers.error) || busy || !selected.size || !sequence.length}
        isPending={busy} onPress={() => void save()}>保存生成计划 →</Button>
      {providers.data && !aigate && <p className="ov-danger" role="status">未配置智算云扉，无法保存生成计划</p>}
      {!canWrite && <p role="status">当前为只读权限。</p>}
      <p className="ov-summary-note">保存只冻结素材与计划，不启动计费。</p>
    </aside>

    {batch && <DispatchDialog batch={batch} root={root} canWrite={canWrite} onClose={() => setBatch(undefined)}
      onStarted={() => {
        setBatch(undefined);
        requestId.current = crypto.randomUUID();
        notify.success('批次已启动');
        window.location.hash = 'generation';
      }} />}
  </div>;
}
