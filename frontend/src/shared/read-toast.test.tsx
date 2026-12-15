import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Toast, toastQueue } from '@heroui/react';
import { ReadToast, useProgressToast } from './read-toast';

afterEach(() => { toastQueue.clear(); });

it('updates one progress toast and closes it on completion or unmount', () => {
  function Operation({ stage }: { stage: string }) {
    useProgressToast(stage ? '读取数据' : '', stage);
    return null;
  }
  const page = render(<Operation stage="读取列表" />);
  expect(toastQueue.visibleToasts).toHaveLength(1);
  page.rerender(<Operation stage="计算利润" />);
  expect(toastQueue.visibleToasts).toHaveLength(1);
  expect(page.container).toBeEmptyDOMElement();
  page.rerender(<Operation stage="" />);
  expect(toastQueue.visibleToasts).toHaveLength(0);
  page.rerender(<Operation stage="重新读取" />);
  page.unmount();
  expect(toastQueue.visibleToasts).toHaveLength(0);
});

it('shares pending reads and closes only after the last reader leaves', async () => {
  const first = render(<ReadToast loading title="正在读取列表" />);
  const second = render(<ReadToast loading title="正在读取列表" />);
  expect(first.container).toBeEmptyDOMElement();
  await waitFor(() => expect(toastQueue.visibleToasts).toHaveLength(1));
  first.unmount();
  expect(toastQueue.visibleToasts).toHaveLength(1);
  second.rerender(<ReadToast title="正在读取列表" />);
  await waitFor(() => expect(toastQueue.visibleToasts).toHaveLength(0));
});

it('keeps the current retry handler and respects cooldown', async () => {
  const stale = vi.fn();
  const retry = vi.fn();
  const view = (blocked: boolean, action: () => void) => <>
    <ReadToast title="读取失败" error="接口暂不可用" blocked={blocked} retry={action} />
    <Toast.Provider />
  </>;
  const page = render(view(true, stale));
  expect(await screen.findByRole('button', { name: '重试' })).toBeDisabled();
  page.rerender(view(false, stale));
  page.rerender(view(false, retry));
  const button = await screen.findByRole('button', { name: '重试' });
  fireEvent.click(button);
  expect(stale).not.toHaveBeenCalled();
  expect(retry).toHaveBeenCalledOnce();
  page.unmount();
  await waitFor(() => expect(toastQueue.visibleToasts).toHaveLength(0));
});
