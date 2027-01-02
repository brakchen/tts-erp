import { Button, Chip, Input, Label, TextField } from '@heroui/react';
import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from 'react';
import { useOperationToast } from '../../shared/operation-toast';
import { ReadToast } from '../../shared/read-toast';
import { decodeMediaPackFeed, decodePackVideos, type Asset, type MediaPack } from '../media-assets/contracts';
import { command, errorText, useRead } from './requests';
import VideoPoster from './VideoPoster';

const FOLDER_PAGE_SIZE = 12;

interface ReferenceVideosProps {
  root: string;
  videos: Asset[];
  videosLoading: boolean;
  videosError?: string;
  videosBlocked?: boolean;
  videosRetry: () => void;
  videosTotal: number;
  imageCount: number;
  knownAssets: Map<string, Asset>;
  sequence: string[];
  onAddVideos: (assets: Asset[]) => void;
  onAddFolderVideos: (assets: Asset[]) => void;
  onClearVideos: () => void;
  onRemoveVideo: (id: string) => void;
  onMoveVideo: (index: number, delta: number) => void;
  onBack: () => void;
  onNext: () => void;
}

type OpenFolder = { kind: 'all' } | { kind: 'pack'; pack: MediaPack };

type ConfirmState =
  | { kind: 'add-folder'; name: string; assets: Asset[] }
  | { kind: 'clear' };

function uniqueAssets(assets: Asset[]): Asset[] {
  const seen = new Set<string>();
  return assets.filter((asset) => {
    if (seen.has(asset.assetId)) return false;
    seen.add(asset.assetId);
    return true;
  });
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const selector = 'input, textarea, select, [contenteditable=""], [contenteditable="true"], [contenteditable="plaintext-only"]';
  return Boolean(target.closest(selector));
}

function usePackFeed(root: string) {
  const [items, setItems] = useState<MediaPack[]>([]);
  const [cursor, setCursor] = useState('');
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string>();
  const generation = useRef(0);

  useEffect(() => {
    const current = ++generation.current;
    setLoading(true);
    setError(undefined);
    const query = cursor
      ? `?limit=${FOLDER_PAGE_SIZE}&cursor=${encodeURIComponent(cursor)}`
      : `?limit=${FOLDER_PAGE_SIZE}`;
    void command<unknown>(root, `/v2/media/packs${query}`, 'GET')
      .then((value) => {
        if (current !== generation.current) return;
        const feed = decodeMediaPackFeed(value);
        setItems((previous) => {
          const base = cursor ? previous : [];
          const seen = new Set(base.map((item) => item.packId));
          return [...base, ...feed.items.filter((item) => !seen.has(item.packId))];
        });
        setNextCursor(feed.nextCursor);
        setLoaded(true);
        setLoading(false);
      })
      .catch((failure: unknown) => {
        if (current !== generation.current) return;
        setError(errorText(failure));
        setLoading(false);
      });
  }, [root, cursor, attempt]);

  function loadMore() {
    if (!nextCursor || nextCursor === cursor || loading) return;
    setCursor(nextCursor);
  }

  return {
    items,
    loading: loading && !loaded,
    extending: loading && loaded,
    error,
    hasMore: Boolean(nextCursor),
    retry: () => setAttempt((value) => value + 1),
    loadMore,
  };
}

interface FolderCardProps {
  name: string;
  summary: string;
  assets: Asset[];
  loading: boolean;
  error?: string;
  blocked?: boolean;
  onRetry: () => void;
  sequence: string[];
  onAddAll: (assets: Asset[]) => void;
  onPlay: (asset: Asset) => void;
  onEnter: () => void;
}

