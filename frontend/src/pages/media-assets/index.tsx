import { useState, type FormEvent } from 'react';
import { Button, Checkbox, Chip, Input, Label, Modal, TextArea, TextField } from '@heroui/react';
import { ApiError } from '../../shared/api/client';
import type { FrontendBootstrap, PageProps } from '../../shared/contracts';
import { useOperationToast } from '../../shared/operation-toast';
import { NoticeToast } from '../../shared/notice-toast';
import { navigateTo } from '../../app/router';
import AssetCard from './AssetCard';
import AssetReferences from './AssetReferences';
import ClipSource from './ClipSource';
import { CursorTail, useCursorFeed } from './CursorFeed';
import OperationConfirmation from './OperationConfirmation';
import PackEditor from './PackEditor';
import { PackCatalog, PackDetail, PackPicker } from './PackViews';
import TagEditor, { withPendingTag } from './TagEditor';
import UploadAsset from './UploadAsset';
import ViewAsset from './ViewAsset';
import { assetKinds, decodeAsset, decodeAssetList, type Asset } from './contracts';
import {
  ActionError, AssetTags, DiscardDialog, MediaSelect, ReadStatus, assetStatus, assetType,
  mediaWrite, recordLink, useLeaveGuard, useMediaAction, useMediaRead, useRecordSelection,
} from './media-ui';

const emptyFilters = { keyword: '', kind: '' };
const assetTabs = [{ id: 'packs', label: '素材包' }, { id: 'videos', label: '视频' }, { id: 'all', label: '全部素材' }] as const;
type AssetTab = (typeof assetTabs)[number]['id'];

function DeleteAsset({ bootstrap, asset, onDone, onClose }: {
  bootstrap: FrontendBootstrap; asset: Asset; onDone: () => void; onClose: () => void;
}) {
  const root = bootstrap.rootPath;
  const action = useMediaAction();
  const read = useMediaRead(root, '/assets/' + asset.assetId, decodeAsset);
  const references = read.data?.usedBy ?? null;
  const usedByPacks = read.data?.usedByPacks;
  const inUse = Boolean(references?.length || usedByPacks?.length);
  return <OperationConfirmation title={'删除素材「' + asset.filename + '」'}
    description={usedByPacks?.length ? '此视频仍在素材包内。请解除全部引用后再删除。'
      : inUse ? '该素材已添加至数字人档案。请解除关联后再删除。' : '删除后，该素材将从全局素材库移除。'}
    pending={action.pending} error={action.error} confirmDisabled={!references || read.loading || inUse}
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
      error={read.error ?? (!read.loading && !references ? '无法确认当前关联。' : undefined)} onRetry={read.retry} />
    {inUse && !read.loading && <AssetReferences bootstrap={bootstrap} references={references} packs={usedByPacks} />}
  </OperationConfirmation>;
}

