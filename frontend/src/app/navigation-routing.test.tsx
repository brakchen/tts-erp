import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FrontendBootstrap } from '../shared/contracts';
import AppShell from './AppShell';
import { RouterProvider, useRouter, type ClientRouter } from './router';

vi.mock('./page-loader', () => ({ pageLoader: () => () => Promise.resolve({ default: () => null }) }));

const bootstrap: FrontendBootstrap = {
  rootPath: '/tts',
  pageId: 'dashboard',
  releaseId: 'TEST_release',
  navigation: [
    { id: 'dashboard', label: '控制台', group: '总览', href: '/tts/v2/pages/dashboard' },
    { id: 'shops', label: '店铺注册', group: '基础设置', href: '/tts/v2/pages/shops' },
  ],
};

const current: { router?: ClientRouter } = {};
let suppressNavigation: ((event: Event) => void) | undefined;

function Probe() {
  current.router = useRouter();
  return <p data-testid="route">{current.router.pageId}</p>;
}

beforeEach(() => {
  localStorage.clear();
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 });
  window.history.replaceState(null, '', '/tts/v2/pages/dashboard');
});

afterEach(() => {
  if (suppressNavigation) document.removeEventListener('click', suppressNavigation);
  suppressNavigation = undefined;
  window.history.replaceState(null, '', '/');
});

describe('sidebar navigation', () => {
  it('is taken over by the client router', async () => {
    render(
      <RouterProvider bootstrap={bootstrap}>
        <AppShell bootstrap={bootstrap} title="控制台"><Probe /></AppShell>
      </RouterProvider>,
    );
    suppressNavigation = (event) => event.preventDefault();
    document.addEventListener('click', suppressNavigation);
    const pushState = vi.spyOn(window.history, 'pushState');
    await userEvent.click(screen.getByRole('link', { name: '店铺注册' }));
    expect(pushState).toHaveBeenCalledTimes(1);
    expect(current.router?.pageId).toBe('shops');
    expect(screen.getByTestId('route')).toHaveTextContent('shops');
    expect(window.location.pathname).toBe('/tts/v2/pages/shops');
  });
});
