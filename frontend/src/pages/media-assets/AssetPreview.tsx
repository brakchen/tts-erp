import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button } from '@heroui/react';
import { decodeAsset, type Asset } from './contracts';
import { mediaRequest, useMediaAction } from './media-ui';
import CaptionUpload from '../../shared/CaptionUpload';
import { NoticeToast } from '../../shared/notice-toast';

function CompactVideoPoster({ url, filename, onError, children }: {
  url: string;
  filename: string;
  onError: () => void;
  children?: ReactNode;
}) {
  const video = useRef<HTMLVideoElement>(null);
  const [poster, setPoster] = useState<string>();
  // biome-ignore lint/correctness/useExhaustiveDependencies: url 变化时要清掉上一段视频截出的封面图，否则会用旧封面冒充新视频。
  useEffect(() => setPoster(undefined), [url]);

  function capture() {
    const element = video.current;
    if (!element || !element.videoWidth || !element.videoHeight) return;
    const canvas = document.createElement('canvas');
    canvas.width = 640;
    canvas.height = 360;
    const context = canvas.getContext('2d');
    if (!context) return;
    const scale = Math.min(canvas.width / element.videoWidth, canvas.height / element.videoHeight);
    const width = element.videoWidth * scale;
    const height = element.videoHeight * scale;
    try {
      context.fillStyle = '#172822';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(element, (canvas.width - width) / 2, (canvas.height - height) / 2, width, height);
      setPoster(canvas.toDataURL('image/jpeg', 0.72));
    } catch {
      // CORS or codec limitations keep the native placeholder and do not block playback.
    }
  }

  function presentFrame() {
    const element = video.current;
    if (!element) return;
    if (Number.isFinite(element.duration) && element.duration > 0 && element.currentTime === 0) {
      element.currentTime = Math.min(0.05, element.duration / 2);
      return;
    }
    requestAnimationFrame(capture);
  }

  return poster
    ? <img src={poster} alt={'视频封面 ' + filename} width={640} height={360} />
    : <video ref={video} key={url} src={url} aria-label={'视频预览 ' + filename} controls={false}
      preload="metadata" playsInline muted crossOrigin="anonymous"
      {...({ loading: 'lazy' } as any)} width={640} height={360}
      onLoadedData={presentFrame} onSeeked={() => requestAnimationFrame(capture)} onError={onError}>
      {children}
    </video>;
}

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
        ? compact
          ? <CompactVideoPoster url={url} filename={source.filename} onError={() => setFailedUrl(url)}>
            {captionUrl && <track kind="captions" src={captionUrl} srcLang={captionLanguage ?? 'zh-CN'} label="字幕" default />}
          </CompactVideoPoster>
          // biome-ignore lint/a11y/useMediaCaption: 字幕轨只在服务端返回 captionUrl 时才渲染（条件子元素 Biome 识别不到）；仓库没有可写死的字幕文件，无条件塞空 <track> 是假数据。
          : <video key={url} src={url} aria-label={'视频预览 ' + source.filename} controls preload="metadata" playsInline
            width={1280} height={720} onError={() => setFailedUrl(url)}>
            {captionUrl && <track kind="captions" src={captionUrl} srcLang={captionLanguage ?? 'zh-CN'} label="字幕" default />}
          </video>
        : <img key={url} src={url} alt={'图片预览 ' + source.filename}
            {...(compact ? ({ loading: 'lazy' } as any) : {})} width={compact ? 640 : 1280} height={compact ? 360 : 720}
            onError={() => setFailedUrl(url)} />}
      {compact && source.kind === 'video' && <span className="media-video-mark" aria-hidden="true">▶</span>}
    </div>
    {!compact && source.kind === 'video' && !captionUrl && <p className="media-muted">未提供字幕</p>}
    {!compact && canWrite && source.kind === 'video' && <CaptionUpload root={root} path={`/v2/media/assets/${source.assetId}/caption`} idField="asset_id" onComplete={setCaptionOverride} />}
  </>;
}
