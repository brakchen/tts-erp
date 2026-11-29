import { useState } from 'react';
import { useVideoRead } from '../video-publish/useVideoRead';
import type { Page } from './contracts';

/** Cursor navigation displays one server-owned page; it never totals or merges business facts. */
export function useDailyPage<T>(root: string, basePath: string | null, decode: (value: unknown) => Page<T>, revision: number, auto: boolean, visible: boolean) {
  const [navigation, setNavigation] = useState<{ key: string | null; cursors: (string | null)[] }>({ key: basePath, cursors: [null] });
  const cursors = navigation.key === basePath ? navigation.cursors : [null];
  const cursor = cursors[cursors.length - 1];
  const query = cursor === null ? '' : `${basePath?.includes('?') ? '&' : '?'}${new URLSearchParams({ cursor })}`;
  const read = useVideoRead(root, basePath === null ? null : `${basePath}${query}`, decode, revision, auto, visible);
  function next() {
    if (read.loading || read.blocked || !read.data?.nextCursor) return;
    setNavigation({ key: basePath, cursors: [...cursors, read.data.nextCursor] });
  }
  function previous() {
    if (read.loading || read.blocked || cursors.length === 1) return;
    setNavigation({ key: basePath, cursors: cursors.slice(0, -1) });
  }
  return { ...read, next, previous, hasPrevious: cursors.length > 1, hasNext: Boolean(read.data?.nextCursor) };
}
