import { useEffect, useRef, useState, type ReactNode } from 'react';

export default function VideoPoster({ url, filename }: { url: string | null; filename: string }) {
  const host = useRef<HTMLDivElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const [visible, setVisible] = useState(false);
  const [poster, setPoster] = useState<string>();
  const [failed, setFailed] = useState(false);

  // biome-ignore lint/correctness/useExhaustiveDependencies: url 换了视频，必须清掉上一段的封面帧、失败标记和可见状态，否则会显示上一条视频的封面。
  useEffect(() => {
    setPoster(undefined);
    setFailed(false);
    setVisible(false);
  }, [url]);

  useEffect(() => {
    if (visible || !url || failed) return;
    const node = host.current;
    if (!node || typeof IntersectionObserver === 'undefined') {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        setVisible(true);
        observer.disconnect();
      }
    }, { rootMargin: '120px' });
    observer.observe(node);
    return () => observer.disconnect();
  }, [visible, url, failed]);

  function capture() {
    const element = video.current;
    if (!element || !element.videoWidth || !element.videoHeight) return;
    const canvas = document.createElement('canvas');
    canvas.width = 320;
    canvas.height = 180;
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
      // CORS 或解码限制时保留原生视频元素，不阻塞后续播放。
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

  let content: ReactNode;
  if (!url) content = <span className="ov-video-thumb-placeholder">暂无可预览视频</span>;
  else if (failed) content = <span className="ov-video-thumb-placeholder">暂时无法预览</span>;
  else if (poster) content = <img src={poster} alt={`视频封面 ${filename}`} />;
  else if (visible) content = <video ref={video} key={url} src={url} aria-label={`视频预览 ${filename}`}
    preload="metadata" playsInline muted crossOrigin="anonymous" width={320} height={180}
    onLoadedData={presentFrame} onSeeked={() => requestAnimationFrame(capture)} onError={() => setFailed(true)} />;
  else content = <span className="ov-video-thumb-placeholder">视频</span>;

  return <div ref={host} className="ov-video-thumb-media">{content}</div>;
}
