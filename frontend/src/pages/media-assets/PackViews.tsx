import { useState } from 'react';
import { Button, Card, Modal } from '@heroui/react';
import type { FrontendBootstrap } from '../../shared/contracts';
import AssetCard from './AssetCard';
import { CursorTail, useCursorFeed } from './CursorFeed';
import OperationConfirmation from './OperationConfirmation';
import PackEditor from './PackEditor';
import PackFilters, { type PackFilterValues } from './PackFilters';
import TemplateImport from './TemplateImport';
import ViewAsset from './ViewAsset';
import { decodeMediaPack, decodeMediaPackFeed, decodePackVideos, type Asset, type MediaPack } from './contracts';
import { useOperationToast } from '../../shared/operation-toast';
import { ActionError, ReadStatus, mediaWrite, useMediaAction, useMediaRead } from './media-ui';

export function PackPicker({ root, assetIds, onClose, onDone }: {
  root: string;
  assetIds?: string[];
  onClose: () => void;
  onDone: (pack: MediaPack) => void;
}) {
  const [selected, select] = useState<MediaPack>();
  const [filters, setFilters] = useState<PackFilterValues>({ keyword: '', category: '' });
  const action = useMediaAction();
  const params = new URLSearchParams();
  if (filters.keyword) params.set('keyword', filters.keyword);
  if (filters.category) params.set('category', filters.category);
  const feed = useCursorFeed(root, '/packs?' + params, decodeMediaPackFeed);
  const items = feed.data?.items ?? [];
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
      <Modal.Header><Modal.Heading>加入已有包</Modal.Heading>
        <p>已选 {assetIds?.length} 段视频</p>
      </Modal.Header>
      <Modal.Body className="media-stack">
        <PackFilters root={root} values={filters} onChange={setFilters} />
        <ReadStatus title="公共素材包" loading={feed.loading} error={!feed.data ? feed.error : undefined} onRetry={feed.retry} />
        {feed.data && !items.length && <p>没有可选择的素材包。</p>}
        <ul className="media-pack-options" aria-label="已有素材包" data-feed-scroll>{items.map((pack) => <li key={pack.packId}>
          <Button variant={selected?.packId === pack.packId ? 'primary' : 'secondary'} className="media-pack-choice"
            isDisabled={action.pending} aria-pressed={selected?.packId === pack.packId} onPress={() => select(pack)}>
            <span className="min-w-0 [overflow-wrap:anywhere]">{pack.name}</span><span className="shrink-0">{pack.videoCount} 段视频</span>
          </Button>
        </li>)}<li><CursorTail {...feed} paused={action.pending} /></li></ul>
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

export function PackCatalog({ bootstrap, canWrite, revision, onOpen }: {
  bootstrap: FrontendBootstrap;
  canWrite: boolean;
  revision: number;
  onOpen: (id: string) => void;
}) {
  const root = bootstrap.rootPath;
  const [changes, setChanges] = useState(0);
  const [mode, setMode] = useState<'create' | 'import'>();
  const [filters, setFilters] = useState<PackFilterValues>({ keyword: '', category: '' });
  const params = new URLSearchParams();
  if (filters.keyword) params.set('keyword', filters.keyword);
  if (filters.category) params.set('category', filters.category);
  const feed = useCursorFeed(root, '/packs?' + params, decodeMediaPackFeed, revision + ':' + changes);
  const items = feed.data?.items ?? [];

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
    <PackFilters root={root} values={filters} onChange={setFilters} revision={revision + ':' + changes} />
    <ReadStatus title="素材包" loading={feed.loading} error={!feed.data ? feed.error : undefined} onRetry={feed.retry} />
    {feed.data && !items.length && <p className="media-box">资产库还没有素材包。</p>}
    <ul className="media-grid" data-media-grid aria-label="素材包列表">
      {items.map((pack) => <li key={pack.packId} className="min-w-0">
        <Card className="media-box media-card shadow-none"><Card.Content className="media-card-content">
          <h3 className="font-semibold [overflow-wrap:anywhere]">{pack.name}</h3>
          <p className="text-muted">{pack.videoCount} 段视频</p>
          <div className="media-actions">
            <Button variant="secondary" aria-label={'打开素材包 ' + pack.name} onPress={() => onOpen(pack.packId)}>打开素材包</Button>
          </div>
        </Card.Content></Card>
      </li>)}
    </ul>
    <CursorTail {...feed} paused={Boolean(mode)} />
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

export function PackDetail({ bootstrap, id, canWrite, backLabel, onBack }: {
  bootstrap: FrontendBootstrap;
  id: string;
  canWrite: boolean;
  backLabel: string;
  onBack: () => void;
}) {
  const root = bootstrap.rootPath;
  const [revision, setRevision] = useState(0);
  const [ordered, setOrdered] = useState<ReturnType<typeof decodePackVideos>>();
  const [adding, setAdding] = useState(false);
  const [preview, setPreview] = useState<string>();
  const [removing, setRemoving] = useState<Asset>();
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

  function move(index: number, delta: number) {
    const ids = items.map((item) => item.asset.assetId);
    [ids[index], ids[index + delta]] = [ids[index + delta], ids[index]];
    void action.run(async () => {
      const result = await mediaWrite(root, '/packs/' + id + '/videos/order', 'PUT', decodePackVideos, { assetIds: ids });
      setOrdered(result);
      notify.success('片段顺序已保存。');
    });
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
    {clips.data && !items.length && <p className="media-box">这个素材包里还没有视频。</p>}
    <ul className="media-grid" data-media-grid aria-label="包内视频">
      {items.map(({ position, asset: video }, index) => <li key={video.assetId} className="min-w-0"><AssetCard root={root} asset={video}>
        <h3 className="font-semibold [overflow-wrap:anywhere]">{String(position).padStart(2, '0')} · {video.filename}</h3>
        <div className="media-card-actions">
          <Button variant="ghost" aria-label={'预览 ' + video.filename} onPress={() => setPreview(video.assetId)}>预览</Button>
          {canWrite && <>
            <Button variant="ghost" isDisabled={action.pending || index === 0} aria-label={'上移 ' + video.filename}
              onPress={() => move(index, -1)}>上移</Button>
            <Button variant="ghost" isDisabled={action.pending || index === items.length - 1} aria-label={'下移 ' + video.filename}
              onPress={() => move(index, 1)}>下移</Button>
            <Button variant="ghost" aria-label={'移出 ' + video.filename}
              onPress={() => { action.clearError(); setRemoving(video); }}>移出</Button>
          </>}
        </div>
      </AssetCard></li>)}
    </ul>
    {adding && pack && <PackEditor root={root} target={pack} onClose={() => setAdding(false)}
      onDone={() => { setAdding(false); changed('已添加视频。'); }} />}
    {preview && <ViewAsset bootstrap={bootstrap} id={preview} onClose={() => setPreview(undefined)} />}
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
