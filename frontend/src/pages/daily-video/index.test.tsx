import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import DailyVideo from './index';
import example from './contract.example.json';
import { decodeBatch, decodeHold, type Hold } from './contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'daily-video', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false } } };
const batch = example.batch;
const hold = example.hold;
const page = (items: unknown[], nextCursor: string | null = null) => ({ items, nextCursor, serverTime: example.page.serverTime });
const json = (data: unknown, status = 200, headers: Record<string, string> = {}) => new Response(JSON.stringify(data), { status, headers });
function reads(override?: (url: string, init: RequestInit) => Response | Promise<Response> | undefined) {
  const fetcher = vi.fn((url: string, init: RequestInit) => {
    const replaced = override?.(url, init); if (replaced) return Promise.resolve(replaced);
    if (init.method !== 'GET') return Promise.resolve(json({ detail: 'TEST_unexpected_write' }, 400));
    if (url.includes(`/holds/${hold.incidentId}`)) return Promise.resolve(json(hold));
    if (url.includes('/holds')) return Promise.resolve(json(page([hold])));
    if (url.includes('/resources')) return Promise.resolve(json(page([example.resource])));
    if (url.includes('/videos')) return Promise.resolve(json(page([example.video])));
    if (url.includes(`/batches/${batch.batchId}`)) return Promise.resolve(json(batch));
    return Promise.resolve(json(page([batch])));
  });
  vi.stubGlobal('fetch', fetcher); return fetcher;
}
const show = (pageProps = props) => render(<><DailyVideo {...pageProps} /><Toast.Provider /></>);
beforeEach(() => { localStorage.setItem('tts-erp.daily-video.refresh', 'off'); window.history.replaceState({}, '', '/'); });
afterEach(() => { toastQueue.clear(); vi.useRealTimers(); vi.unstubAllGlobals(); localStorage.clear(); });

