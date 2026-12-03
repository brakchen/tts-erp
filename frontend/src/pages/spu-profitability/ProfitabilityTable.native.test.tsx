import { act, cleanup, fireEvent, render, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { readFileSync } from 'node:fs';
import { ProfitabilityTable } from './ProfitabilityTable';
import type { ProfitRow } from './contracts';

// 验证真实 vendored Tabulator 的点击与 replaceData 事件，而非只检查构造参数。
const first: ProfitRow = { spu_pk: '101', spu_id: 'TEST_FIRST', title: 'TEST 商品一', status: 'ACTIVATE', main_image_url: null };
const second: ProfitRow = { ...first, spu_pk: '102', spu_id: 'TEST_SECOND' };
afterEach(() => { cleanup(); delete window.Tabulator; vi.restoreAllMocks(); });

it('原生表格仅复选框改变勾选，翻页返回可恢复，表头全选与清空可用', async () => {
  vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(900);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(900);
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(400);
  window.eval(readFileSync('../tts_erp_v2/static/vendor/tabulator.min.js', 'utf8'));
  expect(window.Tabulator).toBeDefined();
  const drill = vi.fn();
  function Harness({ rows }: { rows: ProfitRow[] }) {
    const [selected, setSelected] = useState<string[]>([]);
    return <><output aria-label="TEST 选中ID">{selected.join(',')}</output><button onClick={() => setSelected([])}>TEST 清空</button><ProfitabilityTable root="" rows={rows} sort="roi_real" order="desc" prices={false} meta={{}} selectedKey={null} selected={selected} onSelect={(id, picked) => setSelected((old) => picked ? [...new Set([...old, id])] : old.filter((value) => value !== id))} onSort={() => {}} onDrill={drill} onZoom={() => {}} /></>;
  }
  const view = render(<Harness rows={[first]} />);
  const rowInput = () => view.container.querySelector<HTMLInputElement>('.tabulator-row input[type=checkbox]');
  await waitFor(() => expect(rowInput()).not.toBeNull());
  await act(async () => { fireEvent.click(view.container.querySelector('.erp-profit-detail-trigger')!); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('');
  expect(drill).toHaveBeenCalledWith(expect.objectContaining({ spu_id: 'TEST_FIRST' }), expect.any(HTMLElement));
  await act(async () => { fireEvent.click(rowInput()!); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_FIRST');
  view.rerender(<Harness rows={[second]} />);
  await waitFor(() => expect(view.container.querySelector('.erp-table-id')).toHaveTextContent('TEST_SECOND'));
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_FIRST');
  await act(async () => { fireEvent.click(view.container.querySelector('.tabulator-header input[type=checkbox]')!); });
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('TEST_FIRST,TEST_SECOND');
  view.rerender(<Harness rows={[first]} />);
  await waitFor(() => expect(view.container.querySelector('.erp-table-id')).toHaveTextContent('TEST_FIRST'));
  await waitFor(() => expect(rowInput()).toBeChecked());
  await act(async () => { fireEvent.click(view.getByText('TEST 清空')); });
  await waitFor(() => expect(rowInput()).not.toBeChecked());
  expect(view.getByLabelText('TEST 选中ID')).toHaveTextContent('');
});
