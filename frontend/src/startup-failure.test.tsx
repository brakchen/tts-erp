import { act, screen } from '@testing-library/react';
import { toastQueue } from '@heroui/react';
import type { Root } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';

const observed = vi.hoisted(() => ({ root: undefined as Root | undefined }));

vi.mock('react-dom/client', async (original) => {
  const actual = await original<typeof import('react-dom/client')>();
  return { ...actual, createRoot(container: Parameters<typeof actual.createRoot>[0]) {
    observed.root = actual.createRoot(container);
    return observed.root;
  } };
});
vi.mock('./app/SessionActions', () => ({ default: () => <p>TEST_SESSION_WIDGET</p> }));
vi.mock('./app/page-loader', () => ({
  pageLoader: () => async () => ({ default: () => <p>TEST_PAGE_CONTENT</p> }),
  lazyLoader: () => async () => { throw new Error('TEST_stale_chunk'); },
  startupRecovery: { reload: vi.fn(), clearStartupGuard: vi.fn() },
}));

afterEach(async () => {
  await act(async () => { observed.root?.unmount(); });
  document.body.innerHTML = '';
  toastQueue.clear();
  vi.unstubAllGlobals();
});

it('falls back to one centered alert when the bootstrap itself is unreadable', async () => {
  document.body.innerHTML = '<div id="frontend-root"></div>';
  vi.spyOn(console, 'error').mockImplementation(() => {});
  await act(async () => { await import('./main'); });

  expect(await screen.findByText('页面加载失败')).toBeVisible();
  expect(screen.getByText('请刷新页面；如仍失败，请联系管理员核对前端发布版本。')).toBeVisible();
  expect(screen.getByRole('button', { name: '刷新页面' })).toBeInTheDocument();
  expect(screen.queryByRole('navigation')).not.toBeInTheDocument();
  expect(document.querySelector('[data-page-skeleton]')).toBeNull();
});
