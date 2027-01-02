import { ReadToast } from '../../shared/read-toast';
import { useEffect, useRef, useState } from 'react';
import { Button } from '@heroui/react';
import type { Asset, FeedPage, MediaPack } from './contracts';
import { mediaPageSize, useMediaRead } from './media-ui';

/** One loaded list snapshot: rows, their last cursor and the filtered total. */
export interface FeedSnapshot<T> {
  data: FeedPage<T>;
  cursor: string;
}

/** Per-tab snapshot cache; the page clears it when filters or sorting change. */
export type FeedCache<T> = Map<string, FeedSnapshot<T>>;

type Requested = { key: string; cursor: string; fromCache: boolean };

export function useCursorFeed<T extends Asset | MediaPack>(
  root: string, path: string | null, decode: (value: unknown) => FeedPage<T>, revision: number | string = 0,
  options?: { cache?: FeedCache<T> },
) {
  const key = JSON.stringify([root, path, revision]);
  const cache = useRef<FeedCache<T>>(options?.cache ?? new Map());
  const [requested, setRequested] = useState<Requested | null>(null);
  const hit = cache.current.get(key);
  const active: Requested = requested && requested.key === key
    ? requested
    : { key, cursor: hit?.cursor ?? '', fromCache: Boolean(hit) };
  if (!requested || requested.key !== key) setRequested(active);
  const { cursor, fromCache } = active;
  const request = path && !fromCache
    ? path + (path.includes('?') ? '&' : '?') + new URLSearchParams({ cursor, limit: String(mediaPageSize) })
    : null;
  const read = useMediaRead(root, request, decode, revision);
  const [page, setPage] = useState<{ key: string; cursor: string; data: FeedPage<T> }>();
  useEffect(() => {
    const data = read.data;
    if (!data) return;
    setPage((previous) => {
      if (previous?.key === key && previous.cursor === cursor) return previous;
      const id = (row: T) => 'assetId' in row ? row.assetId : row.packId;
      const base = previous?.key === key
        ? previous.data.items
        : cursor ? (cache.current.get(key)?.data.items ?? []) : [];
      const seen = new Set(base.map(id));
      return { key, cursor, data: { ...data, items: [...base, ...data.items.filter((row) => !seen.has(id(row)))] } };
    });
  }, [cursor, key, read.data]);
  useEffect(() => {
    if (page?.key === key) cache.current.set(key, { data: page.data, cursor: page.cursor });
  }, [page, key]);

  const current = page?.key === key ? page : hit ? { key, cursor: hit.cursor, data: hit.data } : undefined;
  const next = current?.data.nextCursor;
  return {
    data: current?.data,
    total: current?.data.total,
    loading: Boolean(path && !current && !read.error),
    extending: Boolean(current && !fromCache && cursor !== current.cursor && !read.error),
    error: read.error,
    retry: read.retry,
    hasMore: Boolean(next && next !== current?.cursor),
    loadMore: () => {
      if (next && next !== cursor && current?.cursor === cursor) setRequested({ key, cursor: next, fromCache: false });
    },
    clearCache: () => { cache.current.clear(); },
  };
}

export function CursorTail({ hasMore, extending, error, loadMore, retry, paused = false }: {
  hasMore: boolean; extending: boolean; error?: string;
  loadMore: () => void; retry: () => void; paused?: boolean;
}) {
  const tail = useRef<HTMLDivElement>(null);
  const load = useRef(loadMore);
  useEffect(() => { load.current = loadMore; }, [loadMore]);
  useEffect(() => {
    const element = tail.current;
    if (!element || paused || !hasMore || extending || error || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) load.current();
    }, { root: element.closest('[data-feed-scroll]'), rootMargin: '120px 0px' });
    observer.observe(element);
    return () => observer.disconnect();
  }, [paused, hasMore, extending, error]);
  // A failed extension stays visible even when the last page has no cursor left.
  if (!hasMore && !error) return null;
  return <div ref={tail} className="media-feed-tail">
    <ReadToast loading={extending} title="正在加载更多素材…" />
    {error ? <ReadToast title="加载更多失败" error={error} blocked={paused} retry={retry} retryLabel="重试加载" />
      : <Button variant="ghost" isDisabled={paused} isPending={extending} onPress={loadMore}>加载更多</Button>}
  </div>;
}
