import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, requestJson, scheduleReadDelay } from '../api/client';
import { parseIdentityJson } from '../api/identity-json';
import { withinRequestLifetime } from '../api/request-lifetime';

export interface RealtimeReadOptions<T> {
  root: string;
  path: string | null;
  /** Runs on a successful payload; throwing here becomes the read error. */
  decode?: (value: unknown, headers: Headers) => T;
  /** Bump to force a fresh read; cooldowns keyed to the revision stay blocked. */
  revision?: number;
  /** Background poll period in milliseconds; 0 disables polling. */
  intervalMs?: number;
  /** Skip reads entirely (page hidden, hand-off paused, …) without dropping state. */
  paused?: boolean;
  /** Send If-None-Match and restore cached data on a conditional 304. */
  etag?: boolean;
  /** Parse numeric identity losslessly before decoding (count/identity DTOs only). */
  identity?: boolean;
  /** After a Retry-After cooldown expires, resume automatically (default) or wait for a revision bump. */
  resumeAfterCooldown?: boolean;
  /** Map a failure to a page-specific message; returning undefined falls back to the shared copy. */
  message?: (error: unknown) => string | undefined;
}

export interface RealtimeReadResult<T> {
  data?: T;
  loading: boolean;
  /** True only for a timer refresh with existing data. */
  background?: boolean;
  error?: string;
  /** A Retry-After fence is active; explicit retry is suppressed until it clears. */
  blocked: boolean;
  /** Monotonic deadline of the active fence, when blocked. */
  retryAt?: number;
  /** ISO time of the last completed read, including conditional 304 restorations. */
  checkedAt?: string;
  retry(): void;
}

interface ReadState<T> { key: string | null; data?: T; error?: string; loading: boolean; background?: boolean; checkedAt?: string }

function defaultCopy(error: unknown) {
  if (error instanceof ApiError) {
    return `${error.message} (${error.status})${error.requestId ? ` · 请求 ${error.requestId}` : ''}${error.retryAfter ? ` · 请在 ${error.retryAfter} 秒后重试` : ''}`;
  }
  if (error instanceof Error) return error.message;
  return '加载失败，请检查网络';
}

function clearCooldown(cancel: (() => void) | undefined, setCooldown: (next: { blocked: boolean; retryAt?: number }) => void) {
  cancel?.();
  setCooldown({ blocked: false, retryAt: undefined });
}

function armCooldownClear(
  cancelRef: { current: (() => void) | undefined },
  fence: { current: { active: boolean; notBefore: number } },
  setCooldown: (next: { blocked: boolean; retryAt?: number }) => void,
) {
  cancelRef.current?.();
  cancelRef.current = scheduleReadDelay(() => {
    cancelRef.current = undefined;
    fence.current.active = false;
    setCooldown({ blocked: false, retryAt: undefined });
  }, fence.current.notBefore - performance.now());
}

/** One owner for page GET lifecycles: key-guarded responses, Retry-After fences,
 * conditional 304 caching, visibility-aware polling and the deadline race.
 * Pages keep only their decoders and message mappings.
 */