describe('daily video workflow', () => {
  it('keeps submission, platform, music and closeout facts separate and never totals a page', async () => {
    const fetcher = reads(); const user = userEvent.setup({ delay: null }); show();
    expect(await screen.findByRole('heading', { name: '每日视频发布' })).toBeVisible();
    expect(await screen.findByText('等待处理')).toBeVisible();
    await user.click(await screen.findByRole('button', { name: `查看批次 ${batch.batchId}` }));
    const panel = await screen.findByRole('dialog', { name: '批次详情' });
    const metrics = await within(panel).findByLabelText('服务端批次统计');
    expect(within(metrics).getByText('30')).toBeVisible();
    expect(within(metrics).getByText('20')).toBeVisible();
    expect(within(metrics).getByText('15')).toBeVisible();
    expect(within(panel).getByText('尚未收尾')).toBeVisible();
    const videos = await within(panel).findByRole('grid', { name: '批次视频明细' });
    expect(await within(videos).findByText('TEST_video.mp4')).toBeVisible();
    expect(await within(videos).findByText('已提交')).toBeVisible();
    expect(await within(videos).findByText('待确认')).toBeVisible();
    expect(await within(videos).findByText('原声回落')).toBeVisible();
    expect(fetcher.mock.calls.every(([, init]) => init.method === 'GET')).toBe(true);
  });

  it('uses server allowedActions and does not give a readonly user mutation controls', async () => {
    reads((url) => url.includes('/holds') ? json(page([{ ...hold, allowedActions: ['request_recheck', 'unknown_action'] }])) : undefined);
    show({ bootstrap: { ...props.bootstrap, roleCapabilities: { readwrite: false, admin: false } } });
    expect(await screen.findByRole('button', { name: '已处理，请检查' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: '我来处理' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'unknown_action' })).toBeNull();
    expect(await screen.findByRole('button', { name: '暂停此批次' })).toBeDisabled();
    expect(screen.getByRole('link', { name: '通知与运行配置' })).toHaveAttribute('href', '/tts/v2/pages/runtime-configs');
  });

  it('acknowledges without clearing the hold and sends the current row version', async () => {
    let current: Hold = decodeHold(hold);
    const fetcher = reads((url, init) => {
      if (init.method === 'POST' && url.endsWith('/ack')) {
        current = { ...hold, rowVersion: 4, status: 'acknowledged', statusLabel: '已接手，仍待人工', acknowledgedAt: example.page.serverTime, allowedActions: ['request_recheck'] };
        return json(current);
      }
      if (url.includes('/holds')) return json(page([current]));
      return undefined;
    });
    const user = userEvent.setup({ delay: null }); show(); await user.click(await screen.findByRole('button', { name: '我来处理' }));
    expect(await screen.findByRole('heading', { name: /已接手，仍待人工/ })).toBeVisible();
    const posted = fetcher.mock.calls.filter(([, init]) => init.method === 'POST');
    expect(posted).toHaveLength(1); expect(posted[0][0]).toBe(`/tts/v2/daily-video/holds/${hold.incidentId}/ack`);
    expect(JSON.parse(String(posted[0][1].body))).toEqual({ requestId: expect.any(String), expectedVersion: 3 });
    expect(screen.getByText('人工处理期间不收尾')).toBeVisible();
  });

  it('requires explicit handover for recheck and displays waiting, never resolved on click', async () => {
    let current: Hold = decodeHold(hold);
    const fetcher = reads((url, init) => {
      if (init.method === 'POST') {
        current = { ...hold, rowVersion: 4, status: 'resolution_check_requested', statusLabel: '等待执行者检查', recheckRequestedAt: example.page.serverTime, allowedActions: [] };
        return json(current);
      }
      if (url.includes('/holds')) return json(page([current]));
      return undefined;
    });
    const user = userEvent.setup({ delay: null }); show(); await user.click(await screen.findByRole('button', { name: '已处理，请检查' }));
    const dialog = await screen.findByRole('dialog', { name: '交还手机控制权' });
    expect(within(dialog).getByText(/停止手动操作手机/)).toBeVisible();
    expect(fetcher.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: '确认交还并请求检查' }));
    expect(await screen.findByRole('heading', { name: /等待执行者检查/ })).toBeVisible();
    const posted = fetcher.mock.calls.filter(([, init]) => init.method === 'POST');
    expect(posted).toHaveLength(1); expect(posted[0][0].endsWith(`/holds/${hold.incidentId}/request-recheck`)).toBe(true);
    expect(JSON.parse(String(posted[0][1].body))).toEqual({ requestId: expect.any(String), expectedVersion: 3, controlReturned: true });
    expect(screen.getByText('人工处理期间不收尾')).toBeVisible();
  });

  it('reads the original hold after an ambiguous write and never automatically replays it', async () => {
    const checked = { ...hold, rowVersion: 4, status: 'acknowledged', statusLabel: 'TEST_已接手', allowedActions: [] };
    const fetcher = reads((url, init) => init.method === 'POST' ? Promise.reject(new TypeError('TEST_NETWORK_SECRET'))
      : url.endsWith(`/holds/${hold.incidentId}`) ? json(checked) : undefined);
    const user = userEvent.setup({ delay: null }); show(); await user.click(await screen.findByRole('button', { name: '我来处理' }));
    const check = await screen.findByRole('button', { name: '查询当前事实' });
    expect(screen.getByRole('button', { name: '我来处理' })).toBeDisabled();
    expect(screen.queryByText('TEST_NETWORK_SECRET')).toBeNull();
    await user.click(check);
    const detail = await screen.findByRole('dialog', { name: '人工待办详情' });
    expect(await within(detail).findByText(/TEST_已接手/)).toBeVisible();
    expect(fetcher.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(1);
    expect(fetcher.mock.calls.some(([url, init]) => url.endsWith(`/holds/${hold.incidentId}`) && init.method === 'GET')).toBe(true);
  });

  it('keeps an in-flight command single-flight even on repeated presses', async () => {
    let finish!: (response: Response) => void;
    const fetcher = reads((_url, init) => init.method === 'POST' ? new Promise<Response>((resolve) => { finish = resolve; }) : undefined);
    const user = userEvent.setup({ delay: null }); show(); const button = await screen.findByRole('button', { name: '我来处理' });
    await user.dblClick(button);
    expect(fetcher.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(1);
    expect(button).toBeDisabled();
    await act(async () => { finish(json(hold)); });
    await waitFor(() => expect(button).not.toBeDisabled());
  });

  it('uses the exact opaque cursor and clears page navigation when the filter changes', async () => {
    const cursor = 'TEST +/==&cursor'; const second = { ...batch, batchId: 'TEST_second', businessDate: '2026-11-28' };
    const fetcher = reads((url) => {
      if (url.includes('/batches?cursor=')) return json(page([second]));
      if (url.endsWith('/batches')) return json(page([batch], cursor));
      return undefined;
    });
    const user = userEvent.setup({ delay: null }); show();
    const pagination = await screen.findByRole('navigation', { name: '每日批次分页' });
    await user.click(within(pagination).getByRole('button', { name: '下一页' }));
    expect(await screen.findByText('2026-11-28')).toBeVisible();
    expect(fetcher.mock.calls.some(([url]) => url.endsWith(`/batches?${new URLSearchParams({ cursor })}`))).toBe(true);
    await user.click(screen.getByRole('button', { name: /批次状态/ }));
    await user.click(screen.getByRole('option', { name: '发布中' }));
    await waitFor(() => expect(fetcher.mock.calls.some(([url]) => url.endsWith('/batches?status=publishing'))).toBe(true));
    expect(within(screen.getByRole('navigation', { name: '每日批次分页' })).getByRole('button', { name: '上一页' })).toBeDisabled();
  });

  it.each([401, 403, 503])('does not turn an HTTP %s read failure into an empty list or render raw detail', async (status) => {
    reads((url) => url.endsWith('/batches') ? json({ detail: 'TEST_PRIVATE_SECRET' }, status) : undefined); show();
    expect(await screen.findByText(new RegExp(`HTTP ${status}`))).toBeVisible();
    expect(screen.queryByText('TEST_PRIVATE_SECRET')).toBeNull();
    expect(screen.queryByText('当前筛选下没有批次。')).toBeNull();
  });

  it('opens an incident notification link with reads only', async () => {
    window.history.replaceState({}, '', `/?incidentId=${hold.incidentId}`);
    const fetcher = reads(); show();
    const dialog = await screen.findByRole('dialog', { name: '人工待办详情' });
    expect(await within(dialog).findByRole('heading', { name: /验证码待处理/ })).toBeVisible();
    expect(fetcher.mock.calls.every(([, init]) => init.method === 'GET')).toBe(true);
  });
});

