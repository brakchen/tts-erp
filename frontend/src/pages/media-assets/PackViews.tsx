import { useEffect, useRef, useState } from 'react';
import { Button, Card, Modal } from '@heroui/react';
import type { FrontendBootstrap } from '../../shared/contracts';
import AssetCard from './AssetCard';
import { CursorTail, useCursorFeed, type FeedCache } from './CursorFeed';
import MediaSkeleton from './MediaSkeleton';
import OperationConfirmation from './OperationConfirmation';
import PackEditor from './PackEditor';
import PackFilters, { type PackFilterValues } from './PackFilters';
import TemplateImport from './TemplateImport';
import { decodeMediaPack, decodeMediaPackFeed, decodePackVideos, type Asset, type MediaPack } from './contracts';
import { useOperationToast } from '../../shared/operation-toast';
import { ActionError, MediaAria, ReadStatus, mediaRequest, mediaWrite, useMediaAction, useMediaRead, useRestoreFocus } from './media-ui';

const templateRule = '只识别“分类 / 模板N”内的直接视频，分类根目录的散落素材会被忽略。';

export function PackPicker({ root, assetIds, onClose, onDone }: {
  root: string;
  assetIds?: string[];
  onClose: () => void;
  onDone: (pack: MediaPack) => void;
}) {
  const [selected, select] = useState<MediaPack>();
  const [filters, setFilters] = useState<PackFilterValues>({ keyword: '', category: '' });
  const [coverage, setCoverage] = useState<Record<string, number>>({});
  const covered = useRef(new Set<string>());
  const action = useMediaAction();
  useRestoreFocus();
  const params = new URLSearchParams();
  if (filters.keyword) params.set('keyword', filters.keyword);
  if (filters.category) params.set('category', filters.category);
  const feed = useCursorFeed(root, '/packs?' + params, decodeMediaPackFeed);
  const items = feed.data?.items ?? [];
  const wanted = assetIds ?? [];
  const wantedKey = wanted.join(',');
  // Candidate packs are read one at a time; a failed read simply leaves the pack unmarked.
  useEffect(() => {
    const candidates = feed.data?.items ?? [];
    if (!wanted.length || !candidates.length) return;
    const wantedSet = new Set(wanted);
    let cancelled = false;
    void (async () => {
      for (const pack of candidates) {
        if (cancelled) return;
        if (covered.current.has(pack.packId)) continue;
        try {
          const list = await mediaRequest(root, '/packs/' + pack.packId + '/videos', decodePackVideos);
          if (cancelled) return;
          covered.current.add(pack.packId);
          const contained = list.items.filter((item) => wantedSet.has(item.asset.assetId)).length;
          setCoverage((previous) => ({ ...previous, [pack.packId]: contained }));
        } catch { /* 未读到成员时不给标记 */ }
      }
    })();
    return () => { cancelled = true; };
    // wantedKey captures the selected asset set.
  }, [root, wantedKey, feed.data]);
  function save() {
    if (!selected) return;
    void action.run(async () => {
      const pack = await mediaWrite(root, '/packs/' + selected.packId + '/videos',
        'POST', decodeMediaPack, { assetIds });
      if (pack.packId !== selected.packId) throw new Error('素材包结果不符');
      onDone(pack);
    });
  }
  return <Modal.Backdrop isOpen isDismissable={false} isKeyboardDismissDisabled={action.pending}
    onOpenChange={(open) => { if (!open && !action.pending) onClose(); }}>
    <Modal.Container scroll="inside"><Modal.Dialog className="media-dialog">
      <MediaAria />
      <Modal.Header><Modal.Heading>加入已有包</Modal.Heading>
        <p>已选 {assetIds?.length} 段视频</p>
      </Modal.Header>
      <Modal.Body className="media-stack">
        <PackFilters root={root} values={filters} onChange={setFilters} />
        <ReadStatus title="公共素材包" loading={feed.loading} error={!feed.data ? feed.error : undefined} onRetry={feed.retry} />
        {feed.loading && !feed.data && <MediaSkeleton label="正在加载公共素材包" count={3} />}
        {feed.data && !items.length && <p>没有可选择的素材包。</p>}
        <ul className="media-pack-options" aria-label="已有素材包" data-feed-scroll>{items.map((pack) => {
          const contained = coverage[pack.packId];
          const mark = contained === undefined || !wanted.length ? ''
            : contained === wanted.length ? '已包含全部所选' : contained > 0 ? `已包含 ${contained} 段` : '';
          return <li key={pack.packId}>
            <Button variant={selected?.packId === pack.packId ? 'primary' : 'secondary'} className="media-pack-choice"
              isDisabled={action.pending} aria-pressed={selected?.packId === pack.packId} onPress={() => select(pack)}>
              <span className="min-w-0 [overflow-wrap:anywhere]">{pack.name}</span>
              <span className="media-pack-choice-meta shrink-0">
                {mark && <span className="media-pack-mark">{mark}</span>}
                <span>{pack.videoCount} 段视频</span>
              </span>
            </Button>
          </li>;
        })}<li><CursorTail {...feed} error={feed.data ? feed.error : undefined} paused={action.pending} /></li></ul>
        <ActionError message={action.error} />
      </Modal.Body>
      <Modal.Footer className="media-pack-footer">
        <div className="media-actions">
          <Button variant="secondary" isDisabled={action.pending} onPress={onClose}>取消</Button>
          <Button isDisabled={!selected || action.pending} isPending={action.pending} onPress={save}>确认加入</Button>
        </div>
      </Modal.Footer>
    </Modal.Dialog></Modal.Container>
  </Modal.Backdrop>;
}

