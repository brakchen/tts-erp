import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FrontendBootstrap } from '../shared/contracts';
import { nativeNavigation, pushPageEntry, RouterProvider, useClientRouter, useRouter, type ClientRouter, type ClientRouterOptions } from './router';

const loadPage = vi.hoisted(() => vi.fn((pageId: string) => Promise.resolve({ default: () => null })));
vi.mock('./page-loader', () => ({ pageLoader: (pageId: string) => () => loadPage(pageId) }));

const navigation = [
  { id: 'dashboard', label: '控制台', group: '总览', href: '/tts/v2/pages/dashboard' },
  { id: 'shops', label: '店铺注册', group: '基础设置', href: '/tts/v2/pages/shops' },
];

const bootstrap: FrontendBootstrap = {
  rootPath: '/tts',
  pageId: 'dashboard',
  releaseId: 'TEST_release',
  navigation,
};

const current: { router?: ClientRouter } = {};
const created: HTMLAnchorElement[] = [];
let suppressNavigation: ((event: Event) => void) | undefined;
/**
 * The browser's own replaceState, captured before the router wraps it. A traversal
 * moves the URL without calling it, so a test emulates one with this.
 */
const nativeReplaceState = window.history.replaceState.bind(window.history);

function Consumer() {
  const value = useRouter();
  current.router = value;
  return <>
    <p data-testid="state">{value.pageId}|{value.locationKey}</p>
    <a href="/tts/v2/pages/shops" data-testid="shops-link">店铺注册</a>
  </>;
}

function HookConsumer({ options }: { options?: ClientRouterOptions }) {
  const value = useClientRouter(bootstrap, options);
  current.router = value;
  return <p data-testid="state">{value.pageId}|{value.locationKey}</p>;
}

function link(attributes: Record<string, string>): HTMLAnchorElement {
  const element = document.createElement('a');
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  element.textContent = 'TEST_link';
  document.body.append(element);
  created.push(element);
  return element;
}

/** jsdom cannot navigate; the router's own listener already had its turn. */
function mountProvider() {
  render(<RouterProvider bootstrap={bootstrap}><Consumer /></RouterProvider>);
  suppressNavigation = (event: Event) => event.preventDefault();
  document.addEventListener('click', suppressNavigation);
}

function mountHook(options?: ClientRouterOptions) {
  render(<HookConsumer options={options} />);
  suppressNavigation = (event: Event) => event.preventDefault();
  document.addEventListener('click', suppressNavigation);
}

beforeEach(() => { window.history.replaceState(null, '', '/tts/v2/pages/dashboard'); });
afterEach(() => {
  created.splice(0).forEach((element) => { element.remove(); });
  if (suppressNavigation) document.removeEventListener('click', suppressNavigation);
  suppressNavigation = undefined;
  window.history.replaceState(null, '', '/');
});

