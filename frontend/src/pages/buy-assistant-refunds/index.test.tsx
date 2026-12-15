import { Toast, toastQueue } from '@heroui/react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { pageLoader } from '../../app/page-loader';
import type { PageProps } from '../../shared/contracts';

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'buy-assistant-refunds', navigation: [], releaseId: 'TEST' } };
const rows = [
  { orderNo: 'TEST_<script>.5789001', returned: false, source: 'hook', createdBy: 'key:1a2b3c4d5e6f7a8b', createdAt: '2026-11-30T08:00:00+00:00', updatedAt: '2026-11-30T08:00:00+00:00' },
  { orderNo: 'TEST_5789002', returned: true, source: 'manual', createdBy: 'user:operator', createdAt: '2026-11-29T09:30:00+00:00', updatedAt: '2026-11-30T01:00:00+00:00' },
];
const envelope = { code: 0, message: 'ok', requestId: 'req-TEST', data: { records: rows } };
const json = (data: unknown, status = 200, headers = {}) => new Response(JSON.stringify(data), { status, headers });
async function mount() { const { default: Page } = await pageLoader('buy-assistant-refunds')(); return render(<><Page {...props} /><Toast.Provider /></>); }
afterEach(() => { toastQueue.clear(); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('buy-assistant refunds page', () => {
  it('renders the shared refund ledger with a single GET and escapes record content', async () => {
    const fetcher = vi.fn().mockResolvedValue(json(envelope)); vi.stubGlobal('fetch', fetcher);
    await mount();
    const table = await screen.findByRole('grid', { name: '退款记录' });
    // The grid renders before the ledger rows arrive; wait for the first row
    // instead of assuming the fetch resolved in the same tick.
    expect(await within(table).findByText('TEST_<script>.5789001')).toBeVisible();
    expect(document.querySelector('script')).toBeNull();
    expect(within(table).getByText('TEST_5789002')).toBeVisible();
    expect(within(table).getByText('已退货')).toBeVisible();
    expect(within(table).getByText('未退货')).toBeVisible();
    expect(within(table).getByText('自动记录')).toBeVisible();
    expect(within(table).getByText('手工添加')).toBeVisible();
    expect(within(table).getByText('key:1a2b3c4d5e6f7a8b')).toBeVisible();
    expect(within(table).getByText('user:operator')).toBeVisible();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher.mock.calls[0][0]).toBe('/tts/v2/buy-assistant/refunds?limit=5000');
    expect(fetcher.mock.calls[0][1].method ?? 'GET').toBe('GET');
  });
  it('combines filters, clears misses and copies the complete order number', async () => {
    const user = userEvent.setup();
    const fetcher = vi.fn().mockResolvedValue(json(envelope));
    vi.stubGlobal('fetch', fetcher);
    await mount();
    await screen.findByText('TEST_5789002');
    await user.click(screen.getByRole('button', { name: '已退货' }));
    expect(screen.queryByText(rows[0].orderNo)).toBeNull();
    await user.type(screen.getByRole('searchbox'), 'OPERATOR');
    expect(screen.getByText(rows[1].orderNo)).toBeVisible();
    await user.selectOptions(screen.getByLabelText('记录来源'), 'hook');
    expect(screen.getByText('没有匹配的记录')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '清除筛选' }));
    await user.click(screen.getByRole('button', { name: '复制订单号 TEST_5789002' }));
    expect(await navigator.clipboard.readText()).toBe(rows[1].orderNo);
    expect(screen.getByText(rows[0].orderNo)).toBeVisible();
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it('limits rendered rows and resets pagination on search', async () => {
    const records = Array.from({ length: 21 }, (_, i) => ({ ...rows[0], orderNo: 'TEST_' + i }));
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...envelope, data: { records } })));
    const user = userEvent.setup();
    await mount();
    await screen.findByText('TEST_0');
    expect(screen.queryByText('TEST_20')).toBeNull();
    await user.click(screen.getByLabelText('下一页'));
    expect(screen.getByText('TEST_20')).toBeVisible();
    await user.type(screen.getByRole('searchbox'), '_0');
    expect(screen.getByText('TEST_0')).toBeVisible();
    expect(screen.queryByText('TEST_20')).toBeNull();
  });
  it.each([null, {}, { code: 0, data: {} }, { ...envelope, data: { records: [{ ...rows[0], returned: 'yes' }] } }, { ...envelope, data: { records: [{ ...rows[0], createdAt: 'not-a-date' }] } }])('rejects malformed payloads rather than rendering partial state %#', async (payload) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json(payload)));
    await mount();
    expect(await screen.findByText('退款记录响应格式错误')).toBeVisible();
    expect(screen.queryByRole('grid', { name: '退款记录' })).toBeNull();
  });
  it('distinguishes an empty ledger from an error', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ ...envelope, data: { records: [] } })));
    await mount();
    expect(await screen.findByText('暂无退款记录')).toBeVisible();
    expect(screen.getByText('退款记录（0 条）')).toBeVisible();
  });
  it('reloads on explicit refresh and recovers from failures via retry', async () => {
    const fetcher = vi.fn()
      .mockImplementationOnce(async () => json({}, 403))
      .mockImplementation(async () => json(envelope)); vi.stubGlobal('fetch', fetcher);
    const user = userEvent.setup(); await mount();
    expect(await screen.findByText(/HTTP 403/)).toBeVisible();
    expect(screen.queryByText('TEST_5789002')).toBeNull();
    await user.click(screen.getByRole('button', { name: '重试加载' }));
    expect(await screen.findByText('TEST_5789002')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '刷新记录' }));
    await screen.findByText('TEST_5789002');
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(fetcher.mock.calls.every(([url]) => url === '/tts/v2/buy-assistant/refunds?limit=5000')).toBe(true);
  });
});