function FolderCard({ name, summary, assets, loading, error, blocked, onRetry, sequence, onAddAll, onPlay, onEnter }: FolderCardProps) {
  const [index, setIndex] = useState(0);
  const total = assets.length;
  const currentIndex = total ? Math.min(index, total - 1) : 0;
  const folderDisabled = !loading && total === 0;
  useEffect(() => {
    if (total && index >= total) setIndex(total - 1);
  }, [total, index]);
  const current = total ? assets[currentIndex] : undefined;
  function step(delta: number) {
    if (total < 2) return;
    setIndex((value) => ((Math.min(value, total - 1) + delta + total) % total));
  }
  function onKeyDown(event: ReactKeyboardEvent<HTMLElement>) {
    if (event.defaultPrevented) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    if (isEditableTarget(event.target)) return;
    if (total < 2) return;
    event.preventDefault();
    step(event.key === 'ArrowLeft' ? -1 : 1);
  }
  return <article className="ov-folder-card" aria-label={`文件夹 ${name}`} onKeyDown={onKeyDown}>
    <ReadToast loading={loading} title={`正在读取文件夹 ${name}`} />
    <ReadToast title={`文件夹 ${name} 读取失败`} error={error} retry={onRetry} blocked={blocked} />
    <header className="ov-folder-head">
      <button type="button" className="ov-folder-name" onClick={onEnter} disabled={folderDisabled}>{name}</button>
      <span className="ov-folder-count">{summary}</span>
    </header>
    {current ? <>
      <div className="ov-folder-carousel" tabIndex={0}>
        <Button size="sm" variant="ghost" className="ov-carousel-arrow" aria-label={`${name} 上一个视频`}
          isDisabled={total < 2} onPress={() => step(-1)}>‹</Button>
        <button type="button" className="ov-video-thumb" aria-label={`放大播放 ${current.filename}`}
          onClick={() => onPlay(current)}>
          <VideoPoster url={current.url} filename={current.filename} />
          <span className="ov-video-play-mark" aria-hidden="true">▶</span>
        </button>
        <Button size="sm" variant="ghost" className="ov-carousel-arrow" aria-label={`${name} 下一个视频`}
          isDisabled={total < 2} onPress={() => step(1)}>›</Button>
      </div>
      <p className="ov-folder-current">
        <strong>{current.filename}</strong>
        <small>{currentIndex + 1} / {total}{sequence.includes(current.assetId) ? ' · 已选入本批' : ''}</small>
      </p>
    </> : loading || error ? null : <p className="ov-folder-empty">这个文件夹还没有视频。</p>}
    <footer className="ov-folder-actions">
      <Button size="sm" variant="secondary" isDisabled={folderDisabled} onPress={onEnter}>进入文件夹</Button>
      <Button size="sm" variant="secondary" isDisabled={!assets.length} onPress={() => onAddAll(assets)}>整包加入</Button>
    </footer>
  </article>;
}

function PackFolderCard({ root, pack, sequence, onAddAll, onPlay, onEnter }: {
  root: string;
  pack: MediaPack;
  sequence: string[];
  onAddAll: (assets: Asset[]) => void;
  onPlay: (asset: Asset) => void;
  onEnter: () => void;
}) {
  const read = useRead(root, `/v2/media/packs/${encodeURIComponent(pack.packId)}/videos`, 0, decodePackVideos, 0);
  const assets = read.data?.items.map((item) => item.asset) ?? [];
  return <FolderCard name={pack.name} summary={read.data ? `${assets.length} 段视频` : `${pack.videoCount} 段视频`}
    assets={assets} loading={read.loading} error={read.error} blocked={read.blocked} onRetry={read.retry}
    sequence={sequence} onAddAll={onAddAll} onPlay={onPlay} onEnter={onEnter} />;
}

interface FolderDetailProps {
  title: string;
  summary: string;
  assets: Asset[];
  allAssets: Asset[];
  loading: boolean;
  error?: string;
  blocked?: boolean;
  hideEmpty?: boolean;
  onRetry: () => void;
  sequence: string[];
  onToggleAsset: (asset: Asset) => void;
  onAddAll: (assets: Asset[]) => void;
  onPlay: (asset: Asset) => void;
  onBack: () => void;
  children?: ReactNode;
}