describe('client router', () => {
  it('starts on the server-rendered page', () => {
    mountProvider();
    expect(current.router?.pageId).toBe('dashboard');
    expect(current.router?.locationKey).toBe('/tts/v2/pages/dashboard');
    expect(screen.getByTestId('state')).toHaveTextContent('dashboard|/tts/v2/pages/dashboard');
  });

  it('switches the page for a same-origin navigation link', () => {
    mountProvider();
    const pushState = vi.spyOn(window.history, 'pushState');
    fireEvent.click(screen.getByTestId('shops-link'));
    expect(pushState).toHaveBeenCalledTimes(1);
    expect(current.router?.pageId).toBe('shops');
    expect(current.router?.locationKey).toBe('/tts/v2/pages/shops');
    expect(window.location.pathname).toBe('/tts/v2/pages/shops');
    expect(screen.getByTestId('state')).toHaveTextContent('shops|/tts/v2/pages/shops');
  });

  it('leaves modified clicks and other buttons to the browser', () => {
    mountProvider();
    const pushState = vi.spyOn(window.history, 'pushState');
    const target = screen.getByTestId('shops-link');
    fireEvent.click(target, { button: 2 });
    fireEvent.click(target, { ctrlKey: true });
    fireEvent.click(target, { metaKey: true });
    fireEvent.click(target, { shiftKey: true });
    fireEvent.click(target, { altKey: true });
    expect(pushState).not.toHaveBeenCalled();
    expect(current.router?.pageId).toBe('dashboard');
  });

  it('leaves new tabs, downloads, external links and unknown paths to the browser', () => {
    mountProvider();
    const pushState = vi.spyOn(window.history, 'pushState');
    fireEvent.click(link({ href: '/tts/v2/pages/shops', target: '_blank' }));
    fireEvent.click(link({ href: '/tts/v2/pages/shops', download: '' }));
    fireEvent.click(link({ href: 'https://example.test/tts/v2/pages/shops' }));
    fireEvent.click(link({ href: '/tts/v2/pages/unknown' }));
    fireEvent.click(link({ href: '/tts/v2/auth/login' }));
    expect(pushState).not.toHaveBeenCalled();
    expect(current.router?.pageId).toBe('dashboard');
  });

  it('navigates and records the new location', () => {
    mountProvider();
    const pushState = vi.spyOn(window.history, 'pushState');
    act(() => { current.router?.navigate('/tts/v2/pages/shops'); });
    expect(pushState).toHaveBeenCalledWith({ erpRouterEntry: true }, '', '/tts/v2/pages/shops');
    expect(current.router?.pageId).toBe('shops');
    expect(current.router?.locationKey).toBe('/tts/v2/pages/shops');
    expect(window.location.pathname).toBe('/tts/v2/pages/shops');
  });

  it('keeps the query in the location key so the page remounts', () => {
    mountProvider();
    act(() => { current.router?.navigate('/tts/v2/pages/shops?view=management'); });
    expect(current.router?.pageId).toBe('shops');
    expect(current.router?.locationKey).toBe('/tts/v2/pages/shops?view=management');
  });

  it('hands the navigation back to the browser when the guard asks for it', () => {
    const assign = vi.spyOn(nativeNavigation, 'assign').mockImplementation(() => {});
    mountHook({ fallback: () => true });
    const pushState = vi.spyOn(window.history, 'pushState');
    act(() => { current.router?.navigate('/tts/v2/pages/shops'); });
    expect(assign).toHaveBeenCalledWith('/tts/v2/pages/shops');
    expect(pushState).not.toHaveBeenCalled();
    expect(current.router?.pageId).toBe('dashboard');
    expect(window.location.pathname).toBe('/tts/v2/pages/dashboard');
  });

  it('preloads a page module once per page id', () => {
    mountProvider();
    const target = link({ href: '/tts/v2/pages/shops' });
    act(() => { target.dispatchEvent(new Event('pointerenter')); });
    act(() => { target.dispatchEvent(new FocusEvent('focusin', { bubbles: true })); });
    act(() => { target.dispatchEvent(new Event('pointerenter')); });
    expect(loadPage).toHaveBeenCalledTimes(1);
    expect(loadPage).toHaveBeenCalledWith('shops');
  });

  it('never preloads a page outside the navigation catalog', () => {
    mountProvider();
    const target = link({ href: 'https://example.test/tts/v2/pages/shops' });
    act(() => { target.dispatchEvent(new Event('pointerenter')); });
    expect(loadPage).not.toHaveBeenCalled();
  });

  it('follows the browser history', () => {
    mountProvider();
    act(() => {
      window.history.pushState(null, '', '/tts/v2/pages/shops');
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    expect(current.router?.pageId).toBe('shops');
    expect(current.router?.locationKey).toBe('/tts/v2/pages/shops');
  });

  it('restores a guarded traversal with history and then leaves through the browser', () => {
    const assign = vi.spyOn(nativeNavigation, 'assign').mockImplementation(() => {});
    let unsaved = false;
    mountHook({ fallback: () => unsaved });
    const dashboard = window.history.state;
    act(() => { current.router?.navigate('/tts/v2/pages/shops'); });
    const shops = window.history.state;
    unsaved = true;
    const go = vi.spyOn(window.history, 'go').mockImplementation(() => {});
    act(() => {
      // The visitor pressed Back: the browser lands on the entry this document left behind.
      nativeReplaceState(dashboard, '', '/tts/v2/pages/dashboard');
      window.dispatchEvent(new PopStateEvent('popstate', { state: dashboard }));
    });
    // Undo the traversal with history instead of pushing, so the entry that owns the
    // unsaved work and the forward branch both survive.
    expect(go).toHaveBeenCalledWith(1);
    expect(assign).not.toHaveBeenCalled();
    act(() => { window.dispatchEvent(new PopStateEvent('popstate', { state: shops })); });
    expect(assign).toHaveBeenCalledWith('/tts/v2/pages/dashboard');
    expect(current.router?.pageId).toBe('shops');
  });

  it('leaves an in-page traversal to the page and never remounts it', () => {
    const assign = vi.spyOn(nativeNavigation, 'assign').mockImplementation(() => {});
    mountHook({ fallback: () => true });
    const before = current.router?.renderKey;
    act(() => {
      window.history.pushState(null, '', '/tts/v2/pages/dashboard?view=all');
      window.dispatchEvent(new PopStateEvent('popstate', { state: window.history.state }));
    });
    expect(current.router?.pageId).toBe('dashboard');
    expect(current.router?.renderKey).toBe(before);
    expect(assign).not.toHaveBeenCalled();
    expect(window.location.search).toBe('?view=all');
  });

  it('guards a traversal away from a router-owned entry inside one page', () => {
    const assign = vi.spyOn(nativeNavigation, 'assign').mockImplementation(() => {});
    let unsaved = false;
    mountHook({ fallback: () => unsaved });
    const dashboard = window.history.state;
    act(() => { current.router?.navigate('/tts/v2/pages/dashboard?view=all'); });
    unsaved = true;
    const go = vi.spyOn(window.history, 'go').mockImplementation(() => {});
    act(() => {
      nativeReplaceState(dashboard, '', '/tts/v2/pages/dashboard');
      window.dispatchEvent(new PopStateEvent('popstate', { state: dashboard }));
    });
    // The section switch went through the router, so Back is a navigation the guard owns.
    expect(go).toHaveBeenCalledWith(1);
    expect(assign).not.toHaveBeenCalled();
  });

  it('remounts for a traversal away from a router-owned entry inside one page', () => {
    mountHook();
    const dashboard = window.history.state;
    act(() => { current.router?.navigate('/tts/v2/pages/dashboard?view=all'); });
    const before = current.router?.renderKey ?? 0;
    act(() => {
      nativeReplaceState(dashboard, '', '/tts/v2/pages/dashboard');
      window.dispatchEvent(new PopStateEvent('popstate', { state: dashboard }));
    });
    expect(current.router?.renderKey).toBe(before + 1);
    expect(current.router?.locationKey).toBe('/tts/v2/pages/dashboard');
  });

  it('leaves a page-owned traversal to the page on both sides', () => {
    const assign = vi.spyOn(nativeNavigation, 'assign').mockImplementation(() => {});
    const go = vi.spyOn(window.history, 'go').mockImplementation(() => {});
    let unsaved = false;
    mountHook({ fallback: () => unsaved });
    act(() => { current.router?.navigate('/tts/v2/pages/dashboard?view=all'); });
    const routerEntry = window.history.state;
    act(() => { pushPageEntry({ page: 'TEST_page' }, '/tts/v2/pages/dashboard?view=all&configKey=1'); });
    const pageEntry = window.history.state;
    const before = current.router?.renderKey ?? 0;
    unsaved = true;
    act(() => {
      nativeReplaceState(routerEntry, '', '/tts/v2/pages/dashboard?view=all');
      window.dispatchEvent(new PopStateEvent('popstate', { state: routerEntry }));
    });
    expect(go).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
    expect(current.router?.renderKey).toBe(before);
    act(() => {
      nativeReplaceState(pageEntry, '', '/tts/v2/pages/dashboard?view=all&configKey=1');
      window.dispatchEvent(new PopStateEvent('popstate', { state: pageEntry }));
    });
    expect(go).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
    expect(current.router?.renderKey).toBe(before);
  });

  it('remounts for a navigation whose target matches the stale router snapshot', () => {
    mountProvider();
    const before = current.router?.renderKey ?? 0;
    act(() => { window.history.replaceState(window.history.state, '', '/tts/v2/pages/dashboard?view=all'); });
    act(() => { current.router?.navigate('/tts/v2/pages/dashboard'); });
    expect(current.router?.renderKey).toBe(before + 1);
    expect(window.location.search).toBe('');
  });
});