export function useRealtimeRead<T>(options: RealtimeReadOptions<T>): RealtimeReadResult<T> {
  const { root, path, revision = 0, intervalMs = 0, paused = false, etag = false, identity = false, resumeAfterCooldown = true } = options;
  const decodeRef = useRef(options.decode);
  const messageRef = useRef(options.message);
  decodeRef.current = options.decode;
  messageRef.current = options.message;
  const fence = useRef({ root, active: false, notBefore: 0, explicitAfter: undefined as number | undefined });
  const cache = useRef<{ key: string; etag: string | null; data: T } | undefined>(undefined);
  const cooldownCancelRef = useRef<(() => void) | undefined>(undefined);
  const key = path === null ? null : `${root}\n${path}`;
  const [attempt, setAttempt] = useState(0);
  const [poll, setPoll] = useState(0);
  const lastPoll = useRef(0);
  const [state, setState] = useState<ReadState<T>>({ key: null, loading: false });
  const [cooldown, setCooldown] = useState<{ blocked: boolean; retryAt?: number }>({ blocked: false });

  // biome-ignore lint/correctness/useExhaustiveDependencies: attempt 是显式重试和冷却结束后自动重读的计数，变化时需要重新读取，函数体内只调用它的 setter
  useEffect(() => {
    const fromTimer = lastPoll.current !== poll;
    lastPoll.current = poll;
    if (fence.current.root !== root) {
      fence.current = { root, active: false, notBefore: 0, explicitAfter: undefined };
      clearCooldown(cooldownCancelRef.current, setCooldown);
      cooldownCancelRef.current = undefined;
    }
    // Closing a drawer cancels its request effect, but the Retry-After fence
    // must still expire without issuing a new request.
    if (path === null || paused) {
      if (fence.current.active) armCooldownClear(cooldownCancelRef, fence, setCooldown);
      if (path === null) return;
      setState((old) => old.key === key ? { ...old, loading: false } : { key, loading: false });
      return;
    }
    // Fence gates check flags, never the clock: expired fences are cleared by their own timer.
    if (fence.current.active || (!resumeAfterCooldown && fence.current.explicitAfter === revision)) {
      setState({ key, loading: false, error: resumeAfterCooldown ? '服务端要求等待 Retry-After' : '读取冷却中；请等待服务端指定时间后明确刷新。' });
      if (fence.current.active) armCooldownClear(cooldownCancelRef, fence, setCooldown);
      return;
    }
    cooldownCancelRef.current = undefined;
    setCooldown((old) => old.blocked ? { blocked: false, retryAt: undefined } : old);
    setState((old) => ({ ...(old.key === key ? old : { key }), loading: true, error: undefined,
      background: fromTimer && old.key === key && old.data !== undefined }));
    let interval: ReturnType<typeof setInterval> | undefined;
    if (intervalMs > 0) interval = setInterval(() => { if (!document.hidden) setPoll((n) => n + 1); }, intervalMs);
    const controller = new AbortController();
    let active = true;
    const previous = etag && cache.current?.key === key ? cache.current : undefined;
    const tag = previous?.etag;
    void withinRequestLifetime(controller, (signal) => requestJson<unknown>(root, path, {
      signal,
      ...(tag ? { headers: { 'If-None-Match': tag } } : {}),
    }, etag || identity ? parseIdentityJson : undefined))
      .then(({ data, headers }) => {
        if (!active) return;
        const decoded = decodeRef.current ? decodeRef.current(data, headers) : data as T;
        if (etag) cache.current = { key: key as string, data: decoded, etag: headers.get('ETag') };
        setState({ key, data: decoded, loading: false, checkedAt: new Date().toISOString() });
      })
      .catch((error: unknown) => {
        if (!active) return;
        if (etag && previous?.etag && error instanceof ApiError && error.status === 304) {
          setState({ key, data: previous.data, loading: false, checkedAt: new Date().toISOString() });
          return;
        }
        if (etag) cache.current = undefined;
        const delay = error instanceof ApiError ? error.retryAfter ?? 0 : 0;
        if (delay > 0) {
          fence.current.notBefore = Math.max(fence.current.notBefore, performance.now() + delay * 1000);
          fence.current.active = true;
          if (!resumeAfterCooldown) fence.current.explicitAfter = revision;
          if (interval) { clearInterval(interval); interval = undefined; }
          setCooldown({ blocked: true, retryAt: fence.current.notBefore });
          armCooldownClear(cooldownCancelRef, fence, setCooldown);
          if (intervalMs > 0) {
            // One re-entry after the fence, never a background replay loop.
            scheduleReadDelay(() => setAttempt((n) => n + 1), Math.max(intervalMs, delay * 1000));
          }
        } else if (error instanceof ApiError && [401, 403, 429].includes(error.status) && intervalMs > 0 && interval) {
          clearInterval(interval);
          interval = undefined;
        }
        setState({ key, error: messageRef.current?.(error) ?? defaultCopy(error), loading: false });
      });
    return () => {
      active = false;
      controller.abort();
      if (interval) clearInterval(interval);
      cooldownCancelRef.current?.();
      cooldownCancelRef.current = undefined;
    };
  }, [root, path, key, revision, attempt, poll, intervalMs, paused, etag, identity, resumeAfterCooldown]);
  useEffect(() => () => { cooldownCancelRef.current?.(); }, []);

  const retry = useCallback(() => {
    if (fence.current.active) return;
    setAttempt((n) => n + 1);
  }, []);

  return state.key === key
    ? { ...state, blocked: cooldown.blocked, retryAt: cooldown.retryAt, retry }
    : { loading: key !== null, data: undefined, error: undefined, blocked: cooldown.blocked, retryAt: cooldown.retryAt, retry };
}
