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
  lazyLoader: () => async () => ({ default: () => <p>TEST_PAGE_CONTENT</p> }),
  startupRecovery: { reload: vi.fn(), clearStartupGuard: vi.fn() },
}));

afterEach(async () => {
  await act(async () => { observed.root?.unmount(); });
  document.body.innerHTML = '';
  toastQueue.clear();
  vi.unstubAllGlobals();
});

it('keeps the shell with a skeleton and recovery toast when the page is outside the navigation catalog', async () => {
  const bootstrap = {
    rootPath: '/tts', pageId: 'TEST_unknown_page', releaseId: 'TEST_release',
    navigation: [{ id: 'dashboard', label: 'TEST_工作台', group: 'TEST_概览', href: '/tts/v2/pages/dashboard' }],
  };
  document.body.innerHTML = '<div id="frontend-root"></div><script id="frontend-bootstrap" type="application/json"></script>';
  document.getElementById('frontend-bootstrap')!.textContent = JSON.stringify(bootstrap);
  vi.spyOn(console, 'error').mockImplementation(() => {});
  await act(async () => { await import('./main'); });

  expect(await screen.findByRole('navigation')).toBeVisible();
  expect(screen.getByRole('heading', { level: 1, name: '页面加载失败' })).toBeVisible();
  expect(document.querySelector('[data-page-skeleton]')).not.toBeNull();
  expect(await screen.findByText('请刷新页面重试；如仍失败，请联系管理员核对前端发布版本。')).toBeVisible();
  expect(screen.getByRole('button', { name: '刷新页面' })).toBeInTheDocument();
});
