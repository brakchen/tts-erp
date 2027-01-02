import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button } from '@heroui/react';
import { decodeAsset, type Asset } from './contracts';
import { mediaRequest, useMediaAction } from './media-ui';
import { NoticeToast } from '../../shared/notice-toast';

// Fallback capture keeps the video's own proportions; only oversized frames shrink.
const posterEdge = 720;

function CompactVideoPoster({ url, filename, onError, children }: {
  url: string;
  filename: string;
  onError: () => void;
  children?: ReactNode;
}) {
  const video = useRef<HTMLVideoElement>(null);
  const [poster, setPoster] = useState<string>();
  useEffect(() => setPoster(undefined), [url]);

  function capture() {
    const element = video.current;
    if (!element || !element.videoWidth || !element.videoHeight) return;
    const canvas = document.createElement('canvas');
    const scale = Math.min(1, posterEdge / Math.max(element.videoWidth, element.videoHeight));
    canvas.width = Math.max(1, Math.round(element.videoWidth * scale));
    canvas.height = Math.max(1, Math.round(element.videoHeight * scale));
    const context = canvas.getContext('2d');
    if (!context) return;
    try {
      context.drawImage(element, 0, 0, canvas.width, canvas.height);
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

export default function AssetPreview({ asset, root, compact = false }: { asset: Asset; root: string; compact?: boolean }) {
  const [replacement, setReplacement] = useState<Asset>();
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const [failedCover, setFailedCover] = useState<string | null>(null);
  const action = useMediaAction();
  const source = replacement ?? asset;
  const url = source.url;
  const coverUrl = source.coverUrl ?? null;
  const captionUrl = source.captionUrl;
  const captionLanguage = source.captionLanguage;
  const unavailable = !url || failedUrl === url;
  const retry = () => void action.run(async () => {
    const refreshed = await mediaRequest(root, '/assets/' + asset.assetId, decodeAsset);
    if (refreshed.assetId !== asset.assetId) throw new Error('预览对象不符');
    setReplacement(refreshed);
    setFailedUrl(null);
    setFailedCover(null);
  });
  // Known pixel sizes drive the cover box; unknown sizes keep the CSS default and object-fit: contain.
  const ratio = typeof source.width === 'number' && typeof source.height === 'number'
    && source.width > 0 && source.height > 0 ? `${source.width} / ${source.height}` : undefined;
  if (unavailable) return <div className="media-preview-unavailable">
    <NoticeToast source={`asset-preview-${asset.assetId}`} title={source.status === 'ready' ? '暂时无法预览此文件。' : '入库完成后可以预览文件。'}
      tone={source.status === 'ready' ? 'warning' : 'default'} timeout={0} />
    {source.status === 'ready' && <Button variant="secondary" isPending={action.pending} onPress={retry}>重新获取预览</Button>}
    <NoticeToast source={`asset-preview-error-${asset.assetId}`} title={action.error} tone="danger" timeout={0} />
  </div>;
  return <div className={'media-preview ' + (compact ? 'media-preview-compact' : 'media-preview-large')}
    style={compact && ratio ? { aspectRatio: ratio } : undefined}>
    {source.kind === 'video'
      ? compact
        ? coverUrl && failedCover !== coverUrl
          ? <img key={coverUrl} src={coverUrl} alt={'视频封面 ' + source.filename} loading={'lazy' as any}
              onError={() => setFailedCover(coverUrl)} />
          : <CompactVideoPoster url={url} filename={source.filename} onError={() => setFailedUrl(url)}>
              {captionUrl && <track kind="captions" src={captionUrl} srcLang={captionLanguage ?? 'zh-CN'} label="字幕" default />}
            </CompactVideoPoster>
        : <video key={url} src={url} aria-label={'视频预览 ' + source.filename} controls preload="metadata" playsInline
          width={1280} height={720} onError={() => setFailedUrl(url)}>
          {captionUrl && <track kind="captions" src={captionUrl} srcLang={captionLanguage ?? 'zh-CN'} label="字幕" default />}
        </video>
      : <img key={url} src={url} alt={'图片预览 ' + source.filename}
          {...(compact ? ({ loading: 'lazy' } as any) : {})} width={compact ? 640 : 1280} height={compact ? 360 : 720}
          onError={() => setFailedUrl(url)} />}
    {compact && source.kind === 'video' && <span className="media-video-mark" aria-hidden="true">▶</span>}
  </div>;
}
