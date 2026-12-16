import { act, cleanup, fireEvent, render, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { ProfitabilityTable } from './ProfitabilityTable';
import type { ProfitRow } from './contracts';

const first: ProfitRow = { spu_pk: '101', spu_id: 'TEST_FIRST', title: 'TEST 商品一', status: 'ACTIVATE', main_image_url: null };
const second: ProfitRow = { ...first, spu_pk: '102', spu_id: 'TEST_SECOND' };
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('空行本身不能证明本次查询没有商品', () => {
  const table = render(<ProfitabilityTable rows={[]} sort="roi_real" order="desc" prices={false}
    meta={{}} selected={[]} onSelect={() => {}} onSort={() => {}} onZoom={() => {}} />);
  expect(table.queryByText(/暂无商品/)).toBeNull();
});

it('原生表格仅复选框改变勾选，翻页返回可恢复，表头全选与清空可用', async () => {
  function Harness({ rows }: { rows: ProfitRow[] }) {
    const [selected, setSelected] = useState<string[]>([]);
    return <><output aria-label="TEST 选中ID">{selected.join(',')}</output><button onClick={() => setSelected([])}>TEST 清空</button><ProfitabilityTable rows={rows} sort="roi_real" order="desc" prices={false} meta={{}} selected={selected} onSelect={(id, picked) => setSelected((old) => picked ? [...new Set([...old, id])] : old.filter((value) => value !== id))} onSort={() => {}} onZoom={() => {}} /></>;
  }
  const view = render(<Harness rows={[first]} />);
  const rowInput = () => view.container.querySelector<HTMLInputElement>('tbody input[type=checkbox]');
  await waitFor(() => expect(rowInput()).not.toBeNull());
  // 商品标题不再是展开详情的按钮：点击不改变勾选，也不产生详情行。
  await act(async () => { fireEvent.click(view.container.querySelector('.erp-profit-title')!); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('');
  expect(view.container.querySelector('.op-drill-row')).toBeNull();
  await act(async () => { fireEvent.click(rowInput()!); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_FIRST');
  view.rerender(<Harness rows={[second]} />);
  await waitFor(() => expect(view.container.querySelector('.erp-table-id')).toHaveTextContent('TEST_SECOND'));
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_FIRST');
  await act(async () => { fireEvent.click(view.container.querySelector('thead input[type=checkbox]')!); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_FIRST,TEST_SECOND');
  view.rerender(<Harness rows={[first]} />);
  await waitFor(() => expect(view.container.querySelector('.erp-table-id')).toHaveTextContent('TEST_FIRST'));
  await waitFor(() => expect(rowInput()).toBeChecked());
  await act(async () => { fireEvent.click(view.getByText('TEST 清空')); });
  await waitFor(() => expect(rowInput()).not.toBeChecked());
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('');
});
