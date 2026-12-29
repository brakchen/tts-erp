import { readRowCost } from './test-editor';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PageProps } from '../../shared/contracts';
import type { Product } from './contracts';
import ManualCosts from './index';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
// 加宽后的表超过默认 1200px 视口：放宽到 1600px，保证最右侧的操作列也挂载。
stubVirtualTableSizes({ viewportWidth: 1600 });

// Active React counterparts to the retained template contracts in
// tests/api/test_manual_costs_page_v2.py. No legacy DOM hooks are required here.
const props: PageProps = { bootstrap: { rootPath: '/tts', pageId: 'manual-costs', navigation: [], releaseId: 'TEST', roleCapabilities: { readwrite: true, admin: false } } };
const shop = { id: '9007199254740993', shop_id: 'TEST_shop', account_name: 'TEST 店铺' };
const product = (index = 0): Product & { purchase_unit_cost?: string | null } => ({
  id: String(9007199254740995n + BigInt(index)), shop_pk: shop.id, spu_id: `TEST_SPU_${index}`, title: `TEST 商品 ${index}`, status: 'ACTIVATE',
  unit_cost: '0.0000', currency: 'VND', purchase_unit_cost: null,
  source_created_at: '2026-10-23T12:00:00+07:00', source_updated_at: '2026-10-24T12:00:00+00:00', image_url: null,
});
const json = (data: unknown, status = 200, headers = {}) => new Response(JSON.stringify(data), { status, headers });
function setup(rows: Product[] | ((query: URLSearchParams) => Product[]) = [product()]) {
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    const query = new URL(url, 'https://test.invalid').searchParams;
    if (init.method !== 'GET') throw new Error('TEST unexpected write');
    if (url.includes('channel-accounts?')) return json([shop]);
    if (url.includes('channel-products?')) return json(typeof rows === 'function' ? rows(query) : rows, 200, { 'X-Total-Count': '9007199254740997' });
    if (url.includes('missing-cost-products?')) return json({ items: [{ ...product(), spu_pk: product().id, missing_photo: true }], total_missing_photo: '9007199254740999' });
    if (url.includes('/reporting/purchase-prices?')) return json({ items: [{ id: '9223372036854775800', spu_pk: product().id, shop_pk: shop.id, spu_id: product().spu_id, title: 'TEST 变更记录', prev_unit_cost: '123456789012345.1234', prev_currency: 'CNY', unit_cost: '0.0000', currency: 'VND', note: null, valid_from: null, valid_to: null, created_at: null }], total: '9007199254740998' });
    throw new Error('TEST unexpected read');
  });
  vi.stubGlobal('fetch', fetcher);
  return fetcher;
}
function catalogueQuery(fetcher: ReturnType<typeof setup>) {
  const calls = fetcher.mock.calls.filter(([url]) => url.includes('channel-products?'));
  return new URL(calls.at(-1)![0], 'https://test.invalid').searchParams;
}
const selectOptionLabels: Record<string, string> = {
  DELETED: '下架', SELLER_DEACTIVATED: '停售', ACTIVATE: '在售',
};
async function chooseOption(user: ReturnType<typeof userEvent.setup>, label: string, option: string) {
  // Select includes both its aria-label and visible Label in the trigger name.
  // Limit catalogue controls to their form so 50 rows' actions are not scanned.
  const scope = label === '店铺' ? screen : within(screen.getByLabelText('工作台筛选'));
  await user.click(scope.getByRole('button', { name: (name) => name === label || name.endsWith(` ${label}`) }));
  const options = within(await screen.findByRole('listbox'));
  await user.click(options.getByRole('option', { name: option }));
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe('manual-costs active replacements for retained legacy contracts', () => {
  it('keeps catalogue and history plus the accepted candidate view, never the retired pending workflow', async () => {
    const fetcher = setup(); const user = userEvent.setup({ delay: null }); render(<ManualCosts {...props} />);
    await screen.findByText('TEST 商品 0');
    const views = within(screen.getByLabelText('工作台视图'));
    expect(views.getAllByRole('button').map((button) => button.textContent)).toEqual(['全部 SPU', '缺采购价候选', '最近提交']);
    expect(views.getByRole('button', { name: '全部 SPU' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText(/共 180143985094820 页/)).toBeVisible();
    await user.click(views.getByRole('button', { name: '最近提交' }));
    const history = (await screen.findByText('TEST 变更记录')).closest<HTMLElement>('[role="row"]')!;
    expect(within(history).getByText('123456789012345.1234 CNY')).toBeVisible();
    expect(within(history).getByText('0.0000 VND')).toBeVisible();
    expect(screen.getByText(/共 180143985094820 页/)).toBeVisible();
    await user.click(views.getByRole('button', { name: '缺采购价候选' }));
    expect(await screen.findByText(/缺图总数 9007199254740999/)).toBeVisible();
    expect(screen.getByText('缺少主图')).toBeVisible();
    expect(screen.getByRole('columnheader', { name: '采购价' })).not.toHaveAttribute('aria-sort');
    expect(screen.queryByRole('textbox', { name: '按 SPU 或标题搜索' })).toBeNull();
    for (const retired of ['待处理', '待填成本', '待传图片']) expect(document.body.textContent).not.toContain(retired);
    expect(fetcher.mock.calls.every(([url, init]) => init.method === 'GET' && !url.includes('pending'))).toBe(true);
  });

  it('switches the actual shop_pk query while keeping the readonly catalogue usable', async () => {
    const other = { ...shop, id: '9007199254740994', shop_id: 'TEST_other', account_name: 'TEST 别店' };
    const fetcher = setup((query) => [{ ...product(), shop_pk: query.get('shop_pk') ?? shop.id, title: `TEST 店铺 ${query.get('shop_pk') ?? shop.id}` }]);
    fetcher.mockImplementationOnce(async () => json([shop, other]));
    const user = userEvent.setup({ delay: null }); render(<ManualCosts bootstrap={{ ...props.bootstrap, roleCapabilities: { readwrite: false, admin: false } }} />);
    await screen.findByText(`TEST 店铺 ${shop.id}`);
    await chooseOption(user, '店铺', `${other.account_name} · ${other.shop_id} · #${other.id}`);
    const row = (await screen.findByText(`TEST 店铺 ${other.id}`)).closest<HTMLElement>('[role="row"]')!;
    expect(catalogueQuery(fetcher).get('shop_pk')).toBe(other.id);
    expect(within(row).getByRole('button', { name: '编辑详情' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '搜索' })).toBeEnabled();
    expect(fetcher.mock.calls.every(([, init]) => init.method === 'GET')).toBe(true);
  });

  // DELETED retains the real 50-row React/HeroUI chain through pagination,
  // filtering and clearing. Other permutations own request contracts and use
  // two rows with the same authoritative total, avoiding repeated full tables.
  it.each([
    ['status', 'DELETED', '状态'],
    ['status', 'SELLER_DEACTIVATED', '状态'],
    ['status', 'ACTIVATE', '状态'],
    ['has_orders', 'true', '仅看有单'],
    ['missing_purchase_cost', 'true', '仅看缺采购价'],
    ['sort', 'unit_cost', '采购价'],
    ['sort', 'created_at', '创建时间'],
    ['sort', 'updated_at', '更新时间'],
    ['order', 'desc', '采购价'],
    ['q', 'TEST 搜索 & SPU', '按 SPU 或标题搜索'],
  ])('sends %s=%s to the server before pagination and resets a nonzero offset', async (key, value, label) => {
    const rowCount = key === 'status' && value === 'DELETED' ? 50 : 2;
    const fetcher = setup((query) => Array.from({ length: rowCount }, (_, index) => ({ ...product(index), title: `TEST server ${query.get('offset')} row ${index}` })));
    const catalogueReads = () => fetcher.mock.calls.filter(([url]) => url.includes('channel-products?'));
    const user = userEvent.setup({ delay: null });
    // Flush the immediate shop read, catalogue read and collection mount together.
    await act(async () => { render(<ManualCosts {...props} />); });
    // Find the labelled container without scanning every row's accessible roles.
    const filters = () => within(screen.getByLabelText('工作台筛选'));
    const pagination = () => within(screen.getByLabelText('采购工作台分页'));
    const catalogue = () => within(screen.getByLabelText('SPU 表格滚动区域'));
    // Only rows inside the virtualized viewport are mounted; aria-rowcount plus
    // the rendered window still prove every server row arrived unchanged.
    const expectCatalogueRows = (count: number) => {
      const grid = catalogue().getByRole('grid', { name: 'SPU 采购价工作台' });
      expect(grid).toHaveAttribute('aria-rowcount', String(count + 1));
      const rows = within(grid).getAllByRole('row').filter((row) => within(row).queryAllByRole('columnheader').length === 0);
      expect(rows.length).toBeGreaterThan(0);
      if (count > 20) expect(rows.length).toBeLessThan(count);
      else expect(rows.length).toBe(count);
      for (const row of rows) expect(within(row).getByText('在售')).toBeVisible();
    };
    await screen.findByText('TEST server 0 row 0');
    expectCatalogueRows(rowCount);
    expect(catalogueQuery(fetcher).get('sort')).toBe('status');
    expect(catalogueQuery(fetcher).get('order')).toBe('asc');
    expect(catalogueQuery(fetcher).get('limit')).toBe('50');
    await waitFor(() => expect(pagination().getByRole('button', { name: '下一页' })).toBeEnabled());
    await user.click(pagination().getByRole('button', { name: '下一页' }));
    await screen.findByText('TEST server 50 row 0');
    expectCatalogueRows(rowCount);
    expect(catalogueQuery(fetcher).get('offset')).toBe('50');
    if (key === 'q') {
      fireEvent.change(filters().getByRole('textbox', { name: label }), { target: { value } });
      expect(catalogueQuery(fetcher).has('q')).toBe(false); // Explicit search, not a local row filter.
      expect(catalogueReads()).toHaveLength(2);
      await user.click(filters().getByRole('button', { name: '搜索' }));
    } else if (key === 'has_orders' || key === 'missing_purchase_cost') {
      await user.click(filters().getByRole('checkbox', { name: label }));
    } else if (key === 'sort' || key === 'order') {
      // Sorting is header-driven; the second click on the same header flips direction.
      await user.click(catalogue().getByRole('columnheader', { name: label }));
      if (key === 'order') await user.click(catalogue().getByRole('columnheader', { name: label }));
    } else {
      await chooseOption(user, label, selectOptionLabels[value] ?? value);
    }
    await screen.findByText('TEST server 0 row 0');
    const query = catalogueQuery(fetcher);
    expect(query.get(key)).toBe(value); expect(query.get('offset')).toBe('0');
    expect(query.has('shop_pk')).toBe(false);
    // The server deliberately returns ACTIVATE rows even for DELETED/search scopes.
    // Rendering them unchanged protects server authority, not client-side re-filtering.
    expectCatalogueRows(rowCount);
    expect(screen.getByText(/共 180143985094820 页/)).toBeVisible();
    const clearsFilter = key === 'status' || key === 'has_orders' || key === 'missing_purchase_cost';
    if (clearsFilter) {
      if (key === 'status') await chooseOption(user, label, '全部');
      else await user.click(filters().getByRole('checkbox', { name: label }));
      await waitFor(() => expect(catalogueQuery(fetcher).has(key)).toBe(false));
      expectCatalogueRows(rowCount);
    }
    expect(catalogueReads().map(([url]) => new URL(url, 'https://test.invalid').searchParams.get('offset')))
      .toEqual(clearsFilter || key === 'order' ? ['0', '50', '0', '0'] : ['0', '50', '0']);
    expect(catalogueReads().every(([url]) => new URL(url, 'https://test.invalid').searchParams.get('limit') === '50')).toBe(true);
    expect(fetcher.mock.calls.every(([url, init]) => url.startsWith('/tts/v2/') && init.method === 'GET')).toBe(true);
  }, 10_000);

  it('labels SPU identities and preserves exact server money, nulls, status labels and timestamps in editable catalogue rows', async () => {
    const rows = [
      { ...product(), unit_cost: '999999999999999.9999' },
      { ...product(1), unit_cost: '-0.0100', status: 'DELETED' },
      { ...product(2), unit_cost: null, currency: null, status: 'SELLER_DEACTIVATED' },
      { ...product(3), status: 'TEST_UPSTREAM_STATUS' },
    ];
    setup(rows); render(<ManualCosts {...props} />); await screen.findByText('TEST 商品 0');
    expect(screen.getByRole('textbox', { name: '按 SPU 或标题搜索' })).toBeVisible();
    expect(screen.getByRole('columnheader', { name: '店铺' })).toBeVisible();
    expect(screen.getByRole('columnheader', { name: 'SPU' })).toBeVisible();
    expect(screen.getByRole('columnheader', { name: '店铺' })).not.toHaveAttribute('aria-sort');
    expect(screen.getByRole('columnheader', { name: '状态' })).toHaveAttribute('aria-sort', 'ascending');
    expect(screen.getByRole('columnheader', { name: '采购价' })).toHaveAttribute('aria-sort', 'none');
    expect(document.body.textContent).not.toContain('PK ');
    expect(document.body.textContent).not.toContain('SKU');
    for (const [index, value] of ['999999999999999.9999', '-0.0100', '', '0.0000'].entries()) {
      const row = screen.getByText(`TEST 商品 ${index}`).closest<HTMLElement>('[role="row"]')!;
      expect(readRowCost(row)).toBe(value);
      expect(within(row).getByText(rows[index].spu_id)).toBeVisible();
      expect(within(row).getByText(rows[index].source_created_at!)).toBeVisible();
      expect(within(row).getByText(rows[index].source_updated_at!)).toBeVisible();
    }
    const catalogue = within(screen.getByLabelText('SPU 表格滚动区域'));
    for (const label of ['在售', '下架', '停售', 'TEST_UPSTREAM_STATUS']) expect(catalogue.getByText(label)).toBeVisible();
    expect(screen.getByText('— —')).toBeVisible();
    expect(screen.getByText('999999999999999.9999 VND')).toBeVisible();
    expect(screen.queryByRole('button', { name: '提交本页已编辑行' })).toBeNull();
  });

  it.each(['unregistered', 'candidate'])('never prefills a source price or auto-submits an untouched %s row', async (view) => {
    const row = { ...product(), unit_cost: null };
    const fetcher = setup([row]); const user = userEvent.setup({ delay: null }); render(<ManualCosts {...props} />);
    await screen.findByText('TEST 商品 0');
    expect(screen.queryByText('货源挂牌：123456789012345.1234')).not.toBeInTheDocument();
    if (view === 'unregistered') await user.click(screen.getByRole('checkbox', { name: '仅看缺采购价' }));
    else await user.click(screen.getByRole('button', { name: '缺采购价候选' }));
    await waitFor(() => expect(readRowCost(screen.getByText('TEST 商品 0').closest<HTMLElement>('[role="row"]')!)).toBe(''));
    expect(screen.queryByText('货源挂牌：123456789012345.1234')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '提交本页已编辑行' })).toBeNull();
    expect(fetcher.mock.calls.every(([, init]) => init.method === 'GET')).toBe(true);
  });

  it('opens the image by keyboard, closes with Escape or the close control, and restores focus in readonly mode', async () => {
    const imageUrl = '/tts/static/TEST_mirrored.webp';
    const fetcher = setup([{ ...product(), image_url: imageUrl }]); const user = userEvent.setup({ delay: null });
    render(<ManualCosts bootstrap={{ ...props.bootstrap, roleCapabilities: { readwrite: false, admin: false } }} />);
    const thumbnail = await screen.findByRole('button', { name: `放大图片 SPU ${product().spu_id}` });
    expect(screen.getByRole('img', { name: 'TEST 商品 0 主图' })).toHaveAttribute('src', imageUrl);
    // Enter the composite Table and use its documented arrow-key navigation.
    // Direct child.focus() leaves the collection focusedKey on the row.
    // https://react-aria.adobe.com/Table#keyboard-navigation
    screen.getByRole('region', { name: 'SPU 表格滚动区域' }).focus();
    await user.tab();
    const row = thumbnail.closest<HTMLElement>('[role="row"]')!;
    const imageCell = thumbnail.closest('[role="gridcell"]')!;
    expect(row.contains(document.activeElement)).toBe(true);
    for (let column = 0; column < row.children.length && !imageCell.contains(document.activeElement); column += 1) {
      await user.keyboard('{ArrowRight}');
    }
    await waitFor(() => expect(thumbnail).toHaveFocus());
    await user.keyboard('{Enter}');
    expect(within(await screen.findByRole('dialog')).getByRole('img', { name: '商品主图放大' })).toHaveAttribute('src', imageUrl);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(thumbnail).toHaveFocus());
    await user.click(thumbnail);
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '关闭图片' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(thumbnail).toHaveFocus());
    expect(fetcher.mock.calls.every(([, init]) => init.method === 'GET')).toBe(true);
  });

  it('shows a broken-image fallback without making a missing mirror into a write or pending workflow', async () => {
    const fetcher = setup([{ ...product(), image_url: '/tts/static/TEST_broken.webp' }, product(1)]);
    render(<ManualCosts {...props} />);
    const image = await screen.findByRole('img', { name: 'TEST 商品 0 主图' });
    fireEvent.error(image);
    expect(screen.queryByRole('button', { name: `放大图片 SPU ${product().spu_id}` })).toBeNull();
    expect(screen.getAllByText('暂无图片')).toHaveLength(2);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(fetcher.mock.calls.every(([, init]) => init.method === 'GET')).toBe(true);
  });
});
