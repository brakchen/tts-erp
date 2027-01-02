import { Button, Modal } from '@heroui/react';
import type { FrontendBootstrap } from '../../shared/contracts';
import AssetPreview from './AssetPreview';
import AssetReferences from './AssetReferences';
import { decodeAsset, displayDimensions, displayDuration, displayUploadedAt, type Asset } from './contracts';
import { AssetTags, MediaAria, ReadStatus, assetStatus, assetType, useMediaRead, useRestoreFocus } from './media-ui';

/** Read-only preview: metadata, download and an edit entry; caption upload lives in the editor. */
export default function ViewAsset({ bootstrap, id, canWrite = false, onClose, onEdit }: {
  bootstrap: FrontendBootstrap; id: string; canWrite?: boolean; onClose: () => void; onEdit?: (asset: Asset) => void;
}) {
  const root = bootstrap.rootPath;
  const read = useMediaRead(root, '/assets/' + id, decodeAsset);
  const asset = read.data;
  useRestoreFocus();
  return <Modal.Backdrop isOpen onOpenChange={(open) => { if (!open) onClose(); }}>
    <Modal.Container scroll="inside"><Modal.Dialog className="media-dialog">
      <MediaAria />
      <Modal.Header><Modal.Heading>{asset?.filename ?? '查看素材'}</Modal.Heading></Modal.Header>
      <Modal.Body className="media-stack">
        <ReadStatus title="素材详情" loading={read.loading} error={read.error} onRetry={read.retry} />
        {asset && <>
          <AssetPreview asset={asset} root={root} />
          <p>{assetType(asset)}{asset.status !== 'ready' && ' · ' + assetStatus(asset.status)}</p>
          <p className="media-muted">
            上传 {displayUploadedAt(asset.uploadedAt)} · 时长 {displayDuration(asset.durationSeconds)}
            {' '}· 画面 {displayDimensions(asset)} · 编号 {asset.assetId}
          </p>
          <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{asset.description || '暂无说明'}</p>
          <AssetTags tags={asset.tags} />
          <AssetReferences bootstrap={bootstrap} packs={asset.usedByPacks} />
        </>}
      </Modal.Body>
      <Modal.Footer className="media-actions">
        {asset?.url && <a className="media-download" href={asset.url} download={asset.filename}>下载</a>}
        {canWrite && asset && onEdit && <Button variant="secondary" onPress={() => onEdit(asset)}>编辑</Button>}
        <Button variant="secondary" onPress={onClose}>关闭</Button>
      </Modal.Footer>
    </Modal.Dialog></Modal.Container>
  </Modal.Backdrop>;
}
