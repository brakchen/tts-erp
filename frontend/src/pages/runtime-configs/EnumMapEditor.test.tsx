import { fireEvent, render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Toast, toastQueue } from '@heroui/react';
import EnumMapEditor from './EnumMapEditor';
import { decodeEnumEntries, type EnumRemoval } from './enum-map';
import { stringifyRuntime } from './json';
import { stubVirtualTableSizes } from '../../test/virtual-table-size-stub';

// 本文件断言虚拟化窗口：给 VirtualizedTable 子树装上固定视口尺寸。
stubVirtualTableSizes();

const entries = [
  { enumType: 'order_status', enumValue: 'TEST_ORDER', labelZh: 'TEST 订单', sortOrder: 1 },
  { enumType: 'TEST_unknown', enumValue: 'TEST_OTHER', labelZh: 'TEST 其他', sortOrder: 2 },
];
function mount(readOnly = false, initialEntries = entries) {
  const change = vi.fn();
  function Harness() {
    const [text, setText] = useState(stringifyRuntime({ entries: initialEntries }));
    const [removals, setRemovals] = useState<EnumRemoval[]>([]);
    return <><EnumMapEditor text={text} disabled={false} readOnly={readOnly} removals={removals} onRemovals={setRemovals} onChange={(next) => { change(next); setText(next); }} /><Toast.Provider /></>;
  }
  render(<Harness />); return change;
}
afterEach(() => toastQueue.clear());
describe('runtime enum editor', () => {
  it('edits one visible row without dropping other categories and never sends a request', async () => {
    const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher);
    try {
      const change = mount();
      fireEvent.change(screen.getByLabelText('搜索映射'), { target: { value: 'TEST_ORDER' } });
      fireEvent.click(screen.getByRole('button', { name: '编辑 order_status TEST_ORDER' }));
      const dialog = await screen.findByRole('dialog');
      expect(within(dialog).getByLabelText('英文值')).toHaveAttribute('readonly');
      fireEvent.change(within(dialog).getByLabelText('中文标签'), { target: { value: 'TEST 改后标签' } });
      fireEvent.submit(within(dialog).getByRole('form', { name: '枚举草稿条目' }));
      await waitFor(() => expect(change).toHaveBeenCalledTimes(1));
      const updated = decodeEnumEntries(change.mock.calls[0][0]);
      expect(updated).toEqual([{ ...entries[0], labelZh: 'TEST 改后标签' }, entries[1]]);
      expect(fetcher).not.toHaveBeenCalled();
    } finally { vi.unstubAllGlobals(); }
  });
  it('removes and restores a row locally without touching publication', async () => {
    const change = mount();
    fireEvent.click(screen.getByRole('button', { name: '移除 order_status TEST_ORDER' }));
    expect(decodeEnumEntries(change.mock.calls[0][0])).toEqual([entries[1]]);
    fireEvent.click(await screen.findByRole('button', { name: '撤销移除 order_status TEST_ORDER' }));
    expect(decodeEnumEntries(change.mock.calls[1][0])).toEqual(entries);
  });
  it.each([['A', 'B'], ['B', 'A']])('preserves tied array order restoring %s then %s', async (first, second) => {
    const tied = ['A', 'B', 'C'].map((id) => ({ enumType: 'TEST_tied', enumValue: `TEST_${id}`, labelZh: `TEST ${id}`, sortOrder: 0 }));
    const change = mount(false, tied);
    for (const id of ['A', 'B']) fireEvent.click(screen.getByRole('button', { name: `移除 TEST_tied TEST_${id}` }));
    for (const id of [first, second]) fireEvent.click(await screen.findByRole('button', { name: `撤销移除 TEST_tied TEST_${id}` }));
    expect(decodeEnumEntries(change.mock.calls.at(-1)![0])).toEqual(tied);
  });
  it('permits unknown categories and rejects duplicate identities without overwriting a row', async () => {
    const change = mount();
    fireEvent.click(screen.getByRole('button', { name: '新增映射' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText('英文值'), { target: { value: 'TEST_ORDER' } });
    fireEvent.change(within(dialog).getByLabelText('中文标签'), { target: { value: 'TEST 重复' } });
    fireEvent.submit(within(dialog).getByRole('form', { name: '枚举草稿条目' }));
    expect(change).not.toHaveBeenCalled();
    await screen.findByText('该分类与英文值已存在，请编辑已有映射');
    fireEvent.change(within(dialog).getByLabelText('分类'), { target: { value: 'TEST_new_category' } });
    fireEvent.submit(within(dialog).getByRole('form', { name: '枚举草稿条目' }));
    await waitFor(() => expect(change).toHaveBeenCalledTimes(1));
    expect(decodeEnumEntries(change.mock.calls[0][0])).toHaveLength(3);
  });
  it('preserves valid Unicode labels within the backend code-point length limit', async () => {
    const change = mount();
    fireEvent.click(screen.getByRole('button', { name: '编辑 order_status TEST_ORDER' }));
    const dialog = await screen.findByRole('dialog');
    const label = '😀'.repeat(200);
    fireEvent.change(within(dialog).getByLabelText('中文标签'), { target: { value: label } });
    fireEvent.submit(within(dialog).getByRole('form', { name: '枚举草稿条目' }));
    await waitFor(() => expect(change).toHaveBeenCalledTimes(1));
    expect(decodeEnumEntries(change.mock.calls[0][0])[0].labelZh).toBe(label);
  });
  it('virtualizes the enum map and renders only rows inside the viewport', () => {
    const many = Array.from({ length: 300 }, (_, index) => ({ enumType: 'TEST_many', enumValue: `TEST_VALUE_${index}`, labelZh: `TEST 标签 ${index}`, sortOrder: index }));
    mount(false, many);
    const grid = screen.getByRole('grid', { name: '枚举映射' });
    expect(grid).toHaveAttribute('aria-rowcount', '301');
    expect(within(grid).getAllByRole('row').length).toBeLessThan(100);
    expect(within(grid).getByText('TEST_VALUE_0')).toBeVisible();
    expect(within(grid).queryByText('TEST_VALUE_299')).toBeNull();
  });

  it('keeps published content read-only and supports category keyboard selection', async () => {
    mount(true);
    expect(screen.queryByRole('button', { name: '新增映射' })).toBeNull();
    expect(screen.queryByRole('button', { name: /^编辑 / })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /分类筛选/ }));
    await userEvent.click(await screen.findByRole('option', { name: 'TEST_unknown' }));
    expect(screen.getByText('TEST_OTHER')).toBeVisible();
    expect(screen.queryByText('TEST_ORDER')).toBeNull();
  });
});
