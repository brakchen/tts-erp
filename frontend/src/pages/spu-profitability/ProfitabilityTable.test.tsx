import { act, cleanup, render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ProfitabilityTable, sortLabel } from './ProfitabilityTable';
import type { ProfitRow } from './contracts';

// 捕获传给 Tabulator 构造函数的 options，直接调用商品列 formatter 验证
// flag 渲染,不模拟完整表格渲染。
interface CapturedOptions { selectableRows?: boolean | string; columns: { field?: string; title?: string; headerSort?: boolean; headerTooltip?: string; formatter?: unknown; titleFormatter?: unknown }[] }
let options: CapturedOptions | undefined;
let handlers: Record<string, (...args: unknown[]) => void>;

class FakeTabulator {
  constructor(_host: HTMLElement, opts: Record<string, unknown>) {
    options = opts as unknown as CapturedOptions; handlers = {};
    queueMicrotask(() => handlers.tableBuilt?.());
  }
  on(name: string, handler: (...args: unknown[]) => void) { handlers[name] = handler; }
  replaceData() { return Promise.resolve(); }
  setSort() {}
  getColumns() { return []; }
  getRows() { return []; }
  getSelectedRows() { return []; }
  selectRow() {}
  deselectRow() {}
  updateColumnDefinition() { return Promise.resolve(); }
  destroy() {}
}

const base: ProfitRow = { spu_pk: '101', spu_id: 'TEST_SPU', title: 'TEST 商品', status: 'ACTIVATE', main_image_url: null };

async function mount(props: { modelProfit?: boolean; onSort?: (field: string, direction: string) => void; onSelect?: (spuId: string, selected: boolean) => void } = {}) {
  await act(async () => {
    render(<ProfitabilityTable root="" rows={[]} modelProfit={props.modelProfit} sort="roi_real" order="desc" prices={false} meta={{}} selected={[]} onSelect={props.onSelect ?? (() => {})} onSort={props.onSort ?? (() => {})} onZoom={() => {}} />);
  });
}

function productCell(row: ProfitRow): HTMLElement {
  const column = options!.columns.find((c) => c.field === 'spu_id')!;
  return (column.formatter as (cell: unknown) => HTMLElement)({ getData: () => row, getValue: () => row.spu_id, getField: () => 'spu_id' });
}

beforeEach(() => { options = undefined; (window as { Tabulator?: unknown }).Tabulator = FakeTabulator; });
afterEach(() => { delete (window as { Tabulator?: unknown }).Tabulator; cleanup(); });

it('有效单量之后显示单量有效率与全损率，百分比只格式化服务端结果', async () => {
  await mount();
  const countIndex = options!.columns.findIndex((column) => column.field === 'effective_order_count');
  expect(options!.columns.slice(countIndex, countIndex + 3).map((column) => column.title)).toEqual(['有效单量', '单量有效率%', '全损率%']);
  const column = options!.columns.find((item) => item.field === 'effective_order_rate')!;
  const formatter = column.formatter as (cell: unknown) => HTMLElement;
  for (const [value, expected] of [['0.5973', '59.73%'], ['0.0000', '0.00%'], ['1.0000', '100.00%'], [null, '—']]) {
    const cell = formatter({ getData: () => ({ ...base, effective_order_count: 135, total_orders: 226 }), getValue: () => value, getField: () => 'effective_order_rate' });
    expect(cell.textContent).toBe(expected);
  }
});

it('ad_delivery.code=active 时展示投广中标签，已上架标签不受影响', async () => {
  await mount();
  const cell = productCell({ ...base, ad_delivery: { code: 'active', label: '投放中' } });
  expect(cell.querySelector('span[data-flag=ad-delivery]')?.textContent).toBe('投广中');
  expect(cell.querySelector('span[data-flag=listed]')?.textContent).toBe('已上架');
});

