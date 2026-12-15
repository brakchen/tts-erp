import { useEffect, useRef } from 'react';
import { ApiError } from '../../shared/api/client';
import { useRealtimeRead } from '../../shared/realtime';

/** Page-owned GET lifecycle. Only the exact last validated payload can satisfy a conditional 304. */
export function useVideoRead<T>(root: string, path: string | null, decode: (value: unknown) => T, revision: number, auto: boolean, visible: boolean) {
  const key = path === null ? '' : `${root}\n${path}`;
  const decoder = useRef(decode); decoder.current = decode;
  const lastAuto = useRef(auto);
  const lastVisible = useRef(visible);
  const lastAttempt = useRef<{ key: string; revision: number } | undefined>(undefined);
  useEffect(() => {
    const justPaused = lastAuto.current && !auto;
    const inactiveResume = !auto && !lastVisible.current && visible && lastAttempt.current?.key === key && lastAttempt.current.revision === revision;
    lastAuto.current = auto;
    lastVisible.current = visible;
    if (!paused && path !== null) lastAttempt.current = { key, revision };
  });
  const paused = !visible || (lastAuto.current && !auto) || (!auto && !lastVisible.current && visible && lastAttempt.current?.key === key && lastAttempt.current.revision === revision);
  const videoMessage = (error: unknown) => {
    if (error instanceof ApiError) {
      // Body/message/detail are deliberately not rendered: they may contain credentials or signed URLs.
      if (error.status === 403) return '无权读取（HTTP 403），这不是空列表。';
      if (error.status === 401) return '会话已失效（HTTP 401），请重新登录。';
      if (error.status === 404) return '当前记录不存在（HTTP 404）。';
      return `读取失败（HTTP ${error.status}），请明确刷新重试。`;
    }
    if (error instanceof Error && error.message === '每日任务响应格式错误') return error.message;
    return '读取未完成，请明确刷新重试。';
  };
  const read = useRealtimeRead<T>({
    root, path, decode: (value) => decoder.current(value), revision, paused,
    etag: true, resumeAfterCooldown: false, intervalMs: 5_000, message: videoMessage,
  });
  const last = useRef<{key: string; data: T} | null>(null);
  const inventory = path?.startsWith('/v2/daily-video/days');
  const forbidden = /401|403|404/.test(read.error ?? '');
  useEffect(() => {
    if (!inventory || forbidden || last.current?.key !== key) last.current = null;
    if (inventory && read.data !== undefined) last.current = {key, data: read.data};
  }, [key, inventory, forbidden, read.data]);
  if (inventory && !forbidden && read.error && last.current?.key === key) return {...read, data: last.current.data};
  return read;
}