export function PackCatalog({ bootstrap, canWrite, revision, onOpen, applied, onApply, cache }: {
  bootstrap: FrontendBootstrap;
  canWrite: boolean;
  revision: number;
  onOpen: (id: string) => void;
  applied?: PackFilterValues;
  onApply?: (values: PackFilterValues) => void;
  cache?: FeedCache<MediaPack>;
}) {
  const root = bootstrap.rootPath;
  const [changes, setChanges] = useState(0);
  const [mode, setMode] = useState<'create' | 'import'>();
  const [ownFilters, setOwnFilters] = useState<PackFilterValues>({ keyword: '', category: '' });
  const filters = applied ?? ownFilters;
  const params = new URLSearchParams();
  if (filters.keyword) params.set('keyword', filters.keyword);
  if (filters.category) params.set('category', filters.category);
  const feed = useCursorFeed(root, '/packs?' + params, decodeMediaPackFeed, revision + ':' + changes,
    cache ? { cache } : undefined);
  const items = feed.data?.items ?? [];
  const filtered = Boolean(filters.keyword || filters.category);

  function apply(next: PackFilterValues) {
    if (next.keyword === filters.keyword && next.category === filters.category) return;
    if (applied && onApply) onApply(next);
    else { feed.clearCache(); setOwnFilters(next); }
  }

  function saved(pack: MediaPack) {
    setMode(undefined);
    setChanges((current) => current + 1);
    onOpen(pack.packId);
  }

  return <section className="media-stack" aria-label="素材包">
    <div className="media-list-toolbar">
      <h2>素材包 {feed.data && <span className="text-muted">· {feed.data.total} 个</span>}</h2>
      {canWrite && <div className="media-actions">
        <Button variant="secondary" aria-haspopup="dialog" onPress={() => setMode('import')}>导入模板文件夹</Button>
        <Button aria-haspopup="dialog" onPress={() => setMode('create')}>新建素材包</Button>
      </div>}
    </div>
    <p className="media-muted">{templateRule}</p>
    <PackFilters root={root} values={filters} onChange={apply} revision={revision + ':' + changes} />
    <ReadStatus title="素材包" loading={feed.loading} error={!feed.data ? feed.error : undefined} onRetry={feed.retry} />
    {feed.loading && !feed.data && <MediaSkeleton label="正在加载素材包列表" />}
    {feed.data && !items.length && (filtered
      ? <div className="media-box media-empty">
          <p>没有符合条件的素材包。</p>
          <Button variant="secondary" onPress={() => apply({ keyword: '', category: '' })}>清除筛选</Button>
        </div>
      : <p className="media-box">资产库还没有素材包。</p>)}
    <ul className="media-grid" data-media-grid aria-label="素材包列表">
      {items.map((pack) => <li key={pack.packId} className="min-w-0 media-pack-item"
        onClick={(event) => { if ((event.target as HTMLElement).closest('button, a')) return; onOpen(pack.packId); }}>
        <Card className="media-box media-card shadow-none"><Card.Content className="media-card-content">
          <h3 className="font-semibold [overflow-wrap:anywhere]">{pack.name}</h3>
          <p className="text-muted">{pack.videoCount} 段视频</p>
          <div className="media-actions">
            <Button variant="secondary" aria-label={'打开素材包 ' + pack.name} onPress={() => onOpen(pack.packId)}>打开素材包</Button>
          </div>
        </Card.Content></Card>
      </li>)}
    </ul>
    <CursorTail {...feed} error={feed.data ? feed.error : undefined} paused={Boolean(mode)} />
    {mode === 'create' && <PackEditor root={root} onDone={saved} onClose={(refresh) => {
      setMode(undefined);
      if (refresh) setChanges((current) => current + 1);
    }} />}
    {mode === 'import' && <TemplateImport root={root} onClose={(refresh) => {
      setMode(undefined);
      if (refresh) setChanges((current) => current + 1);
    }} />}
  </section>;
}