describe('daily video table virtualization', () => {
  it('虚拟化每日视频批次，只渲染窗口内的批次行', async () => {
    const many = Array.from({ length: 60 }, (_, index) => ({ ...batch, batchId: `TEST_batch_${index}` }));
    reads((url) => url.endsWith('/batches') ? json(page(many)) : undefined);
    show();
    const grid = await screen.findByRole('grid', { name: '每日视频批次' });
    expect(grid).toHaveAttribute('aria-rowcount', '61');
    expect(within(grid).getAllByRole('row').length).toBeLessThan(60);
    expect(await within(grid).findByRole('button', { name: '查看批次 TEST_batch_0' })).toBeVisible();
    expect(within(grid).queryByRole('button', { name: '查看批次 TEST_batch_59' })).toBeNull();
  });

  it('虚拟化批次视频明细，只渲染窗口内的视频行', async () => {
    const many = Array.from({ length: 60 }, (_, index) => ({ ...example.video, videoId: `TEST_video_${index}`, filename: `TEST_video_${index}.mp4` }));
    reads((url) => url.includes('/videos') ? json(page(many)) : undefined);
    const user = userEvent.setup({ delay: null }); show();
    await user.click(await screen.findByRole('button', { name: `查看批次 ${batch.batchId}` }));
    const panel = await screen.findByRole('dialog', { name: '批次详情' });
    const grid = await within(panel).findByRole('grid', { name: '批次视频明细' });
    expect(grid).toHaveAttribute('aria-rowcount', '61');
    expect(within(grid).getAllByRole('row').length).toBeLessThan(60);
    expect(await within(grid).findByText('TEST_video_0.mp4')).toBeVisible();
    expect(within(grid).queryByText('TEST_video_59.mp4')).toBeNull();
  });
});

describe('daily projection contracts', () => {
  it('preserves long decimal counts and requires all independent outcomes', () => {
    expect(decodeBatch({ ...batch, counts: { ...batch.counts, planned: '9007199254740993' } }).counts.planned).toBe('9007199254740993');
    expect(() => decodeBatch({ ...batch, counts: { ...batch.counts, sending: null } })).toThrow();
    expect(() => decodeBatch({ ...batch, counts: { ...batch.counts, submitted: -1 } })).toThrow();
    expect(decodeBatch(batch).policyVersion).toBe('v1');
  });
  it('does not treat notification delivery as human resolution', () => {
    const decoded = decodeHold({ ...hold, notification: { ...hold.notification, status: 'delivered', statusLabel: '接收端已接受' } });
    expect(decoded.status).toBe('awaiting_human');
    expect(decoded.notification.status).toBe('delivered');
  });
});

it.each([
  ['需要人工处理', { incidentId: hold.incidentId }],
  ['设备状态', { resourceId: example.resource.resourceId }],
] as const)('从%s进入远控时只提交该入口身份，设备不可用时不重试发布', async (region, target) => {
  const user = userEvent.setup({ delay: null });
  const writes: unknown[] = [];
  reads((url, init) => {
    if (init.method !== 'POST') return;
    writes.push([url, JSON.parse(String(init.body))]);
    return json({ detail: { code: 'DEVICE_DISABLED' } }, 409);
  });
  show();
  const area = within(await screen.findByRole('region', { name: region }));
  await user.click(await area.findByRole('button', { name: '远程操控' }));
  await screen.findByText('当前设备无法远控，请在设备助手中检查手机状态和远控开关。');
  expect(writes).toEqual([['/tts/v2/daily-video/device-control/session', { ...target, force: false }]]);
});