function EditAsset({ root, asset, onDone, onClose }: {
  root: string; asset: Asset; onDone: () => void; onClose: () => void;
}) {
  const [draft, setDraft] = useState({ filename: asset.filename, description: asset.description ?? '', tags: asset.tags, tagInput: '' });
  const [catalog, setCatalog] = useState<string[]>();
  const [discard, setDiscard] = useState(false);
  const action = useMediaAction();
  const dirty = draft.filename !== asset.filename || draft.description !== (asset.description ?? '')
    || JSON.stringify(draft.tags) !== JSON.stringify(asset.tags) || Boolean(draft.tagInput.trim());
  const canSave = dirty && Boolean(draft.filename.trim()) && (!draft.tagInput.trim() || catalog !== undefined);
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
  const [filters, setFilters] = useState(emptyFilters);
  const [applied, setApplied] = useState(emptyFilters);
  const [revision, setRevision] = useState(0);
  const [selected, select] = useRecordSelection('asset');
  const [pack, selectPack] = useRecordSelection('pack');
  const [tab, setTab] = useState<AssetTab>(() => {
    const view = new URLSearchParams(window.location.search).get('view');
    return view === 'videos' ? 'videos' : view === 'all' || selected ? 'all' : 'packs';
  });
  const [picked, setPicked] = useState<string[]>([]);
  const [packAction, setPackAction] = useState<'create' | 'append'>();
  const [editing, setEditing] = useState<Asset>();
  const [deleting, setDeleting] = useState<Asset>();
  const [upload, setUpload] = useState(false);
  const [uploaded, setUploaded] = useState<{ id: string; filename: string }>();
  const params = new URLSearchParams();
  if (applied.keyword) params.set('keyword', applied.keyword);
  if (tab === 'videos') params.set('kind', 'video');
  else if (applied.kind) params.set('kind', applied.kind);
  const feed = useCursorFeed(root, tab === 'packs' || pack ? null : '/assets?' + params, decodeAssetList, revision);
  const assets = feed.data?.items ?? [];

  function closeView() {
    const fromHuman = new URLSearchParams(window.location.search).get('fromHuman');
    const link = fromHuman && /^[1-9]\d*$/.test(fromHuman) && recordLink(bootstrap, 'digital-humans', 'human', fromHuman);
    if (link) navigateTo(link);
    else select(null);
  }
  function changeTab(next: AssetTab) {
    const url = new URL(window.location.href);
    if (next === 'packs') url.searchParams.delete('view');
    else url.searchParams.set('view', next);
    window.history.replaceState(window.history.state, '', url);
    setTab(next);
    setPicked([]);
    setUploaded(undefined);
  }
  function packSaved(id: string) {
    setPackAction(undefined);
    setPicked([]);
    notify.success('素材包已保存');
    setRevision((value) => value + 1);
    selectPack(id);
  }
  if (pack) return <div className="erp-page media-workspace"><PackDetail key={pack} bootstrap={bootstrap} id={pack}
    canWrite={canWrite} backLabel={assetTabs.find((item) => item.id === tab)?.label ?? '资产管理'} onBack={() => {
      selectPack(null);
      setRevision((value) => value + 1);
    }} /></div>;

  return <div className="erp-page media-workspace">
    <div className="media-actions" role="group" aria-label="资产类型">{assetTabs.map((item) => <Button key={item.id}
      variant={tab === item.id ? 'primary' : 'secondary'} aria-pressed={tab === item.id} onPress={() => changeTab(item.id)}>{item.label}</Button>)}</div>
    {tab === 'packs' ? <PackCatalog bootstrap={bootstrap} canWrite={canWrite} revision={revision} onOpen={selectPack} /> : <>
    <div className="media-library-toolbar">
      <form className="media-filters" onSubmit={(event) => {
        event.preventDefault();
        setApplied({ keyword: filters.keyword.trim(), kind: filters.kind });
        setRevision((value) => value + 1);
        setUploaded(undefined);
      }}>
        <TextField value={filters.keyword} onChange={(keyword) => setFilters({ ...filters, keyword })}>
          <Label>搜索素材</Label><Input placeholder="名称、说明或标签" maxLength={120} />
        </TextField>
        {tab === 'all' && <MediaSelect label="素材类型" value={filters.kind} options={assetKinds}
          onChange={(kind) => setFilters({ ...filters, kind })} />}
        <Button type="submit" variant="secondary">搜索</Button>
      </form>
      {canWrite && <Button aria-haspopup="dialog" onPress={() => setUpload(true)}>上传素材</Button>}
    </div>
    {tab === 'videos' && canWrite && <div className="media-list-toolbar media-status">
      <span role="status">已选 {picked.length} 段视频</span>
      <div className="media-actions">
        <Button variant="secondary" isDisabled={!picked.length} onPress={() => setPackAction('append')}>加入已有包</Button>
        <Button isDisabled={!picked.length} onPress={() => setPackAction('create')}>新建素材包</Button>
      </div>
    </div>}
    <NoticeToast source="media-uploaded" title={uploaded ? `已入库「${uploaded.filename}」。` : ''} tone="success"
      action={uploaded ? { label: '查看刚上传的素材', onPress: () => select(uploaded.id) } : undefined} />
    <ReadStatus title="素材列表" loading={feed.loading} error={!feed.data ? feed.error : undefined} onRetry={feed.retry} />
    {feed.data && !assets.length && <p className="media-box">没有符合条件的素材。</p>}
    <ul className="media-grid" data-media-grid aria-label="素材列表">
      {assets.map((asset) => <li key={asset.assetId} className="min-w-0"><AssetCard asset={asset} root={root}>
        {tab === 'videos' && canWrite && asset.status === 'ready' && <Checkbox className="media-linked-check"
          aria-label={'选择 ' + asset.filename} isSelected={picked.includes(asset.assetId)} onChange={(checked) =>
            setPicked((current) => checked ? [...current, asset.assetId] : current.filter((id) => id !== asset.assetId))}>
          <Checkbox.Content><Checkbox.Control><Checkbox.Indicator /></Checkbox.Control></Checkbox.Content>
        </Checkbox>}
        <div className="media-card-title">
          <h3 title={asset.filename}><ClipSource asset={asset} /></h3>
          <Chip size="sm" className="media-kind"><Chip.Label>{assetType(asset)}</Chip.Label></Chip>
        </div>
        {asset.status !== 'ready' && <span className="text-muted">{assetStatus(asset.status)}</span>}
        <AssetTags tags={asset.tags} />
        <div className="media-card-actions">
          <Button variant="ghost" aria-label={'查看 ' + asset.filename} onPress={() => select(asset.assetId)}>查看</Button>
          {canWrite && <>
            <Button variant="ghost" aria-label={'编辑 ' + asset.filename} onPress={() => setEditing(asset)}>编辑</Button>
            <Button variant="ghost" className="text-danger" aria-label={'删除 ' + asset.filename} onPress={() => setDeleting(asset)}>删除</Button>
          </>}
        </div>
      </AssetCard></li>)}
    </ul>
    <CursorTail {...feed} paused={Boolean(upload || selected || editing || deleting || packAction)} />
    {selected && <ViewAsset key={selected} bootstrap={bootstrap} id={selected} onClose={closeView} />}
    {canWrite && editing && <EditAsset root={root} asset={editing} onClose={() => setEditing(undefined)}
      onDone={() => { setEditing(undefined); notify.success('素材资料已保存。'); setRevision((value) => value + 1); document.scrollingElement?.scrollTo(0, 0); }} />}
    {canWrite && deleting && <DeleteAsset bootstrap={bootstrap} asset={deleting} onClose={() => setDeleting(undefined)}
      onDone={() => { setDeleting(undefined); notify.success('素材已从全局库删除。'); setRevision((value) => value + 1); }} />}
    {canWrite && upload && <UploadAsset bootstrap={bootstrap} onClose={() => setUpload(false)}
      onComplete={(id, filename) => { setUpload(false); setUploaded({ id, filename }); setRevision((value) => value + 1); document.scrollingElement?.scrollTo(0, 0); }} />}
    {packAction === 'create' && <PackEditor root={root} initialAssetIds={picked} onDone={(result) => packSaved(result.packId)}
      onClose={(refresh) => { setPackAction(undefined); if (refresh) setRevision((value) => value + 1); }} />}
    {packAction === 'append' && <PackPicker root={root} assetIds={picked} onDone={(result) => packSaved(result.packId)}
      onClose={() => setPackAction(undefined)} />}
    </>}
  </div>;
}