function MoveToControl({ filename, count, disabled, onMove }: {
  filename: string; count: number; disabled: boolean; onMove: (position: number) => void;
}) {
  const [position, setPosition] = useState('');
  return <form className="media-move-to" onSubmit={(event) => {
    event.preventDefault();
    const target = Number(position);
    if (!Number.isSafeInteger(target)) return;
    onMove(target);
    setPosition('');
  }}>
    <input type="number" inputMode="numeric" min={1} max={count} value={position} disabled={disabled}
      aria-label={'目标位置 ' + filename} placeholder="第 N 位"
      onChange={(event) => setPosition(event.currentTarget.value)} />
    <Button size="sm" type="submit" variant="ghost" isDisabled={disabled || !position}
      aria-label={'移到目标位置 ' + filename}>移到</Button>
  </form>;
}

export function PackDetail({ bootstrap, id, canWrite, backLabel, onBack, onPreview }: {
  bootstrap: FrontendBootstrap;
  id: string;
  canWrite: boolean;
  backLabel: string;
  onBack: () => void;
  onPreview: (assetId: string) => void;
}) {
  const root = bootstrap.rootPath;
  const [revision, setRevision] = useState(0);
  const [ordered, setOrdered] = useState<ReturnType<typeof decodePackVideos>>();
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<Asset>();
  const [dragIndex, setDragIndex] = useState<number>();
  const [dragOver, setDragOver] = useState<number>();
  const notify = useOperationToast();
  const action = useMediaAction();
  const read = useMediaRead(root, '/packs/' + id, decodeMediaPack, revision);
  const pack = read.data;
  const clips = useMediaRead(root, '/packs/' + id + '/videos', decodePackVideos, revision);
  const items = (ordered ?? clips.data)?.items ?? [];

  function changed(message: string) {
    setOrdered(undefined);
    notify.success(message);
    setRevision((current) => current + 1);
  }

  // Both the move buttons and the drag/move-to controls submit the full member order,
  // and keep the server order when the write is rejected.
  function saveOrder(ids: string[]) {
    void action.run(async () => {
      const result = await mediaWrite(root, '/packs/' + id + '/videos/order', 'PUT', decodePackVideos, { assetIds: ids });
      setOrdered(result);
      notify.success('片段顺序已保存。');
    });
  }

  function move(index: number, delta: number) {
    const target = index + delta;
    if (target < 0 || target >= items.length) return;
    const ids = items.map((item) => item.asset.assetId);
    [ids[index], ids[target]] = [ids[target], ids[index]];
    saveOrder(ids);
  }

  function moveTo(from: number, position: number) {
    if (!Number.isSafeInteger(position) || position < 1 || position > items.length) return;
    if (from < 0 || from >= items.length || from === position - 1) return;
    const ids = items.map((item) => item.asset.assetId);
    const [moved] = ids.splice(from, 1);
    ids.splice(position - 1, 0, moved);
    saveOrder(ids);
  }

  return <section className="media-record">
    <header className="media-title">
      <Button variant="ghost" className="media-back self-start" onPress={onBack}>← {backLabel}</Button>
      <div className="media-list-toolbar">
        <div className="min-w-0 [overflow-wrap:anywhere]">
          <p className="text-muted">公共素材包</p>
          <h2>{pack?.name ?? '素材包'}</h2>
          {pack && <p>{pack.videoCount} 段视频</p>}
        </div>
        {canWrite && pack && <Button aria-haspopup="dialog" onPress={() => setAdding(true)}>添加视频</Button>}
      </div>
    </header>
    <ReadStatus title="素材包详情" loading={read.loading} error={read.error} onRetry={read.retry} />
    <ReadStatus title="包内视频" loading={clips.loading} error={!clips.data ? clips.error : undefined} onRetry={clips.retry} />
    <ActionError message={action.error} />
    {clips.loading && !clips.data && <MediaSkeleton label="正在加载包内视频" />}
    {clips.data && !items.length && <p className="media-box">这个素材包里还没有视频。</p>}
    <ul className="media-grid" data-media-grid aria-label="包内视频">
      {items.map(({ position, asset: video }, index) => <li key={video.assetId}
        className={'min-w-0 media-order-item' + (dragIndex === index ? ' media-dragging' : '')}
        data-dragover={dragOver === index ? 'true' : undefined}
        draggable={canWrite && !action.pending}
        onDragStart={(event) => {
          setDragIndex(index);
          event.dataTransfer?.setData('text/plain', String(index));
          if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move';
        }}
        onDragOver={(event) => {
          if (!canWrite || action.pending || dragIndex === undefined) return;
          event.preventDefault();
          setDragOver(index);
        }}
        onDragLeave={() => setDragOver((current) => current === index ? undefined : current)}
        onDrop={(event) => {
          event.preventDefault();
          const raw = dragIndex ?? Number(event.dataTransfer?.getData('text/plain'));
          setDragIndex(undefined);
          setDragOver(undefined);
          if (Number.isSafeInteger(raw) && raw !== index) moveTo(raw, index + 1);
        }}
        onDragEnd={() => { setDragIndex(undefined); setDragOver(undefined); }}>
        <AssetCard root={root} asset={video}>
          <h3 className="font-semibold [overflow-wrap:anywhere]">{String(position).padStart(2, '0')} · {video.filename}</h3>
          <div className="media-card-actions">
            <Button variant="ghost" aria-label={'预览 ' + video.filename} onPress={() => onPreview(video.assetId)}>预览</Button>
            {canWrite && <>
              <Button variant="ghost" isDisabled={action.pending || index === 0} aria-label={'上移 ' + video.filename}
                onPress={() => move(index, -1)}>上移</Button>
              <Button variant="ghost" isDisabled={action.pending || index === items.length - 1} aria-label={'下移 ' + video.filename}
                onPress={() => move(index, 1)}>下移</Button>
              <Button variant="ghost" aria-label={'移出 ' + video.filename}
                onPress={() => { action.clearError(); setRemoving(video); }}>移出</Button>
            </>}
          </div>
          {canWrite && <MoveToControl filename={video.filename} count={items.length} disabled={action.pending}
            onMove={(target) => moveTo(index, target)} />}
        </AssetCard>
      </li>)}
    </ul>
    {adding && pack && <PackEditor root={root} target={pack} onClose={() => setAdding(false)}
      onDone={() => { setAdding(false); changed('已添加视频。'); }} />}
    {removing && <OperationConfirmation title={'移出「' + removing.filename + '」'}
      description="原视频仍保留在公共资产库。" confirmLabel="移出视频"
      pending={action.pending} error={action.error} onCancel={() => setRemoving(undefined)}
      onConfirm={() => action.run(async () => {
        await mediaWrite(root, '/packs/' + id + '/videos/' + removing.assetId, 'DELETE', () => undefined);
        setRemoving(undefined);
        changed('已移出视频。原视频仍在公共资产库。');
      })} />}
  </section>;
}