function FolderDetail({ title, summary, assets, allAssets, loading, error, blocked, hideEmpty, onRetry, sequence, onToggleAsset, onAddAll, onPlay, onBack, children }: FolderDetailProps) {
  const [index, setIndex] = useState(0);
  const strip = useRef<HTMLUListElement>(null);
  const total = assets.length;
  const currentIndex = total ? Math.min(index, total - 1) : 0;
  useEffect(() => {
    if (total && index >= total) setIndex(total - 1);
  }, [total, index]);
  useEffect(() => {
    const node = strip.current?.querySelector<HTMLElement>(`[data-video-index="${currentIndex}"]`);
    if (node && typeof node.scrollIntoView === 'function') node.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [currentIndex]);
  const current = total ? assets[currentIndex] : undefined;
  function step(delta: number) {
    if (total < 2) return;
    setIndex((value) => ((Math.min(value, total - 1) + delta + total) % total));
  }
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented) return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      if (isEditableTarget(event.target)) return;
      if (document.querySelector('dialog[open]')) return;
      if (total < 2) return;
      event.preventDefault();
      step(event.key === 'ArrowLeft' ? -1 : 1);
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [total]);
  return <div className="ov-folder-view">
    <ReadToast loading={loading} title={`正在读取 ${title}`} />
    <ReadToast title={`${title} 读取失败`} error={error} retry={onRetry} blocked={blocked} />
    <div className="ov-card-header">
      <div className="ov-folder-title">
        <Button size="sm" variant="ghost" onPress={onBack}>← 返回文件夹列表</Button>
        <h3>{title} <small className="ov-muted">{summary}</small></h3>
      </div>
      <Button size="sm" variant="secondary" isDisabled={!allAssets.length} onPress={() => onAddAll(allAssets)}>整包加入</Button>
    </div>
    {children}
    {current ? <>
      <div className="ov-carousel-large">
        <Button variant="secondary" className="ov-carousel-arrow" aria-label="上一个视频" isDisabled={total < 2} onPress={() => step(-1)}>‹</Button>
        <button type="button" className="ov-video-stage" aria-label={`放大播放 ${current.filename}`} onClick={() => onPlay(current)}>
          <VideoPoster url={current.url} filename={current.filename} />
          <span className="ov-video-play-mark" aria-hidden="true">▶</span>
        </button>
        <Button variant="secondary" className="ov-carousel-arrow" aria-label="下一个视频" isDisabled={total < 2} onPress={() => step(1)}>›</Button>
      </div>
      <p className="ov-carousel-caption">
        <strong>{current.filename}</strong>
        <span className="ov-muted">第 {currentIndex + 1} / {total} 段</span>
        <label className="ov-video-select">
          <input type="checkbox" checked={sequence.includes(current.assetId)} onChange={() => onToggleAsset(current)} />
          {sequence.includes(current.assetId) ? '已选入本批视频' : '选入本批视频'}
        </label>
      </p>
      <ul className="ov-thumb-strip" aria-label="文件夹内视频缩略图" ref={strip}>
        {assets.map((asset, itemIndex) => <li key={asset.assetId} data-video-index={itemIndex}
          className={itemIndex === currentIndex ? 'is-current' : undefined}>
          <button type="button" className={`ov-video-thumb ${itemIndex === currentIndex ? 'is-current' : ''}`}
            aria-label={`切换到 ${asset.filename}`} aria-current={itemIndex === currentIndex ? 'true' : undefined}
            onClick={() => setIndex(itemIndex)}>
            <VideoPoster url={asset.url} filename={asset.filename} />
            {sequence.includes(asset.assetId) && <span className="ov-thumb-selected" aria-hidden="true">✓</span>}
          </button>
          <label className="ov-thumb-check" title={asset.filename}>
            <input type="checkbox" aria-label={`选择 ${asset.filename}`} checked={sequence.includes(asset.assetId)}
              onChange={() => onToggleAsset(asset)} />
            <span title={asset.filename}>{asset.filename}</span>
          </label>
        </li>)}
      </ul>
    </> : loading || error || hideEmpty ? null : <p className="ov-folder-empty">这个文件夹还没有视频。</p>}
  </div>;
}

function AllFolderView({ videos, videosLoading, videosError, videosBlocked, videosRetry, videosTotal, ...shared }: {
  videos: Asset[];
  videosLoading: boolean;
  videosError?: string;
  videosBlocked?: boolean;
  videosRetry: () => void;
  videosTotal: number;
  sequence: string[];
  onToggleAsset: (asset: Asset) => void;
  onAddAll: (assets: Asset[]) => void;
  onPlay: (asset: Asset) => void;
  onBack: () => void;
}) {
  const [draft, setDraft] = useState('');
  const [applied, setApplied] = useState('');
  const keyword = applied.trim().toLowerCase();
  const filtered = videos.filter((item) => !keyword
    || `${item.filename} ${item.tags.join(' ')}`.toLowerCase().includes(keyword));
  const truncated = !videosLoading && videos.length > 0 && videosTotal > videos.length;
  const summary = !keyword && truncated
    ? `${filtered.length} 段视频 · 仅显示前 ${videos.length} 段`
    : `${filtered.length} 段视频`;
  return <FolderDetail {...shared} title="全部参考视频" summary={summary}
    assets={filtered} allAssets={videos} loading={videosLoading} error={videosError} blocked={videosBlocked}
    onRetry={videosRetry} hideEmpty={Boolean(applied && !filtered.length)}>
    <div className="ov-filter-bar">
      <TextField value={draft} onChange={setDraft}>
        <Label>搜索参考视频</Label><Input placeholder="名称或标签" />
      </TextField>
      <Button size="sm" variant="secondary" onPress={() => setApplied(draft)}>查询</Button>
      {applied && <Button size="sm" variant="ghost" onPress={() => { setDraft(''); setApplied(''); }}>清除搜索</Button>}
    </div>
    {truncated && <p className="ov-muted ov-small">公共视频共 {videosTotal} 段，仅显示前 {videos.length} 段；搜索和整包加入只作用于这 {videos.length} 段。</p>}
    {applied && !filtered.length && <p className="ov-muted">没有匹配「{applied}」的参考视频。</p>}
  </FolderDetail>;
}