it('inactive/unobserved/none/缺失值一律不展示投广中标签', async () => {
  await mount();
  for (const adDelivery of [{ code: 'inactive', label: '未投放' }, { code: 'unobserved', label: '尚未同步' }, { code: 'none', label: '无投放记录' }, null]) {
    const cell = productCell({ ...base, ad_delivery: adDelivery });
    expect(cell.querySelector('span[data-flag=ad-delivery]')).toBeNull();
  }
});

it('商品列提供单行复制按钮：只写剪贴板并阻止冒泡到行点击', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
  await mount();
  const cell = productCell(base);
  const host = document.createElement('div'); host.append(cell);
  let bubbled = 0; host.addEventListener('click', () => { bubbled += 1; });
  const copy = cell.querySelector('button.erp-copy-id') as HTMLButtonElement;
  expect(copy.getAttribute('aria-label')).toBe('复制商品 ID TEST_SPU');
  expect(cell.querySelector('.erp-profit-id-row > .erp-table-id')?.textContent).toBe('TEST_SPU');
  copy.click();
  await act(async () => { await Promise.resolve(); });
  expect(writeText).toHaveBeenCalledWith('TEST_SPU');
  expect(bubbled).toBe(0);
});

it('表格首列是行选择列，避免与固定商品列抢宽度', async () => {
  await mount();
  // highlight 保留复选框 API，但不绑定整行点击/拖动勾选，行点击仍只打开详情。
  expect(options!.selectableRows).toBe('highlight');
  expect(options!.columns[0].field).toBe('pick');
  expect(options!.columns[0].formatter).toBe('rowSelection');
  expect(options!.columns[0].titleFormatter).toBe('rowSelection');
});

it('勾选/取消勾选把 spu_id 变更交给页面持有，交给页面的只是变更量', async () => {
  const changes: [string, boolean][] = [];
  await mount({ onSelect: (spuId, selected) => changes.push([spuId, selected]) });
  const row = { getData: () => base, getElement: () => document.createElement('div') };
  handlers.rowSelected(row);
  handlers.rowDeselected(row);
  expect(changes).toEqual([['TEST_SPU', true], ['TEST_SPU', false]]);
});

it('uses the original net_profit sort key and loss color in the V15 column', async () => {
  const onSort = vi.fn();
  await mount({ modelProfit: true, onSort });
  const column = options!.columns.find(item => item.field === 'net_profit')!;
  expect(column).toMatchObject({ title: '预测净利润 · V15', headerSort: true });
  expect(column.headerTooltip).toContain('按订单创建日');
  expect(sortLabel('net_profit', true)).toBe(column.title);
  const formatter = column.formatter as (cell: unknown) => HTMLElement;
  const cell = (value: string | null, status: string) => formatter({
    getData: () => ({ ...base, net_profit: value, profit_status: status }), getField: () => 'net_profit', getValue: () => value,
  });
  expect(cell('-3.40', 'loss')).toHaveClass('text-danger');
  expect(cell('0.00', 'break_even')).toHaveTextContent('0.00');
  expect(cell(null, 'unavailable')).toHaveTextContent('—');
  const forecast_quality = { total_count: 4, covered_count: 1, estimated_count: 1, missing_count: 2, coverage_rate: '0.2500' };
  const partial = formatter({
    getData: () => ({ ...base, forecast_quality }), getField: () => 'net_profit', getValue: () => '3.40',
  });
  expect(partial).toHaveTextContent(/3.40.*覆盖 25.00%.*补估 1 单.*部分汇总 · 2 单未计入/);
  expect(partial.title).toMatch(/1\/4 单，含取消/);
  handlers.dataSorting([{ field: 'net_profit', dir: 'desc' }]);
  await waitFor(() => expect(onSort).toHaveBeenCalledWith('net_profit', 'desc'));
});

it('keeps the focused SPU header and sort label unchanged', async () => {
  await mount();
  const column = options!.columns.find(item => item.field === 'net_profit')!;
  expect(column.title).toBe('净利润');
  expect(column.headerTooltip).toBeUndefined();
  expect(sortLabel('net_profit')).toBe('净利润');
});
