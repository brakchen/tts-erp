import { useState } from 'react';
import { Button } from '@heroui/react';
import { decodeAsset, type Asset } from './contracts';
import { mediaRequest, useMediaAction } from './media-ui';
import CaptionUpload from '../../shared/CaptionUpload';
import { NoticeToast } from '../../shared/notice-toast';

export default function AssetPreview({ asset, root, compact = false, canWrite = false }: { asset: Asset; root: string; compact?: boolean; canWrite?: boolean }) {
  const [replacement, setReplacement] = useState<Asset>();
  const [captionOverride, setCaptionOverride] = useState<{ url: string; language: string }>();
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const action = useMediaAction();
  const source = replacement ?? asset;
  const url = source.url;
  const captionUrl = captionOverride?.url ?? source.captionUrl;
  const captionLanguage = captionOverride?.language ?? source.captionLanguage;
  const unavailable = !url || failedUrl === url;
  const retry = () => void action.run(async () => {
    const refreshed = await mediaRequest(root, '/assets/' + asset.assetId, decodeAsset);
    if (refreshed.assetId !== asset.assetId) throw new Error('预览对象不符');
    setReplacement(refreshed);
    setCaptionOverride(undefined);
    setFailedUrl(null);
  });
  if (unavailable) return <div className={'media-preview-unavailable ' + (compact ? 'media-preview-compact' : '')}>
    <NoticeToast source={`asset-preview-${asset.assetId}`} title={source.status === 'ready' ? '暂时无法预览此文件。' : '入库完成后可以预览文件。'}
      tone={source.status === 'ready' ? 'warning' : 'default'} timeout={0} />
    {source.status === 'ready' && <Button variant="secondary" isPending={action.pending} onPress={retry}>重新获取预览</Button>}
    <NoticeToast source={`asset-preview-error-${asset.assetId}`} title={action.error} tone="danger" timeout={0} />
  </div>;
  return <>
    <div className={'media-preview ' + (compact ? 'media-preview-compact' : 'media-preview-large')}>
      {source.kind === 'video'
        ? <video key={url} src={url} aria-label={'视频预览 ' + source.filename} controls={!compact} preload={compact ? 'none' : 'metadata'} playsInline
            {...(compact ? ({ loading: 'lazy' } as any) : {})} width={compact ? 640 : 1280} height={compact ? 360 : 720}
            onError={() => setFailedUrl(url)}>
          {captionUrl && <track kind="captions" src={captionUrl} srcLang={captionLanguage ?? 'zh-CN'} label="字幕" default />}
        </video>
        : <img key={url} src={url} alt={'图片预览 ' + source.filename}
            {...(compact ? ({ loading: 'lazy' } as any) : {})} width={compact ? 640 : 1280} height={compact ? 360 : 720}
            onError={() => setFailedUrl(url)} />}
      {compact && source.kind === 'video' && <span className="media-video-mark" aria-hidden="true">▶</span>}
    </div>
    {source.kind === 'video' && !captionUrl && <p className="media-muted">未提供字幕</p>}
    {!compact && canWrite && source.kind === 'video' && <CaptionUpload root={root} path={`/v2/media/assets/${source.assetId}/caption`} idField="asset_id" onComplete={setCaptionOverride} />}
  </>;
}