function PackFolderView({ root, pack, ...shared }: {
  root: string;
  pack: MediaPack;
  sequence: string[];
  onToggleAsset: (asset: Asset) => void;
  onAddAll: (assets: Asset[]) => void;
  onPlay: (asset: Asset) => void;
  onBack: () => void;
}) {
  const read = useRead(root, `/v2/media/packs/${encodeURIComponent(pack.packId)}/videos`, 0, decodePackVideos, 0);
  const assets = read.data?.items.map((item) => item.asset) ?? [];
  const [draft, setDraft] = useState('');
  const [applied, setApplied] = useState('');
  const keyword = applied.trim().toLowerCase();
  const filtered = assets.filter((item) => !keyword
    || `${item.filename} ${item.tags.join(' ')}`.toLowerCase().includes(keyword));
  const summary = read.data ? `${filtered.length} 段视频` : `${pack.videoCount} 段视频`;
  return <FolderDetail {...shared} title={pack.name} summary={summary}
    assets={filtered} allAssets={assets} loading={read.loading} error={read.error} blocked={read.blocked}
    onRetry={read.retry} hideEmpty={Boolean(applied && !filtered.length)}>
    <div className="ov-filter-bar">
      <TextField value={draft} onChange={setDraft}>
        <Label>搜索参考视频</Label><Input placeholder="名称或标签" />
      </TextField>
      <Button size="sm" variant="secondary" onPress={() => setApplied(draft)}>查询</Button>
      {applied && <Button size="sm" variant="ghost" onPress={() => { setDraft(''); setApplied(''); }}>清除搜索</Button>}
    </div>
    {applied && !filtered.length && <p className="ov-muted">没有匹配「{applied}」的参考视频。</p>}
  </FolderDetail>;
}

function VideoDialog({ asset, selected, onToggle, onClose }: {
  asset: Asset;
  selected: boolean;
  onToggle: () => void;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    if (!element.open) {
      if (typeof element.showModal === 'function') element.showModal();
      else element.setAttribute('open', '');
    }
    return () => {
      if (element.open) {
        if (typeof element.close === 'function') element.close();
        else element.removeAttribute('open');
      }
    };
  }, []);
  return <dialog ref={dialog} className="ov-native-dialog ov-video-dialog" aria-labelledby="ov-video-dialog-title"
    onCancel={(event) => { event.preventDefault(); onClose(); }}>
    <div className="ov-dialog-head">
      <h1 id="ov-video-dialog-title">{asset.filename}</h1>
      <Button variant="ghost" onPress={onClose}>关闭</Button>
    </div>
    {asset.url
      ? <video key={asset.url} className="ov-video-player" controls autoPlay playsInline src={asset.url}
          aria-label={`播放 ${asset.filename}`} />
      : <p className="ov-muted">该视频暂无可播放地址。</p>}
    <div className="ov-dialog-footer">
      <Button variant="secondary" onPress={onToggle}>{selected ? '移出本批视频' : '加入本批视频'}</Button>
      <Button onPress={onClose}>完成</Button>
    </div>
  </dialog>;
}

function ConfirmDialog({ title, confirmLabel, onCancel, onConfirm, children }: {
  title: string;
  confirmLabel: string;
  onCancel: () => void;
  onConfirm: () => void;
  children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    if (!element.open) {
      if (typeof element.showModal === 'function') element.showModal();
      else element.setAttribute('open', '');
    }
    return () => {
      if (element.open) {
        if (typeof element.close === 'function') element.close();
        else element.removeAttribute('open');
      }
    };
  }, []);
  return <dialog ref={dialog} className="ov-native-dialog ov-confirm-dialog" aria-labelledby="ov-confirm-dialog-title"
    onCancel={(event) => { event.preventDefault(); onCancel(); }}>
    <h1 id="ov-confirm-dialog-title">{title}</h1>
    {children}
    <div className="ov-dialog-footer">
      <Button variant="secondary" onPress={onCancel}>取消</Button>
      <Button onPress={onConfirm}>{confirmLabel}</Button>
    </div>
  </dialog>;
}

