import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toast, toastQueue } from '@heroui/react';
import { afterEach, expect, it, vi } from 'vitest';
import { NoticeToast } from './notice-toast';

afterEach(() => { toastQueue.clear(); vi.useRealTimers(); });

it('updates one toast in place and closes when the notice clears or unmounts', async () => {
  const view = render(<><NoticeToast source="TEST_source" title="TEST 初始" description="TEST 说明" tone="warning" timeout={0} /><Toast.Provider /></>);
  const title = await screen.findByText('TEST 初始');
  expect(title.closest('[data-slot="toast"]')).toHaveAttribute('data-react-aria-top-layer', 'true');
  expect(toastQueue.visibleToasts).toHaveLength(1);

  view.rerender(<><NoticeToast source="TEST_source" title="TEST 更新" description="TEST 新说明" tone="danger" timeout={0} /><Toast.Provider /></>);
  expect(await screen.findByText('TEST 更新')).toBeVisible();
  expect(screen.queryByText('TEST 初始')).toBeNull();
  expect(toastQueue.visibleToasts).toHaveLength(1);

  view.rerender(<><NoticeToast source="TEST_source" title="" /><Toast.Provider /></>);
  await waitFor(() => expect(toastQueue.visibleToasts).toHaveLength(0));
  view.rerender(<><NoticeToast source="TEST_source" title="TEST 卸载前" /><Toast.Provider /></>);
  await screen.findByText('TEST 卸载前');
  view.unmount();
  await waitFor(() => expect(toastQueue.visibleToasts).toHaveLength(0));
});

it('replaces a different source without stacking and invokes the latest action', async () => {
  const first = vi.fn();
  const latest = vi.fn();
  const view = render(<><NoticeToast source="TEST_first" title="TEST 第一条" action={{ label: 'TEST 操作', onPress: first }} /><Toast.Provider /></>);
  await screen.findByText('TEST 第一条');
  view.rerender(<><NoticeToast source="TEST_second" title="TEST 第二条" action={{ label: 'TEST 操作', onPress: latest }} /><Toast.Provider /></>);
  await screen.findByText('TEST 第二条');
  expect(screen.queryByText('TEST 第一条')).toBeNull();
  expect(toastQueue.visibleToasts).toHaveLength(1);
  await userEvent.click(screen.getByRole('button', { name: 'TEST 操作' }));
  expect(first).not.toHaveBeenCalled();
  expect(latest).toHaveBeenCalledOnce();
});

it('uses the standard success timeout', async () => {
  await userEvent.hover(document.body);
  vi.useFakeTimers();
  render(<><NoticeToast source="TEST_success" title="TEST 成功" tone="success" /><Toast.Provider /></>);
  await act(async () => {});
  toastQueue.resumeAll();
  expect(toastQueue.visibleToasts).toHaveLength(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(3999); });
  expect(toastQueue.visibleToasts).toHaveLength(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(toastQueue.visibleToasts).toHaveLength(0);
});
