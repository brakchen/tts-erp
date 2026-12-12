import { act, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { toastQueue } from '@heroui/react';
import type { Root } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';

const observed = vi.hoisted(() => ({ root: undefined as Root | undefined, reload: vi.fn() }));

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
  startupRecovery: { reload: observed.reload, clearStartupGuard: vi.fn() },
}));

afterEach(async () => {
  await act(async () => { observed.root?.unmount(); });
  document.body.innerHTML = '';
  toastQueue.clear();
  vi.unstubAllGlobals();
});

it('keeps the shell with a skeleton and a persistent recovery toast when the page chunk fails', async () => {
  const bootstrap = {
    rootPath: '/tts', pageId: 'dashboard', releaseId: 'TEST_release',
    navigation: [{ id: 'dashboard', label: 'TEST_工作台', group: 'TEST_概览', href: '/tts/v2/pages/dashboard' }],
  };
  document.body.innerHTML = '<div id="frontend-root"></div><script id="frontend-bootstrap" type="application/json"></script>';
  document.getElementById('frontend-bootstrap')!.textContent = JSON.stringify(bootstrap);
  vi.spyOn(console, 'error').mockImplementation(() => {});
  await act(async () => { await import('./main'); });

  expect(await screen.findByRole('navigation')).toBeVisible();
  expect(screen.getByRole('heading', { level: 1, name: 'TEST_工作台' })).toBeVisible();
  expect(document.querySelector('[data-page-skeleton]')).not.toBeNull();
  expect(await screen.findByText('页面加载失败')).toBeVisible();
  expect(screen.getByText('请刷新页面重试；如仍失败，请联系管理员核对前端发布版本。')).toBeVisible();
  expect(screen.queryByText('TEST_PAGE_CONTENT')).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: '刷新页面' }));
  expect(observed.reload).toHaveBeenCalledTimes(1);
});
