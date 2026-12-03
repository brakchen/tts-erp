import { useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest';
import { Toast, toastQueue } from '@heroui/react';
import JsonEditor from './JsonEditor';

const exact = '{"integer":900719925474099312345,"decimal":0.123456789012345678901,"zero":0,"nil":null}';
function Harness({ initial = exact, disabled = false, readOnly = false }: { initial?: string; disabled?: boolean; readOnly?: boolean }) {
  const [value, setValue] = useState(initial);
  return <><JsonEditor label="TEST 配置" value={value} onChange={setValue} disabled={disabled} readOnly={readOnly} /><Toast.Provider /></>;
}
async function mode(name: string) {
  await userEvent.click(screen.getByRole('button', { name: /TEST 配置 显示方式/ }));
  await userEvent.click(await screen.findByRole('option', { name }));
}
async function tool(name: string) {
  await userEvent.click(screen.getByRole('button', { name: 'TEST 配置 工具' }));
  await userEvent.click(await screen.findByRole('menuitem', { name }));
}
// jsdom geometry stubs support SDK interaction, not native layout assertions.
const rects = Object.getOwnPropertyDescriptor(Range.prototype, 'getClientRects');
const bounds = Object.getOwnPropertyDescriptor(Range.prototype, 'getBoundingClientRect');
beforeAll(() => {
  Object.defineProperty(Range.prototype, 'getClientRects', { configurable: true, value: () => [] });
  Object.defineProperty(Range.prototype, 'getBoundingClientRect', { configurable: true, value: () => new DOMRect() });
});
afterEach(() => toastQueue.clear());
afterAll(() => {
  if (rects) Object.defineProperty(Range.prototype, 'getClientRects', rects); else Reflect.deleteProperty(Range.prototype, 'getClientRects');
  if (bounds) Object.defineProperty(Range.prototype, 'getBoundingClientRect', bounds); else Reflect.deleteProperty(Range.prototype, 'getBoundingClientRect');
});
describe('lossless JSON editor', () => {
  it('preserves exact numbers across code, tree, plain text and formatting', async () => {
    render(<Harness />);
    await mode('树形');
    await waitFor(() => expect(screen.getByRole('tree')).toHaveTextContent('900719925474099312345'));
    expect(screen.getByRole('tree')).toHaveTextContent('0.123456789012345678901');
    await mode('代码'); await tool('格式化'); await tool('压缩'); await mode('纯文本');
    expect(screen.getByLabelText('TEST 配置 JSON 文本')).toHaveValue(exact);
  });
  it('retains invalid input after rejected tree conversion and lock transitions', async () => {
    const view = render(<Harness initial="{TEST invalid" />);
    await mode('纯文本'); await mode('树形');
    expect(await screen.findByText('无效文本已保留，请先修正。')).toBeVisible();
    expect(screen.getByLabelText('TEST 配置 JSON 文本')).toHaveValue('{TEST invalid');
    view.rerender(<Harness initial="{TEST invalid" disabled />);
    expect(screen.getByLabelText('TEST 配置 JSON 文本')).toHaveAttribute('readonly');
    view.rerender(<Harness initial="{TEST invalid" />);
    fireEvent.change(screen.getByLabelText('TEST 配置 JSON 文本'), { target: { value: exact } });
    await mode('树形');
    await waitFor(() => expect(screen.getByRole('tree')).toHaveTextContent('0.123456789012345678901'));
  });
  it('keeps published content read-only and omits irrelevant editing tools', async () => {
    render(<Harness readOnly />); await mode('纯文本');
    const editor = screen.getByRole('region', { name: 'TEST 配置' });
    expect(within(editor).getByLabelText('TEST 配置 JSON 文本')).toHaveAttribute('readonly');
    expect(screen.queryByRole('button', { name: 'TEST 配置 工具' })).toBeNull();
  });
});
