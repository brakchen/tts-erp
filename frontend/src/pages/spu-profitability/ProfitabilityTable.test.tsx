import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { ProfitabilityTable } from './ProfitabilityTable';
import type { ProfitRow } from './contracts';

// 捕获传给 Tabulator 构造函数的 options，直接调用商品列 formatter 验证
// flag 渲染,不模拟完整表格渲染。
interface CapturedOptions { columns: { field?: string; formatter?: (cell: unknown) => HTMLElement }[] }
let options: CapturedOptions | undefined;
let handlers: Record<string, () => void>;

class FakeTabulator {
  constructor(_host: HTMLElement, opts: Record<string, unknown>) {
    options = opts as unknown as CapturedOptions; handlers = {};
    queueMicrotask(() => handlers.tableBuilt?.());
  }
  on(name: string, handler: () => void) { handlers[name] = handler; }
  replaceData() { return Promise.resolve(); }
  setSort() {}
  getColumns() { return []; }
  updateColumnDefinition() { return Promise.resolve(); }
  destroy() {}
}

const base: ProfitRow = { spu_pk: '101', spu_id: 'TEST_SPU', title: 'TEST 商品', status: 'ACTIVATE', main_image_url: null };

async function mount() {
  await act(async () => {
    render(<ProfitabilityTable root="" rows={[]} sort="roi_real" order="desc" prices={false} meta={{}} selectedKey={null} onSort={() => {}} onDrill={() => {}} onZoom={() => {}} />);
  });
}

function productCell(row: ProfitRow): HTMLElement {
  const column = options!.columns.find((c) => c.field === 'spu_id')!;
  return column.formatter!({ getData: () => row, getValue: () => row.spu_id, getField: () => 'spu_id' });
}

beforeEach(() => { options = undefined; (window as { Tabulator?: unknown }).Tabulator = FakeTabulator; });
afterEach(() => { delete (window as { Tabulator?: unknown }).Tabulator; cleanup(); });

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
