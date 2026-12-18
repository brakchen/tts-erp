import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';
import PurchasePrices from './index';

stubVirtualTableSizes();

const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'manual-costs', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false } } };
const shop = { id: '9007199254740993', shop_id: 'TEST_shop', account_name: 'TEST 店铺' };
const product = { id: '9007199254740995', shop_pk: shop.id, spu_id: 'TEST_spu', title: 'TEST 商品', status: 'ACTIVATE', unit_cost: '0.0000', currency: 'VND', source_created_at: null, source_updated_at: '2026-10-24T12:00:00+00:00', image_url: null };
const history = { id: '9007199254740996', spu_pk: product.id, shop_pk: shop.id, spu_id: 'TEST_spu', title: 'TEST 商品', unit_cost: '12.3400', currency: 'VND', prev_unit_cost: null, prev_currency: null, note: 'TEST 备注', valid_from: null, valid_to: null, created_at: '2026-10-24T12:00:00+00:00' };
const json = (value: unknown, headers: Record<string, string> = {}) => new Response(JSON.stringify(value), { status: 200, headers: { 'Content-Type': 'application/json', ...headers } });

function width(grid: HTMLElement, name: string) {
  const header = within(grid).getByRole('columnheader', { name });
  const wrapper = header.closest<HTMLElement>('[role="presentation"]');
  if (!wrapper) throw new Error('缺少列包装层: ' + name);
  return Number.parseFloat(wrapper.style.width);
}

function stubReads() {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.includes('channel-accounts?')) return json([shop]);
    if (url.includes('channel-products?')) return json([product], { 'X-Total-Count': '1' });
    if (url.includes('/reporting/purchase-prices?')) return json({ items: [history], total: 1 });
    throw new Error('TEST unexpected read ' + url);
  }));
}

afterEach(() => { toastQueue.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe('人工成本表格列最小宽度', () => {
  it('SPU 采购价工作台的店铺、SPU、标题列不窄于内容所需宽度', async () => {
    stubReads();
    render(<><PurchasePrices {...props} /><Toast.Provider /></>);
    const grid = await screen.findByRole('grid', { name: 'SPU 采购价工作台' });
    expect(width(grid, '店铺')).toBeGreaterThanOrEqual(208);
    expect(width(grid, 'SPU')).toBeGreaterThanOrEqual(192);
    expect(width(grid, '标题')).toBeGreaterThanOrEqual(256);
  });

  it('最近提交记录的店铺、SPU、标题、备注列不窄于内容所需宽度', async () => {
    stubReads();
    const user = userEvent.setup();
    render(<><PurchasePrices {...props} /><Toast.Provider /></>);
    await user.click(within(screen.getByLabelText('工作台视图')).getByRole('button', { name: '最近提交' }));
    const grid = await screen.findByRole('grid', { name: '最近提交记录' });
    expect(width(grid, '店铺')).toBeGreaterThanOrEqual(208);
    expect(width(grid, 'SPU')).toBeGreaterThanOrEqual(192);
    expect(width(grid, '标题')).toBeGreaterThanOrEqual(256);
    expect(width(grid, '备注')).toBeGreaterThanOrEqual(224);
  });
});
