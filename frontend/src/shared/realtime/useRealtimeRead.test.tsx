import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useRealtimeRead } from './useRealtimeRead';

type Row = { id: string };
const decode = (value: unknown): Row => {
  if (!value || typeof value !== 'object' || typeof (value as Row).id !== 'string') throw new Error('TEST_格式错误');
  return value as Row;
};
const json = (data: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(data), { status, headers });
const resolveIn = async (times = 0) => { await act(async () => { await vi.advanceTimersByTimeAsync(times); }); };
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); vi.restoreAllMocks(); });

describe('useRealtimeRead', () => {
  it('distinguishes a timer refresh from initial and manual reads', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValueOnce(json({ id: 'TEST_row' })).mockImplementation(() => new Promise(() => {}));
    vi.stubGlobal('fetch', fetcher);
    const { result } = renderHook(() => useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode, intervalMs: 5000 }));
    expect(result.current.background).toBeFalsy();
    await resolveIn();
    await resolveIn(5000);
    expect(result.current).toMatchObject({ loading: true, background: true });
    act(() => result.current.retry());
    expect(result.current).toMatchObject({ loading: true, background: false });
  });

  it('reads once and exposes the decoded payload', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValue(json({ id: 'TEST_row' })); vi.stubGlobal('fetch', fetcher);
    const { result } = renderHook(() => useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode }));
    await resolveIn();
    expect(result.current.data).toEqual({ id: 'TEST_row' });
    expect(result.current.loading).toBe(false); expect(result.current.error).toBeUndefined();
    expect(result.current.blocked).toBe(false); expect(result.current.checkedAt).toEqual(expect.any(String));
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher.mock.calls[0][0]).toBe('/tts/v2/test');
  });

  it('maps decoder throws and network failures through message, and falls back to the shared copy', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockRejectedValueOnce(new TypeError('网络中断')).mockResolvedValue(json({ nope: true })); vi.stubGlobal('fetch', fetcher);
    const { result, rerender } = renderHook(({ revision }: { revision: number }) =>
      useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode, message: (error) => error instanceof TypeError ? '页面文案' : undefined, revision }), { initialProps: { revision: 0 } });
    await resolveIn();
    expect(result.current.error).toBe('页面文案');
    await act(async () => { rerender({ revision: 1 }); });
    await resolveIn();
    expect(result.current.error).toBe('TEST_格式错误');
    expect(result.current.data).toBeUndefined();
  });

  it('uses the shared default copy for a fenced ApiError without a page mapping', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValue(json({}, 429, { 'Retry-After': '20' })); vi.stubGlobal('fetch', fetcher);
    const { result } = renderHook(() => useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode }));
    await resolveIn();
    expect(result.current.error).toBe('HTTP 429 (429) · 请在 20 秒后重试');
  });

  it('expires a closed finance detail cooldown without refetching the hidden detail', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValue(json({}, 429, { 'Retry-After': '20' }));
    vi.stubGlobal('fetch', fetcher);
    const { result, rerender } = renderHook(({ path }: { path: string | null }) =>
      useRealtimeRead({ root: '/tts', path }), { initialProps: { path: '/v2/finance/payout' as string | null } });
    await resolveIn();
    expect(result.current.blocked).toBe(true);
    rerender({ path: null });
    await resolveIn(19000);
    expect(result.current.blocked).toBe(true);
    await resolveIn(1100);
    expect(result.current.blocked).toBe(false);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it('arms a Retry-After fence, blocks retry and clears blocked when the fence expires', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValue(json({}, 429, { 'Retry-After': '20' })); vi.stubGlobal('fetch', fetcher);
    const { result } = renderHook(() => useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode }));
    await resolveIn();
    expect(result.current.blocked).toBe(true); expect(result.current.retryAt).toEqual(expect.any(Number));
    expect(result.current.error).toBe('HTTP 429 (429) · 请在 20 秒后重试');
    await act(async () => { result.current.retry(); });
    expect(fetcher).toHaveBeenCalledTimes(1);
    await resolveIn(20_000);
    expect(result.current.blocked).toBe(false);
    await act(async () => { result.current.retry(); });
    await resolveIn();
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('reschedules the poll at max(interval, cooldown) after a fenced tick', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValue(json({}, 429, { 'Retry-After': '50' })); vi.stubGlobal('fetch', fetcher);
    renderHook(() => useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode, intervalMs: 10_000 }));
    await resolveIn();
    expect(fetcher).toHaveBeenCalledTimes(1);
    await resolveIn(10_000);
    expect(fetcher).toHaveBeenCalledTimes(1);
    await resolveIn(40_000);
    expect(fetcher).toHaveBeenCalledTimes(2);
    await resolveIn(20_000);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('stops polling on 401 and 403 without a Retry-After', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValue(json({}, 403)); vi.stubGlobal('fetch', fetcher);
    renderHook(() => useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode, intervalMs: 5_000 }));
    await resolveIn();
    await resolveIn(30_000);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher.mock.calls[0][1].headers.get('Accept')).toBe('application/json');
  });

  it('skips poll ticks while the document is hidden', async () => {
    vi.useFakeTimers();
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    const fetcher = vi.fn().mockResolvedValue(json({ id: 'TEST_row' })); vi.stubGlobal('fetch', fetcher);
    renderHook(() => useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode, intervalMs: 5_000 }));
    await resolveIn();
    await resolveIn(30_000);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it('does not read while paused and resumes with the same state on unpause', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValue(json({ id: 'TEST_row' })); vi.stubGlobal('fetch', fetcher);
    const { result, rerender } = renderHook(({ paused }: { paused: boolean }) =>
      useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode, paused }), { initialProps: { paused: true } });
    await resolveIn();
    expect(fetcher).toHaveBeenCalledTimes(0); expect(result.current.data).toBeUndefined();
    await act(async () => { rerender({ paused: false }); });
    await resolveIn();
    expect(result.current.data).toEqual({ id: 'TEST_row' });
  });

  it('restores cached data from a conditional 304 and stamps checkedAt', async () => {
    vi.useFakeTimers();
    let etag = 'W/"TEST_1"';
    const fetcher = vi.fn((url: string, init?: RequestInit) => {
      const incoming = new Headers(init?.headers).get('If-None-Match');
      if (incoming === etag) return Promise.resolve(json(undefined, 304));
      return Promise.resolve(json({ id: 'TEST_row' }, 200, { ETag: etag }));
    }); vi.stubGlobal('fetch', fetcher);
    const { result } = renderHook(() => useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode, etag: true, intervalMs: 5_000 }));
    await resolveIn();
    expect(result.current.data).toEqual({ id: 'TEST_row' });
    const firstChecked = result.current.checkedAt;
    await resolveIn(5_000);
    expect(result.current.data).toEqual({ id: 'TEST_row' });
    expect(result.current.error).toBeUndefined();
    expect(new Date(result.current.checkedAt ?? '').getTime()).toBeGreaterThanOrEqual(new Date(firstChecked ?? '').getTime());
  });

  it('ignores stale responses after the path changes', async () => {
    vi.useFakeTimers();
    let release: (response: Response) => void = () => {};
    const slow = new Promise<Response>((resolve) => { release = resolve; });
    const fetcher = vi.fn((url: string) => url.endsWith('/first') ? slow : Promise.resolve(json({ id: 'TEST_second' })));
    vi.stubGlobal('fetch', fetcher);
    const { result, rerender } = renderHook(({ path }: { path: string }) =>
      useRealtimeRead<Row>({ root: '/tts', path, decode }), { initialProps: { path: '/v2/first' } });
    await act(async () => { rerender({ path: '/v2/second' }); });
    await resolveIn();
    expect(result.current.data).toEqual({ id: 'TEST_second' });
    await act(async () => { release(json({ id: 'TEST_first' })); await Promise.resolve(); });
    expect(result.current.data).toEqual({ id: 'TEST_second' });
  });

  it('keeps the fence after cooldown when resumeAfterCooldown is false, until a revision bump', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValue(json({}, 429, { 'Retry-After': '10' })); vi.stubGlobal('fetch', fetcher);
    const { result, rerender } = renderHook(({ revision }: { revision: number }) =>
      useRealtimeRead<Row>({ root: '/tts', path: '/v2/test', decode, resumeAfterCooldown: false, revision }), { initialProps: { revision: 0 } });
    await resolveIn();
    expect(result.current.blocked).toBe(true);
    await resolveIn(20_000);
    expect(result.current.blocked).toBe(false); expect(fetcher).toHaveBeenCalledTimes(1);
    await act(async () => { rerender({ revision: 1 }); });
    await resolveIn();
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('clears the old cooldown state when the root changes', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn((url: string) => url === '/tts/v2/test'
      ? Promise.resolve(json({}, 429, { 'Retry-After': '60' }))
      : new Promise<Response>(() => {}));
    vi.stubGlobal('fetch', fetcher);
    const { result, rerender } = renderHook(({ root }: { root: string }) =>
      useRealtimeRead<Row>({ root, path: '/v2/test', decode }), { initialProps: { root: '/tts' } });
    await resolveIn();
    expect(result.current.blocked).toBe(true);
    await act(async () => { rerender({ root: '/other' }); });
    expect(result.current.blocked).toBe(false);
    expect(result.current.loading).toBe(true);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('returns loading only and no data when path is null', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher);
    const { result } = renderHook(() => useRealtimeRead<Row>({ root: '/tts', path: null, decode }));
    await resolveIn();
    expect(fetcher).toHaveBeenCalledTimes(0); expect(result.current.loading).toBe(false);
    expect(result.current.data).toBeUndefined();
  });
});
