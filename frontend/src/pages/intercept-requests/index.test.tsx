import { useState } from 'react';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import RequestRecords from './index';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

const bootstrap = { rootPath: '/tts', pageId: 'intercept-stats', navigation: [], releaseId: 'TEST' };
const requestId = '9007199254740993123456789?part=TEST';
const row = { request_id: requestId, method: 'GET', endpoint_host: 'TEST.example', endpoint_path: '/orders',
  captured_at: '2026-10-23T10:00:00Z', response_status: 200, duration_ms: 0, is_whitelisted: false };
const json = (data: unknown, status = 200, headers = {}) => new Response(JSON.stringify(data), { status, headers });
const list = (rows = [row], total = 201) => json({ requests: rows, total, limit: 100, offset: 0 });
function Harness() {
  const [offset, setOffset] = useState(0); const [selected, setSelected] = useState<string | null>(null);
  return <><RequestRecords bootstrap={bootstrap} query="allTime=true" offset={offset} refresh={0} requestId={selected} onPage={setOffset} onSelect={setSelected} /><Toast.Provider /></>;
}
afterEach(() => { toastQueue.clear(); vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('request records in the monitoring page', () => {
  it('虚拟化只渲染可视窗口内的请求行', async () => {
    const many = Array.from({ length: 100 }, (_, index) => ({ ...row, request_id: `TEST_request_${index}`, endpoint_host: `TEST_HOST_${index}` }));
    vi.stubGlobal('fetch', vi.fn(async () => list(many, 100)));
    render(<Harness />);

    const grid = await screen.findByRole('grid', { name: '拦截记录' });
    expect(await within(grid).findByText('TEST_HOST_0')).toBeVisible();
    expect(grid).toHaveAttribute('aria-rowcount', '101');
    expect(within(grid).getAllByRole('row').length).toBeLessThan(100);
    expect(within(grid).queryByText('TEST_HOST_99')).toBeNull();
  });
  it('loads metadata, pages and reads safe detail by the exact string ID, restoring focus on Escape', async () => {
    const fetcher = vi.fn(async (url: string) => url.includes('/requests?') ? list() : json({ request: { ...row, request_body: false, response_body: { literal: '<img src=x onerror=alert(1)>' } } }));
    vi.stubGlobal('fetch', fetcher); const user = userEvent.setup({ delay: null }); render(<Harness />);
    await screen.findByText('TEST.example'); expect(screen.getByText('0ms')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '下一页' }));
    await waitFor(() => expect(fetcher.mock.calls.at(-1)?.[0]).toContain('offset=100'));
    const button = screen.getByRole('button', { name: '查看详情' }); await user.click(button);
    const dialog = await screen.findByRole('dialog'); expect(await within(dialog).findByText(requestId)).toBeVisible();
    expect(within(dialog).getByText('false')).toBeVisible(); expect(within(dialog).getByText(/<img src=x/)).toBeVisible(); expect(dialog.querySelector('img')).toBeNull();
    expect(fetcher.mock.calls.at(-1)?.[0]).toBe(`/tts/v2/intercept/requests/${encodeURIComponent(requestId)}`);
    await user.keyboard('{Escape}'); await waitFor(() => expect(button).toHaveFocus());
    expect(screen.getByText('第 2 页 · 共 3 页')).toBeVisible();
  });
  it.each([401, 403, 429, 503])('keeps HTTP %s distinct from empty results and supports explicit GET retry', async (status) => {
    const fetcher = vi.fn().mockResolvedValueOnce(json({ detail: 'TEST_UNTRUSTED' }, status)).mockResolvedValueOnce(list([], 0));
    vi.stubGlobal('fetch', fetcher); const user = userEvent.setup({ delay: null }); render(<Harness />);
    expect(await screen.findByText(new RegExp(`HTTP ${status}`))).toBeVisible();
    expect(screen.queryByText('TEST_UNTRUSTED')).toBeNull(); expect(screen.getByText('共 — 条')).toBeVisible(); expect(screen.queryByText('暂无记录')).toBeNull();
    await user.click(screen.getByRole('button', { name: '重试列表' }));
    expect(await screen.findByText('暂无记录')).toBeVisible(); expect(screen.getByText('共 0 条')).toBeVisible(); expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled();
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
  it('rejects missing list data instead of inventing zero records', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({}))); render(<Harness />);
    expect(await screen.findByText('拦截记录响应格式错误')).toBeVisible(); expect(screen.queryByText('共 0 条')).toBeNull();
  });
  it('ignores and aborts a late detail after closing and opening another record', async () => {
    let resolve!: (value: Response) => void; let signal: AbortSignal | undefined;
    const late = new Promise<Response>((done) => { resolve = done; });
    const second = { ...row, request_id: 'TEST_second', endpoint_host: 'TEST.second.example' };
    vi.stubGlobal('fetch', vi.fn((url: string, init: RequestInit) => {
      if (url.includes('/requests?')) return Promise.resolve(list([row, second]));
      if (url.endsWith('TEST_second')) return Promise.resolve(json({ request: second }));
      signal = init.signal as AbortSignal; return late;
    }));
    const user = userEvent.setup({ delay: null }); render(<Harness />); await screen.findByText('TEST.example');
    await user.click(screen.getAllByRole('button', { name: '查看详情' })[0]); await screen.findByRole('dialog');
    await user.click(screen.getByRole('button', { name: '关闭详情' })); await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(signal?.aborted).toBe(true); await user.click(screen.getAllByRole('button', { name: '查看详情' })[1]);
    expect(await within(screen.getByRole('dialog')).findByText('TEST_second')).toBeVisible();
    await act(async () => resolve(json({ request: { ...row, error_message: 'TEST stale detail' } })));
    expect(screen.queryByText('TEST stale detail')).toBeNull();
  });
  it.each([2, 600, 3_000_000])('honors Retry-After %s without automatically replaying a read', async (seconds) => {
    vi.useFakeTimers(); const fetcher = vi.fn().mockResolvedValue(json({}, 429, { 'Retry-After': String(seconds) })); vi.stubGlobal('fetch', fetcher);
    const view = render(<Harness />); await act(async () => {});
    expect(screen.getByRole('button', { name: '重试列表' })).toBeDisabled(); expect(screen.getByRole('button', { name: '刷新记录' })).toBeDisabled();
    await act(async () => { await vi.advanceTimersByTimeAsync(seconds * 1000 - 1); }); expect(fetcher).toHaveBeenCalledTimes(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); }); expect(screen.getByRole('button', { name: '重试列表' })).toBeEnabled(); expect(fetcher).toHaveBeenCalledTimes(1);
    view.unmount();
  });
});
