import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { REQUEST_DEADLINE_MS } from '../../shared/api/request-lifetime';
import { useDailyCommand } from './useDailyCommand';

const target = { path: '/v2/daily-video/holds/TEST_hold', id: 'TEST_hold', kind: 'hold' as const, label: 'TEST_phone' };
const decode = (value: unknown) => { if (!value || typeof value !== 'object' || !('status' in value)) throw new Error('TEST_invalid'); return value; };
const json = (data: unknown, status = 200, headers: Record<string, string> = {}) => new Response(JSON.stringify(data), { status, headers });
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('daily commands', () => {
  it('ends local waiting at the deadline, keeps uncertain writes blocked and ignores a late response', async () => {
    vi.useFakeTimers(); let finish!: (response: Response) => void;
    const fetcher = vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; })); vi.stubGlobal('fetch', fetcher);
    const { result } = renderHook(() => useDailyCommand('/tts'));
    let pending!: Promise<unknown>;
    await act(async () => { pending = result.current.send(`${target.path}/ack`, { requestId: 'TEST_request' }, decode, target); });
    expect(result.current.pending).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(REQUEST_DEADLINE_MS); await pending; });
    expect(result.current.pending).toBe(false); expect(result.current.failure?.needsCheck).toBe(true);
    await act(async () => { await result.current.send(`${target.path}/ack`, {}, decode, target); });
    expect(fetcher).toHaveBeenCalledTimes(1);
    await act(async () => { finish(json({ status: 'acknowledged' })); await Promise.resolve(); });
    expect(result.current.failure?.needsCheck).toBe(true);
  });

  it('honours Retry-After and never schedules a write at cooldown expiry', async () => {
    vi.useFakeTimers(); const fetcher = vi.fn().mockResolvedValue(json({}, 429, { 'Retry-After': '20' })); vi.stubGlobal('fetch', fetcher);
    const { result } = renderHook(() => useDailyCommand('/tts'));
    await act(async () => { await result.current.send(`${target.path}/ack`, {}, decode, target); });
    expect(result.current.cooldown).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); await result.current.send(`${target.path}/ack`, {}, decode, target); });
    expect(fetcher).toHaveBeenCalledTimes(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    expect(result.current.cooldown).toBe(false); expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it('only clears uncertainty after a valid response from the stored read target', async () => {
    const fetcher = vi.fn().mockRejectedValueOnce(new TypeError('TEST_network'))
      .mockResolvedValueOnce(json({ unexpected: 'TEST_wrong_shape' }))
      .mockResolvedValueOnce(json({ status: 'acknowledged' })); vi.stubGlobal('fetch', fetcher);
    const { result } = renderHook(() => useDailyCommand('/tts'));
    await act(async () => { await result.current.send(`${target.path}/ack`, {}, decode, target); });
    await act(async () => { await result.current.check(decode); });
    expect(result.current.failure?.needsCheck).toBe(true);
    await act(async () => { await result.current.check(decode); });
    expect(result.current.failure).toBeUndefined(); expect(result.current.blocked).toBe(false);
    expect(fetcher.mock.calls.slice(1).map(([url]) => url)).toEqual([`/tts${target.path}`, `/tts${target.path}`]);
    expect(fetcher.mock.calls.slice(1).every(([, init]) => init.method === 'GET')).toBe(true);
  });
});
