import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Button, Checkbox, Chip, Input, Label, Modal, TextArea, TextField } from '@heroui/react';
import CaptionUpload from '../../shared/CaptionUpload';
import { pushPageEntry } from '../../app/router';
import { ApiError } from '../../shared/api/client';
import type { FrontendBootstrap, PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';
import { NoticeToast } from '../../shared/notice-toast';
import AssetCard from './AssetCard';
import AssetReferences from './AssetReferences';
import ClipSource from './ClipSource';
import { CursorTail, useCursorFeed, type FeedCache } from './CursorFeed';
import MediaSkeleton from './MediaSkeleton';
import OperationConfirmation from './OperationConfirmation';
import PackEditor from './PackEditor';
import { PackCatalog, PackDetail, PackPicker } from './PackViews';
import TagEditor, { withPendingTag } from './TagEditor';
import UploadAsset from './UploadAsset';
import ViewAsset from './ViewAsset';
import {
  assetKinds, decodeAsset, decodeAssetList, displayDimensions, displayDuration, displayUploadedAt,
  type Asset, type MediaPack,
} from './contracts';
import {
  assetSorts, hasAssetFilters, mediaQuery, readMediaState,
  type AssetFilterValues, type AssetSort, type MediaArchiveState, type MediaView, type PackFilterValues,
} from './media-location';
import {
  ActionError, AssetTags, DiscardDialog, MediaAria, MediaSelect, ReadStatus, assetStatus, assetType,
  mediaWrite, useLeaveGuard, useMediaAction, useMediaRead, useRestoreFocus,
} from './media-ui';

const assetTabs = [{ id: 'packs', label: '素材包' }, { id: 'videos', label: '视频' }, { id: 'all', label: '全部素材' }] as const;
const pageTitle: Record<MediaView, string> = { packs: '素材包', videos: '视频', all: '全部素材' };

// Scroll belongs to a page (a tab, or a pack detail inside it), so returning to a
// page restores it and closing a preview never moves what is behind it.
function pageKey(state: MediaArchiveState): string {
  return state.view + '|' + (state.pack ?? '');
}

function scrollPageTo(top: number) {
  const scroller = document.scrollingElement;
  if (!scroller) return;
  // jsdom has no Element.scrollTo; assigning scrollTop is the same instant jump.
  if (typeof scroller.scrollTo === 'function') scroller.scrollTo(0, top);
  else scroller.scrollTop = top;
}

function DeleteAsset({ bootstrap, asset, onDone, onClose }: {
  bootstrap: FrontendBootstrap; asset: Asset; onDone: () => void; onClose: () => void;
}) {
  const root = bootstrap.rootPath;
  const action = useMediaAction();
  const read = useMediaRead(root, '/assets/' + asset.assetId, decodeAsset);
  const usedByPacks = read.data?.usedByPacks;
  const inUse = Boolean(usedByPacks?.length);
  return <OperationConfirmation title={'删除素材「' + asset.filename + '」'}
    description={inUse ? '此素材仍在素材包内。请解除全部引用后再删除。' : '删除后，该素材将从全局素材库移除。'}
    pending={action.pending} error={action.error} confirmDisabled={usedByPacks === undefined || read.loading || inUse}
    onCancel={onClose} onConfirm={async () => {
      try {
        await action.run(async () => {
          await mediaWrite(root, '/assets/' + asset.assetId, 'DELETE', () => undefined);
          onDone();
        }, true);
      } catch (failure) {
        if (failure instanceof ApiError && failure.status === 409) read.retry();
      }
    }}>
    <ReadStatus title="素材引用" loading={read.loading}
      error={read.error ?? (!read.loading && usedByPacks === undefined ? '无法确认当前关联。' : undefined)} onRetry={read.retry} />
    {inUse && !read.loading && <AssetReferences bootstrap={bootstrap} packs={usedByPacks} />}
  </OperationConfirmation>;
}

function EditAsset({ root, asset, onDone, onClose }: {
  root: string; asset: Asset; onDone: () => void; onClose: () => void;
}) {
  const [draft, setDraft] = useState({ filename: asset.filename, description: asset.description ?? '', tags: asset.tags, tagInput: '' });
  const [catalog, setCatalog] = useState<string[]>();
  const [discard, setDiscard] = useState(false);
  const [caption, setCaption] = useState<{ url: string; language: string }>();
  const action = useMediaAction();
  useRestoreFocus();
  const dirty = draft.filename !== asset.filename || draft.description !== (asset.description ?? '')
    || JSON.stringify(draft.tags) !== JSON.stringify(asset.tags) || Boolean(draft.tagInput.trim());
  const canSave = dirty && Boolean(draft.filename.trim()) && (!draft.tagInput.trim() || catalog !== undefined);
  const captionUrl = caption?.url ?? asset.captionUrl;
  useLeaveGuard(dirty || action.pending);
  function close() {
    if (!action.pending) { if (dirty) setDiscard(true); else onClose(); }
  }
  function save(event: FormEvent) {
    event.preventDefault();
    if (!canSave) return;
    const tags = withPendingTag(draft.tags, draft.tagInput, catalog ?? []);
    void action.run(async () => {
      const response = await mediaWrite(root, '/assets/' + asset.assetId, 'PATCH', decodeAsset, {
        ...(draft.filename !== asset.filename && { filename: draft.filename.trim() }),
        ...(draft.description !== (asset.description ?? '') && { description: draft.description.trim() }),
        ...(JSON.stringify(tags) !== JSON.stringify(asset.tags) && { tags }),
      });
      if (response.assetId !== asset.assetId) throw new Error('保存结果不符');
      onDone();
    });
  }
  return <>
    <Modal.Backdrop isOpen isDismissable={false} isKeyboardDismissDisabled={action.pending || discard}
      onOpenChange={(open) => { if (!open) close(); }}>
      <Modal.Container scroll="inside"><Modal.Dialog className="media-dialog">
        <MediaAria />
        <Modal.Header><Modal.Heading>编辑素材</Modal.Heading></Modal.Header>
        <Modal.Body><form className="media-form" onSubmit={save}>
          <TextField value={draft.filename} isDisabled={action.pending}
            onChange={(filename) => setDraft((previous) => ({ ...previous, filename }))}>
            <Label>素材名称</Label><Input maxLength={255} />
          </TextField>
          <TextField value={draft.description} isDisabled={action.pending}
            onChange={(description) => setDraft((previous) => ({ ...previous, description }))}>
            <Label>素材说明</Label><TextArea rows={3} maxLength={2000} />
          </TextField>
          <TagEditor root={root} selected={draft.tags} input={draft.tagInput} onCatalog={setCatalog} disabled={action.pending}
            onChange={(tags) => setDraft((previous) => ({ ...previous, tags }))}
            onInput={(tagInput) => setDraft((previous) => ({ ...previous, tagInput }))} />
          {asset.kind === 'video' && <section className="media-stack" aria-label="字幕">
            <h3 className="font-semibold">字幕</h3>
            <p className="media-muted">{captionUrl ? '已提供字幕' : '未提供字幕'}</p>
            <CaptionUpload root={root} path={'/v2/media/assets/' + asset.assetId + '/caption'} idField="asset_id"
              onComplete={setCaption} />
          </section>}
          <ActionError message={action.error && (action.uncertain ? action.error : '保存未完成。' + action.error)} />
          <div className="media-actions justify-end">
            <Button variant="secondary" isDisabled={action.pending} onPress={close}>取消</Button>
            <Button type="submit" isDisabled={!canSave} isPending={action.pending}>保存资料</Button>
          </div>
        </form></Modal.Body>
      </Modal.Dialog></Modal.Container>
    </Modal.Backdrop>
    <DiscardDialog open={discard} description="本次修改尚未保存，放弃后将清除这些输入。"
      onKeep={() => setDiscard(false)} onDiscard={onClose} />
  </>;
}

export default function MediaAssets({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath;
  const canWrite = bootstrap.roleCapabilities?.readwrite === true;
  const notify = useOperationToast();
  const [location, setLocation] = useState<MediaArchiveState>(() => readMediaState(window.location.search));
  const [filters, setFilters] = useState<AssetFilterValues>(location.assetFilters);
  const [revision, setRevision] = useState(0);
  const [picked, setPicked] = useState<string[]>([]);
  const [packAction, setPackAction] = useState<'create' | 'append'>();
  const [editing, setEditing] = useState<Asset>();
  const [deleting, setDeleting] = useState<Asset>();
  const [upload, setUpload] = useState(false);
  const [uploaded, setUploaded] = useState<{ id: string; filename: string }>();
  const packCache = useRef<FeedCache<MediaPack>>(new Map()).current;
  const scrollByPage = useRef<Record<string, number>>({});
  const previousPage = useRef(pageKey(location));

  useEffect(() => { setFilters(location.assetFilters); }, [location.assetFilters]);
  useEffect(() => { packCache.clear(); }, [revision, packCache]);
  useEffect(() => {
    function popped() {
      const next = readMediaState(window.location.search);
      previousPage.current = pageKey(next);
      setLocation(next);
      scrollPageTo(scrollByPage.current[pageKey(next)] ?? 0);
    }
    window.addEventListener('popstate', popped);
    return () => window.removeEventListener('popstate', popped);
  }, []);
  useEffect(() => {
    const key = pageKey(location);
    if (previousPage.current === key) return;
    previousPage.current = key;
    scrollPageTo(scrollByPage.current[key] ?? 0);
  }, [location]);

  const feedParams = new URLSearchParams();
  if (location.assetFilters.keyword) feedParams.set('keyword', location.assetFilters.keyword);
  const assetKind = location.view === 'videos' ? 'video' : location.view === 'all' ? location.assetFilters.kind : '';
  if (assetKind) feedParams.set('kind', assetKind);
  feedParams.set('sort', location.sort);
  const feedPath = location.view === 'packs' || location.pack ? null : '/assets?' + feedParams.toString();
  const feed = useCursorFeed(root, feedPath, decodeAssetList, revision);
  const assets = feed.data?.items ?? [];
  const selected = location.asset;
  const tab = location.view;
  const assetFiltered = hasAssetFilters(location);
  const pageVideos = location.view === 'packs' ? []
    : assets.filter((asset) => asset.kind === 'video' && asset.status === 'ready').map((asset) => asset.assetId);

  function navigate(next: MediaArchiveState, replace = false) {
    scrollByPage.current[pageKey(location)] = document.scrollingElement?.scrollTop ?? 0;
    const state = window.history.state as { mediaDepth?: unknown } | null;
    const depth = Number.isSafeInteger(state?.mediaDepth) ? state!.mediaDepth as number : 0;
    const url = window.location.pathname + mediaQuery(next) + window.location.hash;
    if (replace) window.history.replaceState({ ...(state ?? {}), mediaDepth: depth }, '', url);
    else pushPageEntry({ mediaDepth: depth + 1 }, url);
    setLocation(next);
  }
  function popTo(next: MediaArchiveState) {
    const state = window.history.state as { mediaDepth?: unknown } | null;
    const depth = Number.isSafeInteger(state?.mediaDepth) ? state!.mediaDepth as number : 0;
    if (depth > 0) {
      setLocation(next);
      window.history.back();
    } else {
      navigate(next, true);
    }
  }
  function closeOverlay() {
    popTo({ ...location, asset: null, pack: null });
  }
  function closeAsset() {
    popTo({ ...location, asset: null });
  }
  function changeTab(next: MediaView) {
    if (next === location.view) return;
    setPicked([]);
    setUploaded(undefined);
    navigate({ ...location, view: next, asset: null, pack: null });
  }
  function openAsset(id: string) {
    if (location.asset === id) return;
    navigate({ ...location, asset: id });
  }
  function openPack(id: string) {
    if (location.pack === id) return;
    navigate({ ...location, pack: id, asset: null });
  }
  function applyAssetFilters(next: AssetFilterValues) {
    if (next.keyword === location.assetFilters.keyword && next.kind === location.assetFilters.kind) return;
    feed.clearCache();
    navigate({ ...location, assetFilters: next });
  }
  function changeSort(value: string) {
    const sort = value as AssetSort;
    if (sort === location.sort) return;
    feed.clearCache();
    navigate({ ...location, sort });
  }
  function applyPackFilters(next: PackFilterValues) {
    if (next.keyword === location.packFilters.keyword && next.category === location.packFilters.category) return;
    packCache.clear();
    navigate({ ...location, packFilters: next });
  }
  function clearAssetFilters() {
    setFilters({ keyword: '', kind: '' });
    applyAssetFilters({ keyword: '', kind: '' });
  }
  function packSaved(id: string) {
    setPackAction(undefined);
    setPicked([]);
    notify.success('素材包已保存');
    setRevision((value) => value + 1);
    openPack(id);
  }

  if (location.pack) return <div className="erp-page media-workspace">
    {/* 保存素材资料后 revision 变化，重挂载以重读包与成员。 */}
    <PackDetail key={location.pack + ':' + revision} bootstrap={bootstrap} id={location.pack} canWrite={canWrite}
      backLabel={pageTitle[location.view] ?? '资产管理'} onPreview={openAsset} onBack={() => {
        closeOverlay();
        setRevision((value) => value + 1);
      }} />
    {location.asset && <ViewAsset key={location.asset} bootstrap={bootstrap} id={location.asset} canWrite={canWrite}
      onClose={closeAsset} onEdit={(asset) => { closeAsset(); setEditing(asset); }} />}
    {canWrite && editing && <EditAsset root={root} asset={editing} onClose={() => setEditing(undefined)}
      onDone={() => { setEditing(undefined); notify.success('素材资料已保存。'); setRevision((value) => value + 1); }} />}
  </div>;

  return <div className="erp-page media-workspace">
    <div className="media-actions" role="group" aria-label="资产类型">{assetTabs.map((item) => <Button key={item.id}
      variant={tab === item.id ? 'primary' : 'secondary'} aria-pressed={tab === item.id} onPress={() => changeTab(item.id)}>{item.label}</Button>)}</div>
    {tab === 'packs' ? <PackCatalog bootstrap={bootstrap} canWrite={canWrite} revision={revision} onOpen={openPack}
      applied={location.packFilters} onApply={applyPackFilters} cache={packCache} /> : <>
    <div className="media-library-toolbar">
      {/* 计数前的空格必须留在 span 外，否则可访问名会读成「视频· 1 个」。 */}
      <h2 className="media-list-heading">
        {pageTitle[tab]}
        {feed.total !== undefined && <>{' '}<span className="text-muted">· {feed.total} 个</span></>}
      </h2>
      <form className="media-filters" onSubmit={(event) => {
        event.preventDefault();
        applyAssetFilters({ keyword: filters.keyword.trim(), kind: tab === 'all' ? filters.kind : '' });
        setUploaded(undefined);
      }}>
        <TextField value={filters.keyword} onChange={(keyword) => setFilters({ ...filters, keyword })}>
          <Label>搜索素材</Label><Input placeholder="名称、说明或标签" maxLength={120} />
        </TextField>
        {tab === 'all' && <MediaSelect label="素材类型" value={filters.kind} options={assetKinds}
          onChange={(kind) => setFilters({ ...filters, kind })} />}
        <Button type="submit" variant="secondary">查询</Button>
      </form>
      <div className="media-sort-field">
        <MediaSelect label="排序" value={location.sort} options={assetSorts} onChange={changeSort} />
      </div>
      {canWrite && <Button aria-haspopup="dialog" onPress={() => setUpload(true)}>上传素材</Button>}
    </div>
    {canWrite && <div className="media-list-toolbar media-status">
      <span role="status">已选 {picked.length} 段视频</span>
      <div className="media-actions">
        <Button variant="secondary" isDisabled={!pageVideos.length}
          onPress={() => setPicked((current) => [...new Set([...current, ...pageVideos])])}>全选本页</Button>
        <Button variant="secondary" isDisabled={!picked.length} onPress={() => setPicked([])}>清空选择</Button>
        <Button variant="secondary" isDisabled={!picked.length} onPress={() => setPackAction('append')}>加入已有包</Button>
        <Button isDisabled={!picked.length} onPress={() => setPackAction('create')}>新建素材包</Button>
      </div>
    </div>}
    <NoticeToast source="media-uploaded" title={uploaded ? `已入库「${uploaded.filename}」。` : ''} tone="success"
      action={uploaded ? { label: '查看刚上传的素材', onPress: () => openAsset(uploaded.id) } : undefined} />
    {feed.loading && !feed.data && <MediaSkeleton label="正在加载素材列表" />}
    <ReadStatus title="素材列表" loading={feed.loading} error={!feed.data ? feed.error : undefined} onRetry={feed.retry} />
    {feed.data && !assets.length && (assetFiltered
      ? <div className="media-box media-empty">
          <p>没有符合条件的素材。</p>
          <Button variant="secondary" onPress={clearAssetFilters}>清除筛选</Button>
        </div>
      : <p className="media-box">素材库还没有文件。</p>)}
    <ul className="media-grid" data-media-grid aria-label="素材列表">
      {assets.map((asset) => {
        const references = asset.usedByPacks ?? [];
        const selectable = canWrite && asset.kind === 'video' && asset.status === 'ready';
        const isPicked = picked.includes(asset.assetId);
        return <li key={asset.assetId} className="min-w-0"><AssetCard asset={asset} root={root} selected={isPicked}
          overlay={selectable ? <Checkbox className="media-linked-check" aria-label={'选择 ' + asset.filename}
            isSelected={isPicked} onChange={(checked) =>
              setPicked((current) => checked ? [...current, asset.assetId] : current.filter((id) => id !== asset.assetId))}>
            <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
          </Checkbox> : undefined}>
        <div className="media-card-title">
          <h3 title={asset.filename}><ClipSource asset={asset} /></h3>
          <Chip size="sm" className="media-kind"><Chip.Label>{assetType(asset)}</Chip.Label></Chip>
        </div>
        <p className="media-card-meta">
          <span>上传 {displayUploadedAt(asset.uploadedAt)}</span>
          <span>时长 {displayDuration(asset.durationSeconds)}</span>
          <span>画面 {displayDimensions(asset)}</span>
          <span>编号 {asset.assetId}</span>
        </p>
        {asset.status !== 'ready' && <span className="text-muted">{assetStatus(asset.status)}</span>}
        <AssetTags tags={asset.tags} />
        {references.length > 0 && <p className="media-muted">被 {references.length} 个素材包引用</p>}
        <div className="media-card-actions">
          <Button variant="ghost" aria-label={'查看 ' + asset.filename} onPress={() => openAsset(asset.assetId)}>查看</Button>
          {canWrite && <>
            <Button variant="ghost" aria-label={'编辑 ' + asset.filename} onPress={() => setEditing(asset)}>编辑</Button>
            <Button variant="ghost" className="text-danger" aria-label={'删除 ' + asset.filename}
              isDisabled={references.length > 0} onPress={() => setDeleting(asset)}>删除</Button>
          </>}
        </div>
      </AssetCard></li>;
      })}
    </ul>
    <CursorTail {...feed} error={feed.data ? feed.error : undefined} paused={Boolean(upload || selected || editing || deleting || packAction)} />
    {selected && <ViewAsset key={selected} bootstrap={bootstrap} id={selected} canWrite={canWrite}
      onClose={closeAsset} onEdit={(asset) => { closeAsset(); setEditing(asset); }} />}
    {canWrite && editing && <EditAsset root={root} asset={editing} onClose={() => setEditing(undefined)}
      onDone={() => { setEditing(undefined); notify.success('素材资料已保存。'); setRevision((value) => value + 1); scrollPageTo(0); }} />}
    {canWrite && deleting && <DeleteAsset bootstrap={bootstrap} asset={deleting} onClose={() => setDeleting(undefined)}
      onDone={() => { setDeleting(undefined); notify.success('素材已从全局库删除。'); setRevision((value) => value + 1); }} />}
    {canWrite && upload && <UploadAsset bootstrap={bootstrap} onClose={() => setUpload(false)}
      onComplete={(id, filename) => { setUpload(false); setUploaded({ id, filename }); setRevision((value) => value + 1); scrollPageTo(0); }} />}
    {packAction === 'create' && <PackEditor root={root} initialAssetIds={picked} onDone={(result) => packSaved(result.packId)}
      onClose={(refresh) => { setPackAction(undefined); if (refresh) setRevision((value) => value + 1); }} />}
    {packAction === 'append' && <PackPicker root={root} assetIds={picked} onDone={(result) => packSaved(result.packId)}
      onClose={() => setPackAction(undefined)} />}
    </>}
  </div>;
}
