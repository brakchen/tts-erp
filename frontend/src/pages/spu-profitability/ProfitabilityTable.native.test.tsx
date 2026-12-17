import { act, cleanup, fireEvent, render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { ProfitabilityTable } from './ProfitabilityTable';
import type { ProfitRow } from './contracts';

const first: ProfitRow = { spu_pk: '101', spu_id: 'TEST_FIRST', title: 'TEST 商品一', status: 'ACTIVATE', main_image_url: null };
const second: ProfitRow = { ...first, spu_pk: '102', spu_id: 'TEST_SECOND' };
const third: ProfitRow = { ...first, spu_pk: '103', spu_id: 'TEST_THIRD' };
const fourth: ProfitRow = { ...first, spu_pk: '104', spu_id: 'TEST_FOURTH' };
const emptyMeta = {};
const noop = () => {};
beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1200);
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(1200);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(112);
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ x: 0, y: 0, width: 1200, height: 600, top: 0, left: 0, right: 1200, bottom: 600, toJSON: () => ({}) } as DOMRect);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

function SelectionHarness({ rows, initialSelected = [] }: { rows: ProfitRow[]; initialSelected?: string[] }) {
  const [selected, setSelected] = useState<string[]>(initialSelected);
  const table = <ProfitabilityTable rows={rows} sort="roi_real" order="desc" prices={false} meta={emptyMeta} selected={selected} onSelect={(id, picked) => setSelected((old) => picked ? [...new Set([...old, id])] : old.filter((value) => value !== id))} onSort={noop} onZoom={noop} />;
  return <><output aria-label="TEST 选中ID">{selected.join(',')}</output><button onClick={() => setSelected([])}>TEST 清空</button>{table}</>;
}

it('空行本身不能证明本次查询没有商品', () => {
  const table = render(<ProfitabilityTable rows={[]} sort="roi_real" order="desc" prices={false}
    meta={{}} selected={[]} onSelect={() => {}} onSort={() => {}} onZoom={() => {}} />);
  expect(table.queryByText(/暂无商品/)).toBeNull();
});

it('原生表格仅复选框改变勾选，翻页返回可恢复，表头全选与清空可用', async () => {
  const view = render(<SelectionHarness rows={[first]} />);
  const rowInput = () => view.getByLabelText('导出选择 TEST_FIRST');
  await waitFor(() => expect(rowInput()).not.toBeNull());
  // 商品标题不再是展开详情的按钮：点击不改变勾选，也不产生详情行。
  await act(async () => { fireEvent.click(view.container.querySelector('.erp-profit-title')!); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('');
  expect(view.container.querySelector('.op-drill-row')).toBeNull();
  await act(async () => { fireEvent.click(rowInput()!); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_FIRST');
  view.rerender(<SelectionHarness rows={[second]} />);
  await waitFor(() => expect(view.container.querySelector('.erp-table-id')).toHaveTextContent('TEST_SECOND'));
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_FIRST');
  await act(async () => { fireEvent.click(view.getByLabelText('全选本页商品')); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_FIRST,TEST_SECOND');
  view.rerender(<SelectionHarness rows={[first]} />);
  await waitFor(() => expect(view.container.querySelector('.erp-table-id')).toHaveTextContent('TEST_FIRST'));
  await waitFor(() => expect(rowInput()).toBeChecked());
  await act(async () => { fireEvent.click(view.getByText('TEST 清空')); });
  await waitFor(() => expect(rowInput()).not.toBeChecked());
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('');
});

it('Shift 点击按当前页顺序选中锚点到终点', async () => {
  const view = render(<SelectionHarness rows={[first, second, third, fourth]} />);
  await act(async () => { fireEvent.click(view.getByLabelText('导出选择 TEST_SECOND')); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_SECOND');
  await act(async () => { fireEvent.click(view.getByLabelText('导出选择 TEST_FOURTH'), { shiftKey: true }); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_SECOND,TEST_THIRD,TEST_FOURTH');
});

it('Shift 支持反向连选并保留范围外选择，普通点击仍可单独取消', async () => {
  const view = render(<SelectionHarness rows={[first, second, third, fourth]} initialSelected={['TEST_OUTSIDE']} />);
  await act(async () => { fireEvent.click(view.getByLabelText('导出选择 TEST_FOURTH')); });
  await act(async () => { fireEvent.click(view.getByLabelText('导出选择 TEST_SECOND'), { shiftKey: true }); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_OUTSIDE,TEST_FOURTH,TEST_SECOND,TEST_THIRD');
  await act(async () => { fireEvent.click(view.getByLabelText('导出选择 TEST_THIRD')); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_OUTSIDE,TEST_FOURTH,TEST_SECOND');
});

it('没有有效锚点时 Shift 点击只切换当前商品', async () => {
  const view = render(<SelectionHarness rows={[first, second, third]} />);
  await act(async () => { fireEvent.click(view.getByLabelText('导出选择 TEST_SECOND'), { shiftKey: true }); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_SECOND');
  await act(async () => { fireEvent.click(view.getByText('TEST 清空')); });
  await act(async () => { fireEvent.click(view.getByLabelText('导出选择 TEST_THIRD'), { shiftKey: true }); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_THIRD');
});

it('Shift 点击商品行也按当前页顺序连选', async () => {
  const view = render(<SelectionHarness rows={[first, second, third, fourth]} />);
  await act(async () => { fireEvent.click(view.getByLabelText('导出选择 TEST_SECOND')); });
  const targetRow = view.getByLabelText('导出选择 TEST_FOURTH').closest('[role="row"]')!;
  await act(async () => { fireEvent.click(targetRow, { shiftKey: true }); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_SECOND,TEST_THIRD,TEST_FOURTH');
});

it('换页后 Shift 点击不会沿用上一页锚点', async () => {
  const view = render(<SelectionHarness rows={[first, second, third]} />);
  await act(async () => { fireEvent.click(view.getByLabelText('导出选择 TEST_FIRST')); });
  view.rerender(<SelectionHarness rows={[second, third, fourth]} />);
  await act(async () => { fireEvent.click(view.getByLabelText('导出选择 TEST_FOURTH'), { shiftKey: true }); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_FIRST,TEST_FOURTH');
});
