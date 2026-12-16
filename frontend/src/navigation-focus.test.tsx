import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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
vi.mock('./app/SessionActions', () => ({ default: () => null }));
vi.mock('./shared/sync-freshness', () => ({ SyncFreshness: () => null }));
vi.mock('./app/page-loader', () => ({
  pageLoader: (pageId: string) => async () => ({ default: () => <p>TEST_PAGE_{pageId}</p> }),
  startupRecovery: { reload: vi.fn(), clearStartupGuard: vi.fn() },
}));

afterEach(async () => {
  await act(async () => { observed.root?.unmount(); });
  document.body.innerHTML = '';
  window.history.replaceState(null, '', '/');
  toastQueue.clear();
  vi.unstubAllGlobals();
});

it('keeps initial focus stable and moves focus to the new page heading after client navigation', async () => {
  const bootstrap = {
    rootPath: '/tts', pageId: 'dashboard', releaseId: 'TEST_release',
    navigation: [
      { id: 'dashboard', label: '控制台', group: '总览', href: '/tts/v2/pages/dashboard' },
      { id: 'shops', label: '店铺注册', group: '基础设置', href: '/tts/v2/pages/shops' },
    ],
  };
  window.history.replaceState(null, '', '/tts/v2/pages/dashboard');
  document.body.innerHTML = '<div id="frontend-root"></div><script id="frontend-bootstrap" type="application/json"></script>';
  document.getElementById('frontend-bootstrap')!.textContent = JSON.stringify(bootstrap);
  vi.stubGlobal('scrollTo', vi.fn());
  await act(async () => { await import('./main'); });

  const initial = await screen.findByRole('heading', { level: 1, name: '控制台' });
  expect(initial).not.toHaveFocus();

  await userEvent.click(screen.getByRole('link', { name: '店铺注册' }));
  const next = await screen.findByRole('heading', { level: 1, name: '店铺注册' });
  await waitFor(() => expect(next).toHaveFocus());
});