function FolderAddConfirm({ name, assets, sequence, imageCount, onCancel, onConfirm }: {
  name: string;
  assets: Asset[];
  sequence: string[];
  imageCount: number;
  onCancel: () => void;
  onConfirm: (assets: Asset[]) => void;
}) {
  const unique = uniqueAssets(assets);
  const selected = new Set(sequence);
  const existing = unique.filter((asset) => selected.has(asset.assetId)).length;
  const total = unique.length;
  return <ConfirmDialog title={`整包加入「${name}」？`} confirmLabel="确认加入"
    onCancel={onCancel} onConfirm={() => onConfirm(unique)}>
    <p>{imageCount > 0
      ? `将加入 ${total} 段（其中 ${existing} 段已在本批）· 按 ${imageCount} 张图将生成 ${imageCount * total} 个任务`
      : `将加入 ${total} 段（其中 ${existing} 段已在本批）· 当前未选择服装图`}</p>
    <p>确认后会移除该文件夹已在本批的视频，再按文件夹内顺序追加到本批序列末尾。</p>
  </ConfirmDialog>;
}

export default function ReferenceVideos({ root, videos, videosLoading, videosError, videosBlocked, videosRetry, videosTotal,
  imageCount, knownAssets, sequence, onAddVideos, onAddFolderVideos, onClearVideos, onRemoveVideo, onMoveVideo,
  onBack, onNext }: ReferenceVideosProps) {
  const notify = useOperationToast();
  const packFeed = usePackFeed(root);
  const [openFolder, setOpenFolder] = useState<OpenFolder | null>(null);
  const [playing, setPlaying] = useState<Asset>();
  const [confirm, setConfirm] = useState<ConfirmState | null>(null);
  const videoById = new Map<string, Asset>();
  knownAssets.forEach((asset) => { if (asset.kind === 'video') videoById.set(asset.assetId, asset); });
  videos.forEach((asset) => videoById.set(asset.assetId, asset));
  const openPack = openFolder?.kind === 'pack' ? openFolder.pack : null;
  const openPackName = openPack?.name ?? '';
  const videosTruncated = !videosLoading && videos.length > 0 && videosTotal > videos.length;
  const allVideosSummary = videosTruncated
    ? `${videosTotal} 段视频 · 仅显示前 ${videos.length} 段`
    : `${videosTotal} 段视频`;

  function openFolderConfirm(name: string, assets: Asset[]) {
    if (!assets.length) return;
    setConfirm({ kind: 'add-folder', name, assets });
  }

  function toggleAsset(asset: Asset) {
    if (sequence.includes(asset.assetId)) onRemoveVideo(asset.assetId);
    else onAddVideos([asset]);
  }

  function confirmFolderAdd(name: string, assets: Asset[]) {
    onAddFolderVideos(assets);
    notify.success(`已整包加入「${name}」`, imageCount > 0
      ? `共 ${assets.length} 段 · 按 ${imageCount} 张图将生成 ${imageCount * assets.length} 个任务`
      : `共 ${assets.length} 段`);
    setConfirm(null);
  }

  function confirmClear() {
    onClearVideos();
    setConfirm(null);
  }

  return <section className="ov-card ov-stage" aria-labelledby="ov-videos-title">
    <ReadToast loading={videosLoading} title="正在读取公共视频素材" />
    <ReadToast title="视频素材读取失败" error={videosError} retry={videosRetry} blocked={videosBlocked} />
    <div className="ov-card-header">
      <h2 id="ov-videos-title">选择参考视频 <Chip size="sm">已选 {sequence.length} 段</Chip></h2>
      {!openFolder && <span className="ov-muted ov-small">点击文件夹进入，或用卡片左右箭头切换预览（键盘 ← → 也可切换）；点击视频放大播放</span>}
    </div>

    {openFolder?.kind === 'all'
      ? <AllFolderView videos={videos} videosLoading={videosLoading} videosError={videosError}
          videosBlocked={videosBlocked} videosRetry={videosRetry} videosTotal={videosTotal} sequence={sequence}
          onToggleAsset={toggleAsset} onAddAll={(assets) => openFolderConfirm('全部参考视频', assets)}
          onPlay={setPlaying} onBack={() => setOpenFolder(null)} />
      : openPack
        ? <PackFolderView key={openPack.packId} root={root} pack={openPack} sequence={sequence}
            onToggleAsset={toggleAsset} onAddAll={(assets) => openFolderConfirm(openPackName, assets)}
            onPlay={setPlaying} onBack={() => setOpenFolder(null)} />
        : <>
          <ReadToast loading={packFeed.loading} title="正在读取参考视频文件夹" />
          <ReadToast title="参考视频文件夹读取失败" error={packFeed.error} retry={packFeed.retry} />
          <ul className="ov-folder-grid" aria-label="参考视频文件夹">
            <li>
              <FolderCard name="全部参考视频" summary={allVideosSummary} assets={videos}
                loading={videosLoading} error={videosError} blocked={videosBlocked} onRetry={videosRetry}
                sequence={sequence} onAddAll={(assets) => openFolderConfirm('全部参考视频', assets)}
                onPlay={setPlaying} onEnter={() => setOpenFolder({ kind: 'all' })} />
            </li>
            {packFeed.items.map((pack) => <li key={pack.packId}>
              <PackFolderCard root={root} pack={pack} sequence={sequence}
                onAddAll={(assets) => openFolderConfirm(pack.name, assets)}
                onPlay={setPlaying} onEnter={() => setOpenFolder({ kind: 'pack', pack })} />
            </li>)}
          </ul>
          {packFeed.hasMore && <div className="ov-pagination">
            <span>已显示 {packFeed.items.length} 个文件夹</span>
            <Button size="sm" variant="ghost" isDisabled={packFeed.extending} onPress={packFeed.loadMore}>
              {packFeed.extending ? '正在加载…' : '加载更多文件夹'}
            </Button>
          </div>}
        </>}

    <section className="ov-sequence-panel" aria-label="已选参考视频">
      <div className="ov-card-header">
        <h3>本批视频序列 <small className="ov-muted">顺序仅保存到当前批次</small></h3>
        {sequence.length > 0 && <Button size="sm" variant="ghost" onPress={() => setConfirm({ kind: 'clear' })}>清空已选</Button>}
      </div>
      {sequence.length
        ? <ol className="ov-sequence" aria-label="本批视频序列">
          {sequence.map((id, index) => <li className="ov-sequence-item" key={id}>
            <span>{String(index + 1).padStart(2, '0')}</span>
            <div><strong>{videoById.get(id)?.filename ?? `视频资产 ${id}`}</strong><small>参考视频</small></div>
            <div className="ov-icon-actions">
              <Button size="sm" variant="ghost" isDisabled={index === 0} onPress={() => onMoveVideo(index, -1)}>上移</Button>
              <Button size="sm" variant="ghost" isDisabled={index === sequence.length - 1} onPress={() => onMoveVideo(index, 1)}>下移</Button>
              <Button size="sm" variant="ghost" onPress={() => onRemoveVideo(id)}>移除</Button>
            </div>
          </li>)}
        </ol>
        : <p className="ov-muted">还没有选择参考视频。请进入文件夹或点击预览视频后加入本批。</p>}
    </section>

    <div className="ov-step-actions">
      <span className="ov-muted ov-small">{sequence.length ? `已选 ${sequence.length} 段参考视频` : '请至少选择 1 段参考视频'}</span>
      <Button variant="secondary" onPress={onBack}>上一步</Button>
      <Button onPress={onNext} isDisabled={!sequence.length}>下一步：生成视频</Button>
    </div>
    {playing && <VideoDialog asset={playing} selected={sequence.includes(playing.assetId)}
      onToggle={() => toggleAsset(playing)} onClose={() => setPlaying(undefined)} />}
    {confirm?.kind === 'add-folder' && <FolderAddConfirm name={confirm.name} assets={confirm.assets}
      sequence={sequence} imageCount={imageCount} onCancel={() => setConfirm(null)}
      onConfirm={(assets) => confirmFolderAdd(confirm.name, assets)} />}
    {confirm?.kind === 'clear' && <ConfirmDialog title="清空已选参考视频？" confirmLabel="确认清空"
      onCancel={() => setConfirm(null)} onConfirm={confirmClear}>
      <p>将移除本批已选的 {sequence.length} 段参考视频，不会删除公共素材。</p>
    </ConfirmDialog>}
  </section>;
}
