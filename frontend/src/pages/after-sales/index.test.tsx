import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { pageLoader } from '../../app/page-loader';
import type { PageProps } from '../../shared/contracts';

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'after-sales', navigation: [], releaseId: 'TEST' } };
const lines = [
  { externalCaseLineId: 'TEST_LINE_1', quantity: '1.0000', refundAmount: '528687.0000', currency: 'VND', productName: 'TEST_<script> polo', variantName: '黑色 3XL', shouldReplenishStock: false },
];
const items = [
  { casePk: 1, externalCaseId: 'TEST_CASE_4043062', shopPk: 1, orderPk: 10, orderId: 'TEST_ORDER_5775553', caseType: 'RETURN_AND_REFUND', status: 'AWAITING_BUYER_SHIP', reasonCode: 'ecom_reason_change_mind', reasonText: 'Change of mind', refundAmount: '528687.0000', currency: 'VND', createdAtSource: '2026-11-13T02:34:49+00:00', updatedAtSource: '2026-11-13T02:34:49+00:00', lines },
  { casePk: 2, externalCaseId: 'TEST_CASE_4042134', shopPk: 1, orderPk: 11, orderId: 'TEST_ORDER_5778001', caseType: 'CANCEL', status: 'CANCELLATION_REQUEST_COMPLETE', reasonCode: 'returned_to_shipper_other', reasonText: 'Package delivery failed', refundAmount: null, currency: null, createdAtSource: '2026-11-12T08:00:00+00:00', updatedAtSource: '2026-11-12T08:00:00+00:00', lines: [] },
];
const page = { items, total: 2, limit: 50, offset: 0 };
const statuses = { statusesByCaseType: { CANCEL: ['CANCELLATION_REQUEST_COMPLETE'], RETURN_AND_REFUND: ['AWAITING_BUYER_SHIP', 'RETURN_OR_REFUND_REQUEST_COMPLETE'] } };
const json = (data: unknown, status = 200, headers = {}) => new Response(JSON.stringify(data), { status, headers });
const mockFetch = () => vi.fn().mockImplementation((url: string) => Promise.resolve(json(url.includes('/statuses') ? statuses : page)));
async function mount() { const { default: Page } = await pageLoader('after-sales')(); return render(<Page {...props} />); }
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('after-sales page', () => {
  it('renders case list with type/status/reason labels and escapes line content', async () => {
    const fetcher = mockFetch(); vi.stubGlobal('fetch', fetcher);
    await mount();
    const table = await screen.findByRole('grid', { name: '售后案例' });
    expect(await within(table).findByText('TEST_<script> polo 黑色 3XL ×1')).toBeVisible();
    expect(document.querySelector('script')).toBeNull();
    expect(within(table).getByText('退货退款')).toBeVisible();
    expect(within(table).getByText('订单取消')).toBeVisible();
    expect(within(table).getByText('等待买家寄回')).toBeVisible();
    expect(within(table).getByText('取消完成')).toBeVisible();
    expect(within(table).getByText('Change of mind')).toBeVisible();
    expect(within(table).getByText('Package delivery failed')).toBeVisible();
    expect(within(table).getByText('528,687 VND')).toBeVisible();
    expect(screen.getByText('售后案例（共 2 条）')).toBeVisible();
    expect(fetcher.mock.calls.filter((call: unknown[]) => String(call[0]).includes('/cases')).length).toBe(1);
  });
  it('rejects malformed payloads rather than rendering partial state', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => Promise.resolve(json(url.includes('/statuses') ? statuses : { items: [{ ...items[0], refundAmount: 'lots' }], total: 1, limit: 50, offset: 0 }))));
    await mount();
    expect(await screen.findByText('售后案例响应格式错误')).toBeVisible();
    expect(screen.queryByRole('grid', { name: '售后案例' })).toBeNull();
  });
  it('distinguishes an empty result from an error', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => Promise.resolve(json(url.includes('/statuses') ? statuses : { items: [], total: 0, limit: 50, offset: 0 }))));
    await mount();
    expect(await screen.findByText('暂无售后案例')).toBeVisible();
    expect(screen.getByText('售后案例（共 0 条）')).toBeVisible();
  });
  it('builds filter query params and resets offset on filter change', async () => {
    const fetcher = mockFetch(); vi.stubGlobal('fetch', fetcher);
    const user = userEvent.setup(); await mount();
    await screen.findByRole('grid', { name: '售后案例' });
    await user.selectOptions(screen.getByLabelText('类型'), 'RETURN_AND_REFUND');
    await user.type(screen.getByLabelText('订单号'), 'TEST_ORDER');
    await user.click(screen.getByRole('button', { name: '应用筛选' }));
    const caseCalls = fetcher.mock.calls.filter((call: unknown[]) => String(call[0]).includes('/cases')).map((call: unknown[]) => String(call[0]));
    const last = caseCalls[caseCalls.length - 1];
    expect(last).toContain('caseType=RETURN_AND_REFUND');
    expect(last).toContain('orderIdSearch=TEST_ORDER');
    expect(last).toContain('offset=0');
  });
});
